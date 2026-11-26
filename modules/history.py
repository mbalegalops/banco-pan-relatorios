"""Persistência do histórico de execuções em MongoDB (remoto — permite que
qualquer máquina rodando o app veja o status e os relatórios de todas as
outras, ao contrário do antigo runs.db em SQLite, que era local por máquina).

Mantém a mesma interface pública que a versão SQLite (list_runs,
create_run_record, finish_run_record, get_run) para não exigir mudanças
no restante do app (web.py)."""

from datetime import datetime, timedelta, timezone
from typing import Optional

from pymongo import ASCENDING, MongoClient, ReturnDocument
from pymongo.errors import DuplicateKeyError

from modules.config import agora, obrigatorio

USUARIO_DESCONHECIDO = "-"

_client: Optional[MongoClient] = None
_db = None


def _database():
    global _client, _db
    if _db is None:
        _client = MongoClient(
            obrigatorio("MONGO_URI"),
            serverSelectionTimeoutMS=5000,
            tz_aware=False,
        )
        _db = _client.get_default_database()
    return _db


def ping(timeout_ms: int = 2000) -> None:
    """Confirma que o MongoDB responde (usado pelo healthcheck)."""
    _database().client.admin.command("ping", maxTimeMS=timeout_ms)


# Disparos de agenda já reivindicados ficam guardados por 30 dias (TTL).
DISPAROS_TTL_S = 30 * 24 * 3600


def init_db() -> None:
    db = _database()
    db.runs.create_index("status")
    db.schedule_fires.create_index(
        [("claimed_at", ASCENDING)], expireAfterSeconds=DISPAROS_TTL_S, name="ttl_claimed_at")


def _utc() -> datetime:
    return datetime.now(timezone.utc)


# ============================================================ Instância única
# O app pode estar aberto em mais de um lugar ao mesmo tempo (ex.: container
# reiniciando, instalação desktop antiga ainda aberta) usando o mesmo MongoDB.
# Duas travas evitam execuções duplicadas:
# - `schedule_fires`: cada ocorrência de uma agenda (agenda + horário
#   agendado) só pode ser reivindicada uma vez (_id único).
# - `locks/execucao`: no máximo uma execução no eLaw por vez, entre todas as
#   instâncias, com lease renovado pelo worker (expira sozinho se o
#   processo morrer).


def reivindicar_disparo(schedule_id: str, horario_agendado: datetime, instancia: str) -> bool:
    """True se esta instância ganhou o disparo `horario_agendado` da agenda;
    False se outra já o reivindicou."""
    try:
        _database().schedule_fires.insert_one({
            "_id": f"{schedule_id}:{horario_agendado.isoformat()}",
            "schedule_id": schedule_id,
            "scheduled_for": horario_agendado.isoformat(),
            "instance": instancia,
            "claimed_at": _utc(),
        })
        return True
    except DuplicateKeyError:
        return False


LOCK_EXECUCAO = "execucao"


def adquirir_lock_execucao(holder: str, ttl_s: int, info: Optional[dict] = None) -> bool:
    """Tenta adquirir o lock global de execução. Falha (False) se outra
    instância o detém e o lease ainda não expirou."""
    agora_utc = _utc()
    try:
        _database().locks.find_one_and_update(
            {"_id": LOCK_EXECUCAO, "$or": [{"expires_at": {"$lt": agora_utc}}, {"holder": holder}]},
            {"$set": {
                "holder": holder,
                "acquired_at": agora_utc,
                "expires_at": agora_utc + timedelta(seconds=ttl_s),
                "info": info or {},
            }},
            upsert=True,
        )
        return True
    except DuplicateKeyError:
        return False


def renovar_lock_execucao(holder: str, ttl_s: int) -> bool:
    resultado = _database().locks.update_one(
        {"_id": LOCK_EXECUCAO, "holder": holder},
        {"$set": {"expires_at": _utc() + timedelta(seconds=ttl_s)}},
    )
    return resultado.matched_count == 1


def liberar_lock_execucao(holder: str) -> None:
    _database().locks.delete_one({"_id": LOCK_EXECUCAO, "holder": holder})


def lock_execucao_atual() -> Optional[dict]:
    """Lock vigente (não expirado), ou None."""
    doc = _database().locks.find_one({"_id": LOCK_EXECUCAO, "expires_at": {"$gte": _utc()}})
    return doc


def _proximo_id(db) -> int:
    """Contador atômico para manter ids inteiros sequenciais (iguais aos do
    antigo SQLite AUTOINCREMENT), em vez de ObjectId — a GUI usa o id como
    chave de seleção/ordenação (ex.: `Execução #{id}`)."""
    doc = db.counters.find_one_and_update(
        {"_id": "runs"},
        {"$inc": {"seq": 1}},
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )
    return doc["seq"]


def create_run_record(
    usuario: Optional[str] = None,
    modo: str = "retentar",
    retentativa_de: Optional[int] = None,
    usuario_id: Optional[str] = None,
) -> int:
    db = _database()
    run_id = _proximo_id(db)
    db.runs.insert_one({
        "_id": run_id,
        "started_at": agora().isoformat(timespec="seconds"),
        "finished_at": None,
        "status": "running",
        "downloads": {},
        # {nome_relatorio: id_no_elaw}, gravado assim que cada exportação
        # devolve o ID — permite retentar só o download depois, mesmo se a
        # execução cair ou for cancelada antes de baixar.
        "report_ids": {},
        "error": None,
        "usuario": usuario or USUARIO_DESCONHECIDO,
        # Id do usuário no Maestro (X-Maestro-User-Id); None em agendamentos.
        "usuario_id": usuario_id,
        "log_uri": None,
        "modo": modo,
        "retentativa_de": retentativa_de,
    })
    return run_id


def registrar_id_relatorio(run_id: int, nome_relatorio: str, relatorio_id: str) -> None:
    """Grava o ID no elaw de um relatório exportado (ou reaproveitado) por
    esta execução."""
    db = _database()
    db.runs.update_one(
        {"_id": run_id},
        {"$set": {f"report_ids.{nome_relatorio}": relatorio_id}},
    )


def registrar_download(run_id: int, nome_relatorio: str, chave_s3: str) -> None:
    """Grava a chave S3 (URI) de um relatório assim que ele fica pronto —
    chamado a cada relatório durante a execução (não só no fim, como
    `finish_run_record`), para que o botão de download apareça na hora em
    que a execução ainda está rodando, sem esperar ela terminar.

    `downloads` é um dict {nome_relatorio: chave_s3_completa} — grava a
    chave inteira (não só nome do arquivo + pasta separados), pra a URI
    real do relatório ficar explícita no banco."""
    db = _database()
    db.runs.update_one(
        {"_id": run_id},
        {"$set": {f"downloads.{nome_relatorio}": chave_s3}},
    )


def finish_run_record(
    run_id: int,
    error: Optional[str],
    downloads: dict[str, str],
    cancelado: bool = False,
) -> None:
    status = "cancelled" if cancelado else ("error" if error else "success")
    db = _database()
    db.runs.update_one(
        {"_id": run_id},
        {"$set": {
            "finished_at": agora().isoformat(timespec="seconds"),
            "status": status,
            "downloads": downloads,
            "error": error,
        }},
    )


def cancelar_execucoes_em_andamento() -> int:
    """Marca como canceladas todas as execuções ainda em andamento.

    É uma operação de manutenção para recuperar registros que ficaram com
    status ``running`` depois que a aplicação foi encerrada inesperadamente.
    O retorno é a quantidade de documentos atualizados.
    """
    db = _database()
    resultado = db.runs.update_many(
        {"status": "running"},
        {"$set": {
            "status": "cancelled",
            "finished_at": agora().isoformat(timespec="seconds"),
            "error": "Cancelada por script de manutenção.",
        }},
    )
    return resultado.modified_count


def registrar_log(run_id: int, chave_s3: str) -> None:
    """Grava a chave S3 (URI) do log de uma execução, assim que ele é
    enviado ao fim dela — a GUI busca o log ali (`obter_texto`), nunca do
    disco local da máquina que rodou."""
    db = _database()
    db.runs.update_one(
        {"_id": run_id},
        {"$set": {"log_uri": chave_s3}},
    )


def registrar_relatorio_falhado(run_id: int, nome_relatorio: str, relatorio_id: str) -> None:
    """Registra um relatório que falhou no download, armazenando seu ID para
    possibilitar retry posterior."""
    db = _database()
    db.runs.update_one(
        {"_id": run_id},
        {"$set": {f"failed_reports.{nome_relatorio}": relatorio_id}},
        upsert=False,
    )


def remover_relatorio_falhado(run_id: int, nome_relatorio: str) -> None:
    """Remove um relatório da lista de falhados quando retry é bem-sucedido."""
    db = _database()
    db.runs.update_one(
        {"_id": run_id},
        {"$unset": {f"failed_reports.{nome_relatorio}": 1}},
    )


def _com_id(doc: dict) -> dict:
    run = dict(doc)
    run["id"] = run.pop("_id")
    return run


def list_runs(limit: int = 200) -> list[dict]:
    db = _database()
    cursor = db.runs.find().sort("_id", -1).limit(limit)
    return [_com_id(doc) for doc in cursor]


def get_run(run_id: int) -> Optional[dict]:
    db = _database()
    doc = db.runs.find_one({"_id": run_id})
    return _com_id(doc) if doc else None


def ultima_execucao(excluir_id: Optional[int] = None) -> Optional[dict]:
    """Retorna a execução mais recente (de qualquer dia), ignorando
    `excluir_id` (a execução atual, já criada antes do pipeline rodar).
    Retorna None se não houver nenhuma."""
    db = _database()
    filtro: dict = {}
    if excluir_id is not None:
        filtro["_id"] = {"$ne": excluir_id}
    doc = db.runs.find_one(filtro, sort=[("_id", -1)])
    return _com_id(doc) if doc else None


# ===================================================================== Agendas

# `days` usa 0=segunda..6=domingo (mesma ordem da interface). A expressão
# cron grava os dias por NOME: o APScheduler 3 numera day_of_week com
# 0=segunda (diferente do cron Unix, 0=domingo), e a conversão numérica
# antiga ((d + 1) % 7) deslocava a agenda um dia (seg-sex virava ter-sáb).
NOMES_DIAS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def cron_expression(hour: int, minute: int, days: list[int]) -> str:
    dias = ",".join(NOMES_DIAS[d] for d in sorted(set(days))) if days else "*"
    return f"{int(minute)} {int(hour)} * * {dias}"


def corrigir_cron(schedule_id: str, cron: str) -> None:
    """Regrava a expressão cron de uma agenda (ver `cron_expression`)."""
    from bson.objectid import ObjectId
    _database().schedules.update_one({"_id": ObjectId(schedule_id)}, {"$set": {"cron_expression": cron}})


def create_schedule(
    hour: int,
    minute: int,
    days: list[int],
    enabled: bool = True,
    created_by: Optional[str] = None,
    created_by_id: Optional[str] = None,
) -> str:
    """Cria novo agendamento e retorna seu ID.

    Args:
        hour: Hora (0-23)
        minute: Minuto (0-59)
        days: Lista de dias da semana (0=seg, 1=ter, ..., 6=dom)
        enabled: Se agenda está ativa

    Returns:
        ID da agenda criada (como string)
    """
    db = _database()
    from bson.objectid import ObjectId


    schedule = {
        "_id": ObjectId(),
        "hour": hour,
        "minute": minute,
        "days": days,
        "cron_expression": cron_expression(hour, minute, days),
        "enabled": enabled,
        "created_at": agora().isoformat(timespec="seconds"),
        "created_by": created_by or USUARIO_DESCONHECIDO,
        "created_by_id": created_by_id,
        "last_run_at": None,
        "next_run_at": None,
        "last_status": None,
        "last_run_id": None,
    }
    result = db.schedules.insert_one(schedule)
    return str(result.inserted_id)


def update_schedule(
    schedule_id: str,
    hour: Optional[int] = None,
    minute: Optional[int] = None,
    days: Optional[list[int]] = None,
    enabled: Optional[bool] = None,
    updated_by: Optional[str] = None,
    updated_by_id: Optional[str] = None,
) -> None:
    """Atualiza agendamento existente.

    Args:
        schedule_id: ID da agenda (como string)
        hour: Nova hora (None = manter atual)
        minute: Novo minuto (None = manter atual)
        days: Novos dias da semana (None = manter atual)
        enabled: Nova status
    """
    db = _database()
    from bson.objectid import ObjectId

    # Valida que a agenda existe
    try:
        doc = db.schedules.find_one({"_id": ObjectId(schedule_id)})
        if not doc:
            raise ValueError(f"Agenda '{schedule_id}' não encontrada")
    except Exception as exc:
        if "not a valid ObjectId" in str(exc):
            raise ValueError(f"ID de agenda inválido: {schedule_id}")
        raise exc

    updates = {}
    if hour is not None:
        updates["hour"] = hour
    if minute is not None:
        updates["minute"] = minute
    if days is not None:
        updates["days"] = days
    if hour is not None or minute is not None or days is not None:
        # Regenera a expressão cron com os valores novos ou atuais.
        updates["cron_expression"] = cron_expression(
            hour if hour is not None else doc.get("hour", 0),
            minute if minute is not None else doc.get("minute", 0),
            days if days is not None else doc.get("days") or [],
        )
    if enabled is not None:
        updates["enabled"] = enabled

    if updates:
        updates["updated_at"] = agora().isoformat(timespec="seconds")
        updates["updated_by"] = updated_by or USUARIO_DESCONHECIDO
        updates["updated_by_id"] = updated_by_id
        db.schedules.update_one({"_id": ObjectId(schedule_id)}, {"$set": updates})


def delete_schedule(schedule_id: str) -> None:
    """Deleta agendamento.

    Args:
        schedule_id: ID da agenda
    """
    db = _database()
    from bson.objectid import ObjectId

    db.schedules.delete_one({"_id": ObjectId(schedule_id)})


def list_schedules() -> list[dict]:
    """Retorna todas as agendas."""
    db = _database()
    cursor = db.schedules.find().sort("_id", -1)
    schedules = []
    for doc in cursor:
        doc["_id"] = str(doc["_id"])
        schedules.append(doc)
    return schedules


def get_schedule(schedule_id: str) -> Optional[dict]:
    """Retorna uma agenda específica.

    Args:
        schedule_id: ID da agenda

    Returns:
        Dict com dados da agenda ou None
    """
    db = _database()
    from bson.objectid import ObjectId

    doc = db.schedules.find_one({"_id": ObjectId(schedule_id)})
    if doc:
        doc["_id"] = str(doc["_id"])
    return doc


def update_schedule_after_run(
    schedule_id: str,
    last_run_at: str,
    last_status: str,
    last_run_id: Optional[int] = None,
) -> None:
    """Atualiza histórico de execução de uma agenda.

    Args:
        schedule_id: ID da agenda
        last_run_at: Data/hora da última execução (ISO format)
        last_status: Status da última execução (success/error)
        last_run_id: ID do run gerado (opcional)
    """
    db = _database()
    from bson.objectid import ObjectId

    updates = {
        "last_run_at": last_run_at,
        "last_status": last_status,
    }
    if last_run_id is not None:
        updates["last_run_id"] = last_run_id

    db.schedules.update_one({"_id": ObjectId(schedule_id)}, {"$set": updates})

"""Servidor web (FastAPI) do painel de Relatórios.

Roda como ferramenta privada do Maestro: o proxy preserva o prefixo
`MAESTRO_BASE_PATH` (ex.: /aplicacoes/pan-relatorios), então index, /static,
todas as /api e os downloads ficam sob ele. Fora do prefixo só existem as
rotas de health do próprio container.

A orquestração (thread de trabalho, log por execução, cancelamento
cooperativo) fica aqui; a lógica de automação fica em pipeline.py,
pesquisar.py e modules/*."""

import logging
import mimetypes
import re
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

import modules.history as history
import modules.storage as storage
import modules.scheduler as scheduler_module
from pipeline import TODOS_NOMES, execucao_a_retentar, executar
from modules.retentativa import planejar
from modules.browser import SessaoElaw
from modules.cancel import ExecucaoCancelada
import modules.credenciais as credenciais
from modules.credenciais import credenciais_atuais
from modules.config import BASE_PATH, INSTANCIA, agora, booleano, texto
from modules.seguranca import Usuario, verificar
from modules.paths import RUN_LOGS_DIR

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

LOGS_DIR = RUN_LOGS_DIR

STATIC_DIR = Path(__file__).parent / "static"

# MIME explícito: imagens slim podem não ter /etc/mime.types, e o navegador
# recusa módulo/estilo servido como text/plain.
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("image/x-icon", ".ico")

# Buffer de log em memória por execução, lido por polling (GET
# api/ao-vivo). O proxy do Maestro não suporta WebSocket/SSE/streaming.
MAX_LINHAS_POR_EXECUCAO = 20_000
MAX_LINHAS_POR_RESPOSTA = 2_000
EXECUCOES_EM_BUFFER = 3
_LOG_LINE_RE = re.compile(r"^(.*?) \[(\w+)\] (.*)$")


def _parse_log_line(line: str) -> Optional[tuple[str, str, str]]:
    m = _LOG_LINE_RE.match(line)
    if not m:
        return None
    prefix, level, message = m.groups()
    time_part = prefix.split(" ")[-1].split(",")[0]
    return time_part, level, message


def fmt_data(iso: Optional[str]) -> Optional[str]:
    if not iso:
        return None
    try:
        d = datetime.fromisoformat(iso)
    except ValueError:
        return iso
    return d.strftime("%d/%m/%Y %H:%M")


# ---------------------------------------------------------------------------
# Log handler: grava cada execução em logs/runs/{id}.log e acumula cada
# linha (já separada em tempo/nível/mensagem) no buffer da execução
# (state.logs[run_id]), lido por polling incremental (offset). Anexado só
# durante a execução.
# ---------------------------------------------------------------------------

class _RunLogHandler(logging.Handler):
    def __init__(self, log_path: Path, state: "ServerState", run_id: int) -> None:
        super().__init__()
        # "w": cada run_id é sempre uma execução nova, nunca reaproveita
        # conteúdo de uma execução antiga com o mesmo id.
        self.file = open(log_path, "w", encoding="utf-8")
        self.state = state
        self.run_id = run_id
        state.abrir_buffer(run_id)
        self.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.file.write(self.format(record) + "\n")
            self.file.flush()
        except Exception:
            pass
        linha = {
            "t": agora().strftime("%H:%M:%S"),
            "lvl": record.levelname,
            "msg": record.getMessage(),
        }
        self.state.anexar_linha(self.run_id, linha)

    def close(self) -> None:
        try:
            self.file.close()
        finally:
            super().close()


class ServerState:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.worker_thread: Optional[threading.Thread] = None
        self.cancel_event: Optional[threading.Event] = None
        self.sessao: Optional[SessaoElaw] = None
        self.live_run_id: Optional[int] = None
        # {run_id: [linhas]} das execuções recentes. O offset do polling é
        # o índice na lista; a lista só cresce enquanto a execução roda.
        self.logs: dict[int, list[dict]] = {}
        # Chaves S3 já registradas durante a execução em andamento (antes
        # mesmo dela terminar) — permite o botão de download de cada
        # relatório aparecer assim que ele fica pronto, sem esperar o fim.
        self.live_downloads: dict[str, str] = {}

    def abrir_buffer(self, run_id: int) -> None:
        with self.lock:
            self.logs.setdefault(run_id, [])
            # Mantém só as execuções mais recentes (a atual e algumas
            # anteriores, para o polling terminar de ler o fim do log).
            for antigo in sorted(self.logs)[:-EXECUCOES_EM_BUFFER]:
                if antigo != run_id:
                    del self.logs[antigo]

    def anexar_linha(self, run_id: int, linha: dict) -> None:
        with self.lock:
            linhas = self.logs.setdefault(run_id, [])
            if len(linhas) < MAX_LINHAS_POR_EXECUCAO:
                linhas.append(linha)
            elif len(linhas) == MAX_LINHAS_POR_EXECUCAO:
                linhas.append({"t": linha["t"], "lvl": "WARNING",
                               "msg": "Limite do log ao vivo atingido; o log completo fica disponível ao fim da execução."})

    def ler_linhas(self, run_id: int, offset: int) -> tuple[bool, list[dict], int]:
        """(existe_buffer, linhas a partir de offset, próximo offset)."""
        with self.lock:
            linhas = self.logs.get(run_id)
            if linhas is None:
                return False, [], 0
            offset = max(0, min(offset, len(linhas)))
            fim = min(len(linhas), offset + MAX_LINHAS_POR_RESPOSTA)
            return True, list(linhas[offset:fim]), fim


state = ServerState()
scheduler: Optional[scheduler_module.Scheduler] = None

# redirect_slashes=False: o proxy do Maestro recusa `Location` fora do
# prefixo/origem; nenhum redirect automático deve ser gerado.
app = FastAPI(
    title="Relatórios · Pan",
    redirect_slashes=False,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)
router = APIRouter(prefix=BASE_PATH)


@app.middleware("http")
async def _no_cache_static(request: Request, call_next):
    """Impede o navegador de cachear `index.html`/`static/*` entre
    execuções do app — sem isso, uma atualização do app.js pode não surtir
    efeito até um hard-refresh manual (Ctrl+F5)."""
    response = await call_next(request)
    if request.url.path.startswith(BASE_PATH):
        response.headers["Cache-Control"] = "no-store"
    return response


# Registrado por último = executa primeiro: nada chega às rotas (nem ao
# middleware acima) sem passar pelo controle de acesso.
@app.middleware("http")
async def _controle_de_acesso(request: Request, call_next):
    peer = request.client.host if request.client else None
    status, motivo, usuario = verificar(request.method, request.url.path, peer, request.headers)
    if status is not None:
        logger.warning("Acesso recusado (%s) %s %s peer=%s", status, request.method, request.url.path, peer)
        return JSONResponse({"detail": motivo}, status_code=status)
    request.state.usuario = usuario
    return await call_next(request)


def _usuario(request: Request) -> Usuario:
    usuario = getattr(request.state, "usuario", None)
    if usuario is None:  # o middleware já garante; defesa extra
        raise HTTPException(401, "Usuário não identificado pelo proxy.")
    return usuario


# ------------------------------------------------------------------- worker

MODOS_VALIDOS = ("retentar", "tudo")

LOCK_TTL_S = 120
LOCK_RENOVACAO_S = 30
MSG_OCUPADO = "Já existe uma execução em andamento."


class _LeaseExecucao:
    """Lock global de execução no MongoDB (ver history.adquirir_lock_execucao),
    renovado em segundo plano enquanto a execução roda. Se o processo morrer,
    o lease expira sozinho em LOCK_TTL_S."""

    def __init__(self, info: dict) -> None:
        self.holder = f"{INSTANCIA}:{uuid.uuid4().hex}"
        self.info = info
        self._parar = threading.Event()

    def adquirir(self) -> bool:
        return history.adquirir_lock_execucao(self.holder, LOCK_TTL_S, self.info)

    def manter(self) -> None:
        threading.Thread(target=self._renovar, daemon=True).start()

    def _renovar(self) -> None:
        while not self._parar.wait(LOCK_RENOVACAO_S):
            try:
                if not history.renovar_lock_execucao(self.holder, LOCK_TTL_S):
                    logger.error("Lock de execução perdido (expirou ou foi tomado por outra instância).")
                    return
            except Exception as exc:
                logger.warning(f"Falha ao renovar o lock de execução: {exc}")

    def liberar(self) -> None:
        self._parar.set()
        try:
            history.liberar_lock_execucao(self.holder)
        except Exception as exc:
            logger.warning(f"Falha ao liberar o lock de execução (expira em {LOCK_TTL_S}s): {exc}")


def _adquirir_lease(info: dict) -> _LeaseExecucao:
    """Garante que não há execução nesta nem em outra instância. Chamar com
    state.lock adquirido."""
    if state.worker_thread is not None:
        raise HTTPException(409, MSG_OCUPADO)
    lease = _LeaseExecucao(info)
    if not lease.adquirir():
        raise HTTPException(409, f"{MSG_OCUPADO} (em outra instância)")
    return lease


def _limpar_estado() -> None:
    with state.lock:
        state.worker_thread = None
        state.cancel_event = None
        state.sessao = None
        state.live_run_id = None
        state.live_downloads = {}


def _worker(
    run_id: int,
    cancel_event: threading.Event,
    lease: _LeaseExecucao,
    modo: str = "retentar",
    retentar_execucao_id: Optional[int] = None,
) -> None:
    log_path = LOGS_DIR / f"{run_id}.log"
    handler = _RunLogHandler(log_path, state, run_id)
    root_logger = logging.getLogger()
    root_logger.addHandler(handler)

    def on_report(name: str, status: str, chave: Optional[str] = None) -> None:
        if status == "downloaded" and chave:
            with state.lock:
                state.live_downloads[name] = chave
            # Chamada de rede — roda numa thread de fundo pra não segurar o
            # worker principal; o estado em memória acima já libera o botão
            # de download imediatamente, sem esperar a escrita terminar.
            threading.Thread(target=history.registrar_download, args=(run_id, name, chave), daemon=True).start()

    def on_sessao(sessao: SessaoElaw) -> None:
        with state.lock:
            state.sessao = sessao

    error: Optional[str] = None
    cancelado = False
    downloads: dict[str, str] = {}
    try:
        downloads = executar(
            on_report=on_report, cancel_event=cancel_event, on_sessao=on_sessao, run_id=run_id,
            modo=modo, retentar_execucao_id=retentar_execucao_id,
        )
    except ExecucaoCancelada:
        cancelado = True
        logger.info("Execução #%d cancelada pelo usuário.", run_id)
    except Exception as exc:
        if cancel_event.is_set():
            # Navegador fechado à força pelo cancelamento — a exceção que
            # isso gera no Playwright varia, mas a causa é sempre essa.
            cancelado = True
            logger.info("Execução #%d cancelada pelo usuário.", run_id)
        else:
            error = str(exc)
            logger.exception("Execução #%d falhou", run_id)
    finally:
        root_logger.removeHandler(handler)
        handler.close()

        # O log é enviado pro S3 (e a URI, gravada no Mongo) assim que a
        # execução termina — a GUI sempre busca o log de lá, nunca do disco
        # local, pra ficar visível de qualquer máquina, não só de quem
        # rodou. O arquivo local (escrito por _RunLogHandler durante a
        # execução) só existe de passagem: some depois do upload; se o
        # upload falhar, fica pra trás como último recurso de diagnóstico.
        try:
            pasta = storage.pasta_do_dia()
            log_uri = storage.enviar_log(log_path, pasta, run_id)
            history.registrar_log(run_id, log_uri)
            log_path.unlink(missing_ok=True)
        except Exception as exc:
            logger.warning(f"Não foi possível enviar o log da execução #{run_id} para o S3: {exc}")

        try:
            history.finish_run_record(run_id, error, downloads, cancelado=cancelado)
        finally:
            _limpar_estado()
            lease.liberar()


def _start_run(
    usuario: Optional[str] = None,
    modo: str = "retentar",
    execucao_id: Optional[int] = None,
    usuario_id: Optional[str] = None,
) -> dict:
    """Inicia uma execução. No modo "retentar", `execucao_id` é a execução a
    refazer (a que a interface mostrou ao usuário); sem ele, usa a última.
    O id resolvido é gravado em `retentativa_de` e repassado ao pipeline,
    para que a execução refaça exatamente a execução mostrada."""
    if modo not in MODOS_VALIDOS:
        raise HTTPException(400, f"Modo inválido: {modo!r}. Use 'retentar' ou 'tudo'.")
    with state.lock:
        if state.worker_thread is not None:
            raise HTTPException(409, MSG_OCUPADO)

        email, tem_senha = credenciais_atuais()
        if not email or not tem_senha:
            raise HTTPException(400, 'Credenciais do eLaw não configuradas — clique em "Credenciais" antes de executar.')

        lease = _adquirir_lease({"tipo": "execucao", "modo": modo, "usuario": usuario})
        try:
            retentativa_de: Optional[int] = None
            if modo == "retentar":
                anterior = execucao_a_retentar(execucao_id)
                if execucao_id is not None and anterior is None:
                    raise HTTPException(404, f"Execução #{execucao_id} não encontrada para retentar.")
                retentativa_de = anterior["id"] if anterior else None

            run_id = history.create_run_record(
                usuario=usuario, modo=modo, retentativa_de=retentativa_de, usuario_id=usuario_id)
        except BaseException:
            lease.liberar()
            raise
        cancel_event = threading.Event()
        state.cancel_event = cancel_event
        state.sessao = None
        state.live_run_id = run_id
        state.live_downloads = {}
        thread = threading.Thread(
            target=_worker, args=(run_id, cancel_event, lease, modo, retentativa_de), daemon=True)
        state.worker_thread = thread

    lease.manter()
    thread.start()
    return {"ok": True, "execucao_id": run_id}


# ------------------------------------------------------------------- rotas

def iniciar_execucao(
    usuario: Optional[str] = None, modo: str = "retentar", execucao_id: Optional[int] = None,
    usuario_id: Optional[str] = None,
) -> dict:
    """Inicia execução. Usada por web.py e scheduler."""
    return _start_run(usuario=usuario, modo=modo, execucao_id=execucao_id, usuario_id=usuario_id)


@router.get("/api/me")
def api_me(request: Request) -> dict:
    """Usuário do Maestro que fez a requisição (X-Maestro-User-Id/Name)."""
    usuario = _usuario(request)
    return {"id": usuario.id, "nome": usuario.nome}


@router.post("/api/executar")
def api_executar(request: Request, payload: dict | None = None) -> dict:
    usuario = _usuario(request)
    payload = payload or {}
    modo = payload.get("modo", "retentar")
    execucao_id = payload.get("execucao_id")
    if execucao_id is not None:
        try:
            execucao_id = int(execucao_id)
        except (TypeError, ValueError):
            raise HTTPException(400, "execucao_id inválido.")
    resultado = iniciar_execucao(
        usuario=usuario.nome, usuario_id=usuario.id, modo=modo, execucao_id=execucao_id)
    logger.info("Execução #%s (%s) disparada por %s (%s).",
                resultado["execucao_id"], modo, usuario.nome, usuario.id)
    return resultado


@router.get("/api/retentativa")
def api_retentativa() -> Optional[dict]:
    """Prévia do que um "retentar" faria agora: qual execução é refeita e a
    ação de cada relatório. Mesma regra usada pelo pipeline
    (`modules/retentativa.py`). `null` se não houver execução anterior."""
    anterior = execucao_a_retentar(None)
    if anterior is None:
        return None
    plano = planejar(anterior, TODOS_NOMES)
    return {
        "execucao_id": anterior["id"],
        "inicio": fmt_data(anterior.get("started_at")),
        "status": anterior.get("status"),
        "relatorios": [{"nome": nome, "acao": plano.acao(nome)} for nome in TODOS_NOMES],
    }


@router.post("/api/cancelar")
def api_cancelar(request: Request) -> dict:
    usuario = _usuario(request)
    with state.lock:
        cancel_event = state.cancel_event
        sessao = state.sessao
        run_id = state.live_run_id
        running = state.worker_thread is not None
    if not running or cancel_event is None:
        raise HTTPException(409, "Não há execução em andamento.")
    logger.warning("Cancelamento solicitado para a execução #%s por %s (%s).", run_id, usuario.nome, usuario.id)
    cancel_event.set()
    if sessao is not None:
        sessao.cancelar()
    return {"ok": True}


def _run_publico(r: dict, live_run_id: Optional[int], running: bool, live_downloads: dict[str, str]) -> dict:
    status = "running" if (r["id"] == live_run_id and running) else r["status"]
    downloads = dict(r.get("downloads") or {})
    if r["id"] == live_run_id:
        downloads.update(live_downloads)
    return {
        "id": r["id"],
        "inicio": fmt_data(r["started_at"]),
        "fim": fmt_data(r.get("finished_at")),
        "usuario": r.get("usuario") or "-",
        "status": status,
        "relatorios": sorted(downloads.keys()),
        "erro": r.get("error") if status == "error" else None,
        "modo": r.get("modo") or "retentar",
        "retentativa_de": r.get("retentativa_de"),
    }


@router.get("/api/execucoes")
def api_execucoes() -> dict:
    email, tem_senha = credenciais_atuais()
    config_ok = bool(email and tem_senha)

    with state.lock:
        live_run_id = state.live_run_id
        running = state.worker_thread is not None
        live_downloads = dict(state.live_downloads)

    runs = history.list_runs()
    execucoes = [_run_publico(r, live_run_id, running, live_downloads) for r in runs]
    return {
        "execucoes": execucoes,
        "live_execucao_id": live_run_id,
        "running": running,
        "config_ok": config_ok,
    }


@router.get("/api/ao-vivo")
def api_ao_vivo(run_id: Optional[int] = None, offset: int = 0) -> dict:
    """Estado da execução em andamento + linhas novas do log de `run_id` a
    partir de `offset` (polling incremental; substitui o antigo WebSocket).

    `buffer=False` indica que não há log em memória para essa execução
    (ex.: já terminou há tempo) — o frontend busca o log completo em
    api/logs/{run_id}, que vem do S3."""
    with state.lock:
        live_run_id = state.live_run_id
        running = state.worker_thread is not None
        live_downloads = dict(state.live_downloads)
    resposta: dict[str, Any] = {
        "live_execucao_id": live_run_id,
        "running": running,
        "live_downloads": live_downloads,
    }
    if run_id is not None:
        existe, linhas, proximo = state.ler_linhas(run_id, offset)
        resposta.update({"run_id": run_id, "buffer": existe, "linhas": linhas, "offset": proximo})
    return resposta


def _texto_log_do_s3(run_id: int) -> Optional[str]:
    run = history.get_run(run_id)
    log_uri = run.get("log_uri") if run else None
    if not log_uri:
        return None
    try:
        return storage.obter_texto(log_uri)
    except Exception as exc:
        logger.warning(f"Falha ao buscar no S3 o log da execução #{run_id}: {exc}")
        return None


@router.get("/api/logs/{run_id}")
def api_logs(run_id: int) -> dict:
    texto = _texto_log_do_s3(run_id)
    if texto is None:
        return {"linhas": [], "encontrado": False}
    linhas = []
    for line in texto.splitlines():
        parsed = _parse_log_line(line)
        if parsed:
            t, lvl, msg = parsed
            linhas.append({"t": t, "lvl": lvl, "msg": msg})
        elif line.strip():
            linhas.append({"t": "", "lvl": "", "msg": line})
    return {"linhas": linhas, "encontrado": True}


@router.get("/api/logs/{run_id}/download")
def api_logs_download(run_id: int):
    texto = _texto_log_do_s3(run_id)
    if texto is None:
        raise HTTPException(404, "Log não encontrado para essa execução.")
    return Response(
        content=texto,
        media_type="text/plain",
        headers={"Content-Disposition": f'attachment; filename="{run_id}.log"'},
    )


@router.get("/api/relatorios/{run_id}/{nome}")
def api_relatorio_download(request: Request, run_id: int, nome: str) -> dict:
    """URL pré-assinada do S3 para um dos relatórios (DADOS DO PROCESSO /
    ESCRITÓRIO - TAREFAS / PAUTA GERAL) gerados numa execução. O navegador
    baixa direto do S3: os arquivos (dezenas a centenas de MiB) não cabem
    nos limites do proxy do Maestro, nem um redirect 302 (o proxy recusa
    Location fora do prefixo)."""
    usuario = _usuario(request)
    run = history.get_run(run_id)
    if run is None:
        raise HTTPException(404, "Execução não encontrada.")
    chave = (run.get("downloads") or {}).get(nome)
    if not chave:
        raise HTTPException(404, "Relatório não encontrado para essa execução.")

    url = storage.url_download(chave)
    logger.info("Download de '%s' da execução #%s solicitado por %s (%s).",
                nome, run_id, usuario.nome, usuario.id)
    return {
        "url": url,
        "arquivo": chave.rsplit("/", 1)[-1],
        "expira_em_s": storage.DOWNLOAD_URL_TTL_S,
    }


@router.get("/api/credenciais")
def api_credenciais_get() -> dict:
    """E-mail e se há senha cadastrada — a senha nunca é devolvida."""
    e = credenciais.estado()
    return {
        "email": e.email,
        "tem_senha": e.tem_senha,
        "atualizado_em": fmt_data(e.atualizado_em),
        "atualizado_por": e.atualizado_por,
    }


@router.post("/api/credenciais")
def api_credenciais_post(request: Request, payload: dict) -> dict:
    usuario = _usuario(request)
    email = (payload.get("email") or "").strip()
    senha = payload.get("senha") or None
    if not email:
        raise HTTPException(400, "Preencha o e-mail.")
    _, tem_senha = credenciais_atuais()
    if not senha and not tem_senha:
        raise HTTPException(400, "Preencha a senha.")
    try:
        credenciais.salvar(email, senha, usuario=usuario.nome, usuario_id=usuario.id)
    except credenciais.CredenciaisError as exc:
        logger.error(f"Credenciais do eLaw não salvas: {exc}")
        raise HTTPException(500, str(exc)) from exc
    logger.info("Credenciais do eLaw alteradas por %s (%s)%s.", usuario.nome, usuario.id,
                " (inclui senha)" if senha else " (só e-mail)")
    return {"ok": True}


def _retry_worker(run_id: int, nome_relatorio: str, relatorio_id: str, lease: _LeaseExecucao) -> None:
    """Worker thread para fazer retry de um relatório que falhou. Ocupa o
    mesmo lock das execuções: nunca roda junto com outra execução."""
    from playwright.sync_api import sync_playwright

    import modules.download as download
    from modules.browser import SessaoElaw

    log_path = LOGS_DIR / f"{run_id}_retry_{nome_relatorio.replace(' ', '_')}.log"
    handler = _RunLogHandler(log_path, state, run_id)
    root_logger = logging.getLogger()
    root_logger.addHandler(handler)

    try:
        logger.info(f"Iniciando retry de '{nome_relatorio}' (ID {relatorio_id}) para execução #{run_id}...")
        config = credenciais.login_config()
        # Grava na pasta da própria execução (dia em que ela começou), não
        # na pasta de hoje.
        run = history.get_run(run_id) or {}
        dia = (run.get("started_at") or "")[:10] or None
        pasta = storage.pasta_da_execucao(run_id, dia=dia)

        with sync_playwright() as p:
            sessao = SessaoElaw(p, config, on_sessao=_registrar_sessao)
            try:
                chave_s3 = download.fazer_download_relatorio_individual(
                    sessao.page, nome_relatorio, relatorio_id, pasta, sessao.recover,
                )
                if chave_s3:
                    history.registrar_download(run_id, nome_relatorio, chave_s3)
                    history.remover_relatorio_falhado(run_id, nome_relatorio)
                    logger.info(f"Retry bem-sucedido: '{nome_relatorio}' salvo em S3")
                else:
                    logger.error(f"Retry falhou: '{nome_relatorio}' não pôde ser baixado")
            finally:
                sessao.close()
    except Exception as exc:
        logger.exception(f"Erro durante retry de '{nome_relatorio}': {exc}")
    finally:
        root_logger.removeHandler(handler)
        handler.close()
        _limpar_estado()
        lease.liberar()


def _registrar_sessao(sessao: SessaoElaw) -> None:
    with state.lock:
        state.sessao = sessao


@router.post("/api/retentar/{run_id}/{nome_relatorio}")
def api_retentar(request: Request, run_id: int, nome_relatorio: str) -> dict:
    """Tenta fazer download de um relatório que falhou anteriormente.
    Responde na hora; o download roda numa thread."""
    usuario = _usuario(request)
    with state.lock:
        if state.worker_thread is not None:
            raise HTTPException(409, "Uma execução já está em andamento. Aguarde terminar para retentar um relatório.")

    run = history.get_run(run_id)
    if run is None:
        raise HTTPException(404, "Execução não encontrada.")

    failed_reports = run.get("failed_reports") or {}
    if nome_relatorio not in failed_reports:
        raise HTTPException(404, f"Relatório '{nome_relatorio}' não está marcado como falhado nessa execução.")

    relatorio_id = failed_reports[nome_relatorio]

    logger.info(f"Iniciando retry para '{nome_relatorio}' (ID {relatorio_id}) da execução #{run_id}, "
                f"solicitado por {usuario.nome} ({usuario.id})")

    with state.lock:
        lease = _adquirir_lease({"tipo": "retry", "execucao": run_id, "relatorio": nome_relatorio,
                                 "usuario": usuario.nome})
        thread = threading.Thread(
            target=_retry_worker, args=(run_id, nome_relatorio, relatorio_id, lease), daemon=True)
        state.cancel_event = threading.Event()
        state.sessao = None
        state.live_run_id = run_id
        state.live_downloads = {}
        state.worker_thread = thread

    lease.manter()
    thread.start()
    return {"ok": True, "status": "retrying"}


# ------------------------------------------------------------------- Agendas

@router.get("/api/schedules")
def api_schedules_list() -> dict:
    """Retorna lista de agendamentos."""
    schedules = history.list_schedules()
    return {"schedules": schedules}


@router.post("/api/schedules")
def api_schedules_create(request: Request, payload: dict) -> dict:
    """Cria novo agendamento.

    Esperado:
    {
      "hour": 8,
      "minute": 0,
      "days": [0, 1, 2, 3, 4]  (0=seg, 1=ter, ..., 6=dom)
    }
    """
    usuario = _usuario(request)
    hour = payload.get("hour")
    minute = payload.get("minute")
    days = payload.get("days", [])

    if hour is None or not (0 <= hour <= 23):
        raise HTTPException(400, "Hora deve estar entre 0 e 23")
    if minute is None or not (0 <= minute <= 59):
        raise HTTPException(400, "Minuto deve estar entre 0 e 59")
    if not days:
        raise HTTPException(400, "Selecione pelo menos um dia")

    try:
        schedule_id = history.create_schedule(
            hour, minute, days, enabled=True, created_by=usuario.nome, created_by_id=usuario.id)
        if scheduler:
            schedule = history.get_schedule(schedule_id)
            scheduler.add_schedule(
                schedule_id,
                f"{hour:02d}:{minute:02d}",
                schedule["cron_expression"],
                enabled=True,
            )
        logger.info(f"Agenda criada: {schedule_id} por {usuario.nome} ({usuario.id})")
        return {"ok": True, "schedule_id": schedule_id}
    except Exception as exc:
        raise HTTPException(500, f"Erro ao criar agenda: {exc}")


@router.put("/api/schedules/{schedule_id}")
def api_schedules_update(request: Request, schedule_id: str, payload: dict) -> dict:
    """Atualiza agendamento existente."""
    usuario = _usuario(request)
    try:
        hour = payload.get("hour")
        minute = payload.get("minute")
        days = payload.get("days")
        enabled = payload.get("enabled")

        history.update_schedule(
            schedule_id,
            hour=hour,
            minute=minute,
            days=days,
            enabled=enabled,
            updated_by=usuario.nome,
            updated_by_id=usuario.id,
        )

        if scheduler:
            schedule = history.get_schedule(schedule_id)
            if schedule:
                scheduler.update_schedule(
                    schedule_id,
                    cron_expression=schedule["cron_expression"],
                    enabled=schedule.get("enabled", True),
                )

        logger.info(f"Agenda atualizada: {schedule_id} por {usuario.nome} ({usuario.id})")
        return {"ok": True}
    except ValueError as exc:
        if "não encontrada" in str(exc):
            raise HTTPException(404, str(exc))
        raise HTTPException(400, str(exc))
    except Exception as exc:
        logger.exception(f"Erro ao atualizar agenda {schedule_id}")
        raise HTTPException(500, f"Erro ao atualizar agenda: {exc}")


@router.delete("/api/schedules/{schedule_id}")
def api_schedules_delete(request: Request, schedule_id: str) -> dict:
    """Deleta agendamento."""
    usuario = _usuario(request)
    try:
        history.delete_schedule(schedule_id)
        if scheduler:
            scheduler.remove_schedule(schedule_id)
        logger.info(f"Agenda deletada: {schedule_id} por {usuario.nome} ({usuario.id})")
        return {"ok": True}
    except Exception as exc:
        raise HTTPException(500, f"Erro ao deletar agenda: {exc}")


@router.post("/api/schedules/{schedule_id}/run")
def api_schedules_run_now(request: Request, schedule_id: str) -> dict:
    """Executa agenda imediatamente (sem esperar agendamento)."""
    usuario = _usuario(request)
    with state.lock:
        if state.worker_thread is not None:
            raise HTTPException(409, "Uma execução já está em andamento.")

    schedule = history.get_schedule(schedule_id)
    if not schedule:
        raise HTTPException(404, "Agenda não encontrada.")

    logger.info(f"Executando agenda imediatamente: {schedule_id}, por {usuario.nome} ({usuario.id})")
    return _start_run(modo="tudo", usuario=usuario.nome, usuario_id=usuario.id)


_INDEX_HTML = (STATIC_DIR / "index.html").read_text(encoding="utf-8").replace(
    "__BASE_HREF__", f"{BASE_PATH}/")


@router.api_route("", methods=["GET", "HEAD"], include_in_schema=False)
@router.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
def index() -> HTMLResponse:
    # O <base href> faz todas as URLs relativas do frontend (api/..., static/...)
    # resolverem dentro do prefixo, com ou sem barra final na URL da página.
    return HTMLResponse(_INDEX_HTML)


# ------------------------------------------------------------------- health
# Fora do prefixo: usadas só pelo healthcheck do próprio container (ver
# Dockerfile). O gateway do Maestro só roteia o prefixo da aplicação.

@app.get("/health/live", include_in_schema=False)
def health_live() -> dict:
    return {"status": "ok"}


@app.get("/health/ready", include_in_schema=False)
def health_ready() -> JSONResponse:
    checks: dict[str, str] = {}
    try:
        history.ping()
        checks["mongo"] = "ok"
    except Exception as exc:
        checks["mongo"] = f"erro: {type(exc).__name__}"
    if booleano("SCHEDULER_ENABLED", True):
        checks["scheduler"] = "ok" if scheduler is not None and scheduler.ativo else "parado"
    ok = all(v == "ok" for v in checks.values())
    return JSONResponse({"status": "ok" if ok else "erro", "checks": checks},
                        status_code=200 if ok else 503)


app.include_router(router)
app.mount(f"{BASE_PATH}/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# ------------------------------------------------------------------- boot

def main() -> None:
    import uvicorn

    global scheduler

    LOGS_DIR.mkdir(parents=True, exist_ok=True)

    try:
        history.init_db()
    except Exception as exc:
        logger.error("Não foi possível inicializar o histórico: %s", exc)

    if booleano("SCHEDULER_ENABLED", True):
        try:
            scheduler = scheduler_module.Scheduler()
            scheduler.start()
        except Exception as exc:
            logger.error(f"Erro ao inicializar scheduler: {exc}")
    else:
        logger.warning("Scheduler desativado (SCHEDULER_ENABLED=false).")

    host = texto("HOST", "0.0.0.0")
    port = int(texto("PORT", "8080"))
    logger.info(f"Servindo Relatórios · Pan em {host}:{port}")
    # log_config=None: o uvicorn não mexe no logging; tudo sai pelo
    # `logging.basicConfig` configurado acima.
    try:
        uvicorn.run(app, host=host, port=port, log_level="warning", log_config=None)
    finally:
        if scheduler:
            scheduler.stop()


if __name__ == "__main__":
    main()

"""Orquestra a pesquisa de processos no elaw e a exportação/download dos
relatórios "DADOS DO PROCESSO", "ESCRITÓRIO - TAREFAS" e "PAUTA GERAL"."""

import logging
import threading
from datetime import datetime
from typing import Callable, Optional

from playwright.sync_api import Page

import modules.history as history
from modules.cancel import ExecucaoCancelada, checar_cancelamento
from modules.download import (
    aguardar_e_baixar_relatorios,
    detectar_relatorios_em_processamento,
    ids_na_lista,
)
from modules.elaw import (
    MAX_TENTATIVAS_EXPORTACAO,
    PAUTA_GERAL_NOME,
    REPORT_NAMES,
    SEARCH_URL,
    exportar_para_excel,
    exportar_pauta_geral,
    executar_pesquisa,
    selecionar_filtros,
)
from modules.progress import OnReport, OnStep, emit_report, emit_step

logger = logging.getLogger(__name__)


def _registrar_id(run_id: Optional[int], nome: str, relatorio_id: str) -> None:
    """Grava no histórico o ID do relatório nesta execução. Falha de rede
    aqui não interrompe a execução — só perde a informação para retentar."""
    if run_id is None:
        return
    try:
        history.registrar_id_relatorio(run_id, nome, relatorio_id)
    except Exception as exc:
        logger.warning(f"Não foi possível gravar o ID {relatorio_id} de '{nome}' no histórico: {exc}")


def _reabrir_pesquisa(page: Page) -> None:
    """Refaz a pesquisa de processos (página de busca, filtros e pesquisar)
    antes de uma nova tentativa de exportação de um relatório do elaw."""
    page.goto(SEARCH_URL, wait_until="domcontentloaded")
    selecionar_filtros(page)
    executar_pesquisa(page)


def _nada(_page: Page) -> None:
    """Preparação vazia: a exportação da PAUTA GERAL já navega sozinha."""


def _exportar_com_fallback(
    page: Page,
    nome: str,
    exportar: Callable[[Page, str], str],
    preparar_nova_tentativa: Callable[[Page], None],
    cancel_event: Optional[threading.Event],
) -> str:
    """Exporta `nome` com até `MAX_TENTATIVAS_EXPORTACAO` tentativas.

    Antes de cada nova tentativa, verifica se o elaw registrou o relatório
    mesmo com o erro (ex.: o clique "falhou" por timeout, mas o pedido foi
    aceito) — considerando só registros feitos a partir da 1ª tentativa
    desta execução, nunca de outras execuções. Se achar, usa esse ID; senão
    chama `preparar_nova_tentativa` e exporta de novo.

    Cancelamento (`ExecucaoCancelada`) é propagado sem virar nova tentativa.
    Após esgotar as tentativas, relança a última exceção."""
    inicio = datetime.now()
    ultima_exc: Optional[Exception] = None
    for tentativa in range(1, MAX_TENTATIVAS_EXPORTACAO + 1):
        if tentativa > 1:
            checar_cancelamento(cancel_event)
            logger.warning(
                f"Tentativa {tentativa}/{MAX_TENTATIVAS_EXPORTACAO} para '{nome}'...")
        try:
            if tentativa > 1:
                ids = detectar_relatorios_em_processamento(page, [nome], desde=inicio)
                if nome in ids:
                    return ids[nome]
                preparar_nova_tentativa(page)
            return exportar(page, nome)
        except ExecucaoCancelada:
            raise
        except Exception as exc:
            logger.error(f"Erro na tentativa {tentativa} ao exportar '{nome}': {exc}")
            ultima_exc = exc
    raise ultima_exc


def pesquisar(
    page: Page,
    recover: Callable[[], Page],
    pasta: str,
    gerar: list[str],
    so_baixar: dict[str, str],
    on_step: OnStep = None,
    on_report: OnReport = None,
    cancel_event: Optional[threading.Event] = None,
    run_id: Optional[int] = None,
) -> dict[str, str]:
    """Exporta os relatórios de `gerar`, baixa os de `so_baixar` (nome -> ID
    no elaw de uma execução anterior, sem reexportar), aguarda todos ficarem
    prontos e envia pro S3 na pasta `pasta`. Retorna {nome: chave_s3} dos
    relatórios baixados aqui.

    Quem decide o que gerar e o que só baixar é o pipeline (ver
    `modules/retentativa.py`); aqui não há nenhuma heurística de
    reaproveitamento além do fallback de exportação (que só olha registros
    desta própria execução).

    IDs de `so_baixar` que não aparecem mais na lista do elaw são gerados de
    novo, em vez de esperar o timeout por um relatório que não existe mais.

    O ID de cada relatório exportado é gravado no histórico assim que a
    exportação termina (`report_ids`), para uma retentativa futura saber
    quais só precisam ser baixados.

    `recover` fecha o navegador atual, abre um novo, refaz o login e
    retorna a nova página — usado caso a sessão caia durante a espera
    do processamento dos relatórios.

    `on_step` e `on_report`, se informados, reportam o progresso à interface.
    `cancel_event`, se informado, é checado entre as etapas — quando
    marcado, a execução é interrompida com `ExecucaoCancelada`."""
    checar_cancelamento(cancel_event)
    gerar = list(gerar)
    relatorio_ids: dict[str, str] = {}

    # 1. Relatórios que só precisam ser baixados: confere se o ID ainda existe.
    if so_baixar:
        emit_step(on_step, "verificacao", "running")
        presentes = ids_na_lista(page, list(so_baixar.values()))
        if presentes is None:
            logger.warning(
                "Não foi possível conferir os IDs da execução anterior na lista do elaw; "
                "tentando baixá-los mesmo assim.")
        for nome, rid in so_baixar.items():
            if presentes is not None and rid not in presentes:
                logger.warning(
                    f"Relatório '{nome}': ID {rid} da execução anterior não está mais na lista "
                    "do elaw; será gerado de novo.")
                gerar.append(nome)
                continue
            logger.info(f"Relatório '{nome}': só baixando o ID {rid} da execução anterior, sem reexportar.")
            relatorio_ids[nome] = rid
            _registrar_id(run_id, nome, rid)
            emit_report(on_report, nome, "waiting")
        emit_step(on_step, "verificacao", "done")
    else:
        emit_step(on_step, "verificacao", "skipped")

    checar_cancelamento(cancel_event)
    pendentes_geral = [nome for nome in REPORT_NAMES if nome in gerar]
    pauta_pendente = PAUTA_GERAL_NOME in gerar

    # 2. Pesquisa de processos (só se algum relatório da busca geral for gerado).
    if pendentes_geral:
        logger.info("Navegando para a página de pesquisa...")
        page.goto(SEARCH_URL, wait_until="domcontentloaded")

        emit_step(on_step, "filtros", "running")
        selecionar_filtros(page)
        emit_step(on_step, "filtros", "done")

        emit_step(on_step, "pesquisa", "running")
        executar_pesquisa(page)
        emit_step(on_step, "pesquisa", "done")
    else:
        logger.info("Nenhum relatório da pesquisa geral a gerar — pulando filtros e pesquisa.")
        emit_step(on_step, "filtros", "skipped")
        emit_step(on_step, "pesquisa", "skipped")

    # 3. Exportação (cada relatório com fallback de tentativas).
    emit_step(on_step, "exportacao", "running" if (pendentes_geral or pauta_pendente) else "skipped")
    exportacoes: list[tuple[str, Callable[[Page, str], str], Callable[[Page], None]]] = [
        (nome, exportar_para_excel, _reabrir_pesquisa) for nome in pendentes_geral
    ]
    if pauta_pendente:
        exportacoes.append(
            (PAUTA_GERAL_NOME, lambda p, _nome: exportar_pauta_geral(p), _nada))

    for nome, exportar, preparar in exportacoes:
        checar_cancelamento(cancel_event)
        try:
            emit_report(on_report, nome, "waiting")
            rid = _exportar_com_fallback(page, nome, exportar, preparar, cancel_event)
            relatorio_ids[nome] = rid
            _registrar_id(run_id, nome, rid)
        except ExecucaoCancelada:
            raise
        except Exception as exc:
            logger.error(f"Erro ao exportar '{nome}' após {MAX_TENTATIVAS_EXPORTACAO} tentativas: {exc}")
            emit_report(on_report, nome, "error")
    if pendentes_geral or pauta_pendente:
        emit_step(on_step, "exportacao", "done")

    # 4. Espera o processamento e baixa.
    checar_cancelamento(cancel_event)
    emit_step(on_step, "aguardar", "running")
    emit_step(on_step, "download", "running")
    baixados, falhados_download, page = aguardar_e_baixar_relatorios(
        page, relatorio_ids, recover, pasta, on_report, cancel_event=cancel_event)
    emit_step(on_step, "aguardar", "done")
    emit_step(on_step, "download", "done")

    if run_id is not None:
        for nome_rel, id_rel in falhados_download.items():
            history.registrar_relatorio_falhado(run_id, nome_rel, id_rel)

    return baixados

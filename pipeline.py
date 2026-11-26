"""Pipeline de automação (login, pesquisa, exportação e upload dos
relatórios pro S3) — separado de main.py para que este último possa ser só
o ponto de entrada da aplicação (sobe o servidor web), sem risco de
import circular com web.py."""

import logging
import threading
from typing import Callable, Optional

from playwright.sync_api import sync_playwright

import modules.history as history
import modules.storage as storage
from modules.browser import SessaoElaw
from modules.cancel import checar_cancelamento
from modules.elaw import PAUTA_GERAL_NOME, REPORT_NAMES
import modules.credenciais as credenciais
from modules.progress import OnReport, OnStep, emit_report
from modules.retentativa import PlanoRetentativa, planejar
from pesquisar import pesquisar

logger = logging.getLogger(__name__)

TODOS_NOMES = REPORT_NAMES + [PAUTA_GERAL_NOME]
MODOS = ("retentar", "tudo")


def execucao_a_retentar(execucao_id: Optional[int], excluir_id: Optional[int] = None) -> Optional[dict]:
    """A execução que um "retentar" vai refazer: `execucao_id` se informado
    (o que a interface mostrou ao usuário), senão a última execução."""
    if execucao_id is not None:
        return history.get_run(execucao_id)
    return history.ultima_execucao(excluir_id=excluir_id)


def executar(
    on_step: OnStep = None,
    on_report: OnReport = None,
    cancel_event: Optional[threading.Event] = None,
    on_sessao: Optional[Callable[[SessaoElaw], None]] = None,
    run_id: Optional[int] = None,
    usuario: Optional[str] = None,
    modo: str = "retentar",
    retentar_execucao_id: Optional[int] = None,
) -> dict[str, str]:
    """Executa o pipeline completo (login, pesquisa, exportação e upload
    dos relatórios pro S3) e retorna {nome_relatorio: chave_s3}.

    Os arquivos vão para a pasta própria da execução no S3
    (`AAAA-MM-DD/execucao-N/`, ver `modules/storage.py`).

    `modo`:
    - "tudo": gera os 3 relatórios do zero, sem olhar nada que já exista.
    - "retentar" (padrão): refaz a execução `retentar_execucao_id` (ou a
      última, se não informada), relatório por relatório (ver
      `modules/retentativa.py`): o que ela baixou é copiado para a pasta
      desta execução; o que ela exportou mas não baixou é só baixado, pelo
      mesmo ID; o resto é gerado. Sem execução anterior, gera tudo.
    Qualquer outro valor levanta `ValueError`.

    `on_step`/`on_report`, se informados, recebem atualizações de progresso
    — usados pela interface para acompanhar a execução em tempo real.

    `cancel_event`, se informado, é checado entre as etapas do pipeline;
    quando marcado, a execução é interrompida com `ExecucaoCancelada`.
    `on_sessao`, se informado, recebe a `SessaoElaw` assim que o navegador
    abre (antes do login) — permite que quem chamou force o cancelamento
    (fechando o navegador) a qualquer momento."""
    if modo not in MODOS:
        raise ValueError(f"modo inválido: {modo!r} (use 'retentar' ou 'tudo')")

    if run_id is None:
        run_id = history.create_run_record(
            usuario=usuario, modo=modo, retentativa_de=retentar_execucao_id)

    checar_cancelamento(cancel_event)
    pasta = storage.pasta_da_execucao(run_id)
    logger.info(f"Relatórios desta execução vão para a pasta {pasta} no S3.")

    if modo == "tudo":
        logger.info("Modo: gerar tudo novamente — os 3 relatórios serão gerados do zero.")
        plano = PlanoRetentativa(execucao_id=None, gerar=list(TODOS_NOMES))
    else:
        anterior = execucao_a_retentar(retentar_execucao_id, excluir_id=run_id)
        if retentar_execucao_id is not None and anterior is None:
            raise ValueError(f"Execução #{retentar_execucao_id} não encontrada para retentar.")
        plano = planejar(anterior, TODOS_NOMES)
        if plano.execucao_id is None:
            logger.info("Modo: retentar — não há execução anterior; todos os relatórios serão gerados.")
        else:
            logger.info(f"Modo: retentar execução #{plano.execucao_id} — {plano.resumo()}.")

    # Reaproveitados: cópia no próprio S3 para a pasta desta execução.
    resultado: dict[str, str] = {}
    for nome, chave_origem in plano.reaproveitar.items():
        checar_cancelamento(cancel_event)
        chave = storage.copiar_para_execucao(chave_origem, pasta)
        logger.info(f"Relatório '{nome}' reaproveitado da execução #{plano.execucao_id}: {chave}")
        resultado[nome] = chave
        emit_report(on_report, nome, "downloaded", chave)

    if not plano.gerar and not plano.so_baixar:
        logger.info("Nada a gerar nem a baixar — navegador não será aberto.")
        return resultado

    config = credenciais.login_config()

    with sync_playwright() as p:
        # on_sessao é chamado dentro do construtor, antes do login, para que
        # o cancelamento consiga fechar o navegador mesmo durante o login.
        sessao = SessaoElaw(p, config, on_step, on_sessao=on_sessao)
        try:
            baixados = pesquisar(
                sessao.page, sessao.recover, pasta,
                gerar=plano.gerar, so_baixar=plano.so_baixar,
                on_step=on_step, on_report=on_report, cancel_event=cancel_event,
                run_id=run_id,
            )
        finally:
            sessao.close()

    return {**resultado, **baixados}

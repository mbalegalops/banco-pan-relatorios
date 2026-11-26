"""Ciclo de vida do navegador: abrir, logar e recuperar a sessão do elaw."""

import logging
from typing import Callable, Optional

from playwright.sync_api import Browser, Page, Playwright

from modules.cancel import ExecucaoCancelada
from modules.login import LoginConfig, login
from modules.progress import OnStep

logger = logging.getLogger(__name__)


class SessaoElaw:
    """Mantém um navegador logado no elaw, permitindo recriá-lo em caso de
    queda de sessão."""

    def __init__(
        self,
        playwright: Playwright,
        config: LoginConfig,
        on_step: OnStep = None,
        on_sessao: Optional[Callable[["SessaoElaw"], None]] = None,
    ):
        self._playwright = playwright
        self._config = config
        self._on_step = on_step
        self._cancelado = False
        self.browser: Optional[Browser] = None
        self.page: Optional[Page] = None
        # `on_sessao` recebe a sessão já com o navegador aberto, ANTES do
        # login — assim um cancelamento durante o login também fecha o
        # navegador, em vez de esperar o login terminar.
        if on_sessao:
            on_sessao(self)
        self.browser, self.page = self._abrir()

    def _abrir(self) -> tuple[Browser, Page]:
        browser = self._playwright.chromium.launch(
            headless=True, args=["--disable-save-password-bubble"])
        self.browser = browser
        # Ordem importa: `browser` é publicado antes de checar o cancelamento,
        # para que um `cancelar()` concorrente ou feche este navegador ou
        # seja visto aqui.
        if self._cancelado:
            browser.close()
            raise ExecucaoCancelada("Execução cancelada pelo usuário.")
        page = browser.new_page()
        login(page, self._config, on_step=self._on_step)
        return browser, page

    def recover(self) -> Page:
        """Fecha o navegador atual, reabre e refaz o login. Retorna a nova página."""
        logger.warning("Reabrindo navegador e refazendo login...")
        self.close()
        self.browser, self.page = self._abrir()
        return self.page

    def close(self) -> None:
        if self.browser is not None:
            try:
                self.browser.close()
            except Exception:
                pass

    def cancelar(self) -> None:
        """Cancela a sessão a partir de outra thread (ex.: requisição HTTP de
        cancelamento): marca o cancelamento e fecha o navegador, interrompendo
        qualquer chamada do Playwright em andamento (inclusive o login)."""
        self._cancelado = True
        self.close()

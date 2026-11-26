"""Ciclo de vida do navegador: abrir, logar e recuperar a sessão do elaw."""

import logging
import os
import sys
from typing import Callable, Optional

from modules.paths import APP_DIR

# Só redireciona quando empacotado (ver build.ps1/packaging/relatorios.spec):
# em dev, continua usando o cache padrão do Playwright
# (%LOCALAPPDATA%\ms-playwright), que já está populado nesta máquina — nada
# muda para quem roda `python server.py` direto do código-fonte. No .exe
# empacotado, aponta para {app}\pw-browsers (copiado por build.ps1) em vez
# do cache do usuário, que não existe numa instalação limpa. Precisa ser
# setado antes de qualquer uso do Playwright (ver `sync_playwright()` em
# main.py).
if getattr(sys, "frozen", False):
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(APP_DIR / "pw-browsers"))

from playwright.sync_api import Browser, Page, Playwright  # noqa: E402

from modules.cancel import ExecucaoCancelada  # noqa: E402
from modules.login import LoginConfig, login  # noqa: E402
from modules.progress import OnStep  # noqa: E402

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

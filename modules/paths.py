"""Caminhos de dados mutáveis da aplicação.

Tudo fica sob `DATA_DIR` (no container, um volume persistente montado em
/data), nunca relativo ao código-fonte nem ao diretório de trabalho."""

from pathlib import Path

from modules.config import texto

APP_DIR = Path(__file__).resolve().parent.parent

DATA_DIR = Path(texto("DATA_DIR") or APP_DIR / "data")

# Pouso temporário do Playwright antes do upload pro S3 (ver
# modules/download.py) — o Playwright só sabe salvar em disco local, nunca
# direto num destino remoto. Cada arquivo é apagado daqui assim que o
# upload termina; o S3 é a fonte da verdade, não esta pasta.
TEMP_DOWNLOADS_DIR = DATA_DIR / "temp_downloads"

# Log de cada execução enquanto ela roda (enviado ao S3 no fim).
RUN_LOGS_DIR = DATA_DIR / "logs" / "runs"

# Screenshots de diagnóstico (ex.: falha de login no eLaw).
SCREENSHOTS_DIR = DATA_DIR / "logs" / "screenshots"

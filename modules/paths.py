"""Caminhos de dados mutáveis da aplicação."""

from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent

# Pouso temporário do Playwright antes do upload pro S3 (ver
# modules/download.py) — o Playwright só sabe salvar em disco local, nunca
# direto num destino remoto. Cada arquivo é apagado daqui assim que o
# upload termina; o S3 é a fonte da verdade, não esta pasta.
TEMP_DOWNLOADS_DIR = APP_DIR / "temp_downloads"

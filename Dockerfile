# Relatórios · Pan — ferramenta privada do Maestro.
# A tag da imagem precisa bater com playwright==<versão> do requirements.txt:
# o Chromium já vem instalado em /ms-playwright para essa versão.
FROM mcr.microsoft.com/playwright/python:v1.61.0-noble

ARG APP_VERSION=dev
LABEL org.opencontainers.image.title="pan-relatorios" \
      org.opencontainers.image.version="${APP_VERSION}"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    TZ=America/Manaus \
    APP_TZ=America/Manaus \
    DATA_DIR=/data \
    HOST=0.0.0.0 \
    PORT=8080

WORKDIR /app

COPY requirements.txt .
RUN pip install --break-system-packages -r requirements.txt

COPY main.py web.py pipeline.py pesquisar.py VERSION ./
COPY modules ./modules
COPY static ./static

# Dados mutáveis (temp_downloads, logs) no volume /data, gravável pelo
# usuário não root `pwuser` (já existe na imagem base).
RUN mkdir -p /data/temp_downloads /data/logs/runs /data/logs/screenshots \
    && chown -R pwuser:pwuser /data

USER pwuser

EXPOSE 8080
VOLUME ["/data"]

# /health/ready só responde ao loopback (ver modules/seguranca.py).
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"8080\")}/health/ready', timeout=4)" || exit 1

CMD ["python", "main.py"]

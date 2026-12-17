# Painel de Relatórios — Banco Pan (eLaw)

Aplicativo desktop (Tkinter) que automatiza a exportação dos relatórios do
eLaw ("DADOS DO PROCESSO", "ESCRITÓRIO - TAREFAS" e "PAUTA GERAL"), envia os
arquivos para um bucket S3 compartilhado e registra o histórico de execuções
num MongoDB remoto — para que qualquer máquina veja o mesmo status e os
mesmos relatórios, independente de quem rodou a automação.

## Arquitetura

- **`gui.py`** — interface Tkinter (lista de execuções, log ao vivo, botões
  de download). Ponto de entrada da aplicação.
- **`main.py` / `pesquisar.py`** — orquestração do pipeline de automação
  (login, filtros, exportação, download).
- **`modules/`**
  - `browser.py`, `login.py`, `elaw.py`, `download.py`, `cancel.py`,
    `progress.py` — automação Playwright do eLaw.
  - `storage.py` — upload/download dos relatórios no S3.
  - `history.py` — histórico de execuções no MongoDB (status, downloads).
  - `paths.py` — resolução de caminhos (dev vs. `.exe` empacotado).
- **`packaging/`** — script do PyInstaller (`.spec`) e do Inno Setup
  (`.iss`) para gerar o instalador Windows.

## Configuração

Credenciais e conexões ficam num `.env` na raiz do projeto (nunca versionado
— veja `.gitignore`):

```
EMAIL=...
PASS=...

AWS_ACCESS_KEY_ID=...
AWS_SECRET_ACCESS_KEY=...
AWS_REGION=...

# Opcional: endpoint do manifesto de atualização para homologação.
# Em produção, o padrão é o stable.json publicado diretamente no bucket S3.
UPDATE_MANIFEST_URL=https://.../stable.json

MONGO_URI=mongodb://usuario:senha@host:porta/relatorios?authSource=admin
```

As credenciais do eLaw também podem ser editadas em runtime pela própria
GUI (botão "Credenciais").

## Rodando em desenvolvimento

```bash
pip install -r requirements.txt -r requirements-dev.txt
playwright install chromium
python gui.py
```

## Build (instalador Windows)

```powershell
./build.ps1
```

Gera `dist/RelatoriosPan/` (via PyInstaller) usando `VERSION` como fonte
única de versão. O instalador final (`Setup.exe`) é gerado a partir de
`packaging/relatorios.iss` (Inno Setup), que depende da pasta `dist/` já
existir.

## Atualizações automáticas

O aplicativo consulta o manifesto `stable.json` diretamente no S3 ao iniciar.
Sem acesso à internet, ele mostra o aviso e bloqueia novas execuções. Quando
há uma versão mais recente, o painel permite baixá-la, valida o SHA-256 e
inicia silenciosamente o instalador após encerrar o aplicativo.

Para publicar uma release após validar o build:

```powershell
./build.ps1 -Version 2.0.2 -Publish
```

Esse comando envia primeiro o instalador e só então publica o manifesto, para
que os usuários nunca recebam uma referência a um arquivo inexistente. O
prefixo `operacional/orquestra/banco-pan/relatorios/releases/` no S3 precisa
ter leitura disponível aos computadores que usam o aplicativo.

## Deploy do servidor (VPS / Maestro)

A versão servidor roda em Docker na VPS, junto de um MongoDB que é um serviço
do próprio `docker-compose.yml` (volume persistente). O deploy é feito pelo
[`deploy.ps1`](deploy.ps1), executado na máquina local (Windows), dentro da
pasta do projeto. Não há registry: a imagem é gerada localmente e enviada por
SSH.

```powershell
.\deploy.ps1                  # deploy normal (build + envio + recriação)
.\deploy.ps1 -EnviarCompose   # primeiro deploy, ou quando docker-compose.yml/mongo-init mudarem
.\deploy.ps1 -SemBuild        # reenvia a imagem local já existente (ex.: envio caiu no meio)
.\deploy.ps1 -Rollback        # volta para a versão anterior
```

Padrões: servidor `root@189.24.10.50`, pasta `/opt/pan-relatorios`, imagem
`pan-relatorios:latest`, container `pan-relatorios`. Podem ser trocados com
`-Servidor`, `-Pasta`, `-Imagem`, `-Container`, `-UrlSaude`, `-VariavelImagem` e
`-TempoLimite` (segundos de espera do health check; padrão 120).

### Etapas

1. **Ambiente local** — confere Docker, SSH e Dockerfile.
2. **Build** — `docker build`, com a versão lida do arquivo `VERSION`
   (`APP_VERSION`).
3. **Verificação da VPS** — confere pasta, compose, `.env`, Docker e se as
   variáveis obrigatórias estão preenchidas (só os nomes: `MONGO_ROOT_PASSWORD`,
   `MONGO_APP_PASSWORD`, `ELAW_CREDENTIALS_KEY`, `AWS_ACCESS_KEY_ID`,
   `AWS_SECRET_ACCESS_KEY`, `AWS_REGION`). Guarda a imagem atual como
   `pan-relatorios:anterior`, para o rollback.
4. **Envio** — `docker save | ssh ... docker load`.
5. **Recriação e health check** — `docker compose up -d --no-build` recria só o
   serviço da aplicação e o script aguarda o healthcheck do container e um
   HTTP 200 em `http://127.0.0.1:18081/aplicacoes/pan-relatorios/` (testado de
   dentro da VPS, com os headers do Maestro).

### Primeiro deploy

1. Rode `.\deploy.ps1 -EnviarCompose` para criar a pasta e copiar
   `docker-compose.yml` e `mongo-init/`.
2. Na VPS, crie `/opt/pan-relatorios/.env` a partir do `.env.example`, preencha
   as variáveis obrigatórias e rode `chmod 600 /opt/pan-relatorios/.env`.
3. Rode o deploy de novo.

O `.env` **nunca** é copiado pelo script.

### Rollback e falhas

- Se a nova versão não ficar saudável no tempo limite, o script mostra os
  últimos 40 logs do container e sugere o rollback.
- `-Rollback` restaura a imagem `:anterior`. Ela só existe a partir do segundo
  deploy.
- Para não digitar a senha SSH a cada chamada (são várias por deploy), autorize
  uma chave: `ssh-keygen -t ed25519` e `ssh-copy-id root@189.24.10.50`.

> **Atenção:** nunca rode `docker compose down -v`, `docker volume rm` ou
> `docker system prune` na VPS — apagariam o banco de dados (e a VPS tem outras
> aplicações).

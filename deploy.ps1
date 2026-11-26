<#
.SYNOPSIS
    Builda a imagem Docker, envia para a VPS por SSH, recria o container e
    confirma que a aplicação ficou saudável.

.DESCRIPTION
    Etapas (cada uma com barra de progresso e tempo):
      1. Verifica o ambiente local (Docker, SSH, Dockerfile)
      2. Gera a imagem (docker build)
      3. Verifica a VPS (pasta, compose, .env, Docker) e guarda a versão atual como ":anterior"
      4. Envia a imagem (docker save | ssh docker load)
      5. Recria o container e aguarda ele responder (health check)

    O MongoDB roda como container do próprio Compose (serviço "mongo", volume
    persistente): este script nunca o recria nem toca no volume.

    Se algo falhar, o script explica a causa provável e como corrigir.
    Se a nova versão não ficar saudável, mostra os logs e o comando de rollback.

    Parâmetros reutilizáveis em outra aplicação: -Pasta, -Imagem, -Container,
    -UrlSaude e -VariavelImagem.

.EXAMPLE
    .\deploy.ps1 -EnviarCompose                 # primeiro deploy: também copia compose e mongo-init

.EXAMPLE
    .\deploy.ps1                                # deploy normal (build + envio + recriação)

.EXAMPLE
    .\deploy.ps1 -SemBuild                      # reenvia a imagem local já existente

.EXAMPLE
    .\deploy.ps1 -Rollback                      # volta para a versão anterior

.NOTES
    Dica: autorize uma chave SSH (ssh-copy-id) para não digitar a senha a
    cada chamada ao servidor (são várias por deploy).
    Nunca use "docker compose down -v", "docker volume rm" ou "docker system
    prune" na VPS: apagariam o banco de dados.
#>

[CmdletBinding()]
param(
    [ValidatePattern('^[A-Za-z0-9_.-]+(@[A-Za-z0-9_.-]+)?$')]
    [string]$Servidor = "root@189.24.10.50",

    [ValidatePattern('^/[A-Za-z0-9_./-]+$')]
    [string]$Pasta = "/opt/pan-relatorios",

    [ValidatePattern('^[A-Za-z0-9_./:-]+$')]
    [string]$Imagem = "pan-relatorios:latest",

    [ValidatePattern('^[A-Za-z0-9][A-Za-z0-9_.-]*$')]
    [string]$Container = "pan-relatorios",

    # URL testada DENTRO da VPS após subir, pela porta publicada no loopback, com os
    # headers do Maestro (sem eles a aplicação responde 401). Vazio = só confere o
    # estado do container e o healthcheck.
    [ValidatePattern("^[^']*$")]
    [string]$UrlSaude = "http://127.0.0.1:18081/aplicacoes/pan-relatorios/",

    # Variável do docker-compose.yml que define a imagem (sobrescreve o que estiver no .env da VPS).
    [ValidatePattern('^([A-Z_][A-Z0-9_]*)?$')]
    [string]$VariavelImagem = "PAN_IMAGE",

    # Variáveis que precisam estar preenchidas no .env da VPS (só os NOMES são verificados).
    [string[]]$VariaveisObrigatorias = @(
        "MONGO_ROOT_PASSWORD", "MONGO_APP_PASSWORD", "ELAW_CREDENTIALS_KEY",
        "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_REGION"),

    [ValidateRange(10, 900)]
    [int]$TempoLimite = 120,

    # Copia docker-compose.yml e mongo-init/ para a VPS antes do deploy (necessário no primeiro deploy
    # e sempre que o Compose mudar). Nunca copia o .env.
    [switch]$EnviarCompose,
    [switch]$SemBuild,
    [switch]$Rollback
)

$ErrorActionPreference = "Continue"
Set-Location $PSScriptRoot

# --------------------------------------------------------------------------
# Estado e utilitarios de saida
# --------------------------------------------------------------------------
$script:Relogio = [Diagnostics.Stopwatch]::StartNew()
$script:EtapaAtual = 0
$script:TituloEtapa = ""
$script:RelogioEtapa = $null
$script:Concluidas = New-Object System.Collections.Generic.List[object]
$script:TotalEtapas = if ($Rollback) { 2 } elseif ($SemBuild) { 4 } else { 5 }

$SshOpts = @("-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=20")
$Anterior = ($Imagem -replace ':[^:/]+$', '') + ":anterior"

function Format-Duracao([TimeSpan]$t) {
    if ($t.TotalMinutes -ge 1) { return ("{0}m{1:00}s" -f [int][math]::Floor($t.TotalMinutes), $t.Seconds) }
    return ("{0:0.0}s" -f $t.TotalSeconds)
}

function Format-Barra([int]$pct) {
    $largura = 30
    $cheio = [int][math]::Floor($largura * $pct / 100)
    return "[" + ("#" * $cheio) + ("-" * ($largura - $cheio)) + "] $pct%"
}

function Write-Linha([string]$texto, [string]$cor = "Gray") {
    Write-Host $texto -ForegroundColor $cor
}

function Start-Etapa([string]$titulo) {
    $script:EtapaAtual++
    $script:TituloEtapa = $titulo
    $pct = [int][math]::Floor(($script:EtapaAtual - 1) * 100 / $script:TotalEtapas)
    Write-Host ""
    Write-Linha ("==> Etapa {0}/{1}: {2}" -f $script:EtapaAtual, $script:TotalEtapas, $titulo) "Cyan"
    Write-Linha ("    " + (Format-Barra $pct)) "DarkCyan"
    $script:RelogioEtapa = [Diagnostics.Stopwatch]::StartNew()
}

function Complete-Etapa([string]$detalhe) {
    $script:RelogioEtapa.Stop()
    $duracao = Format-Duracao $script:RelogioEtapa.Elapsed
    $script:Concluidas.Add([pscustomobject]@{ Etapa = $script:TituloEtapa; Duracao = $duracao })
    Write-Linha ("    [OK] {0} ({1})" -f $detalhe, $duracao) "Green"
}

function Write-Aviso([string]$texto) {
    Write-Linha "    [AVISO] $texto" "Yellow"
}

function Stop-Deploy([string]$titulo, [string[]]$detalhes = @(), [string[]]$dicas = @()) {
    Write-Host ""
    Write-Linha "[ERRO] $titulo" "Red"
    if ($script:EtapaAtual -gt 0) {
        Write-Linha ("       Falhou na etapa {0}/{1}: {2}" -f $script:EtapaAtual, $script:TotalEtapas, $script:TituloEtapa) "DarkRed"
    }
    foreach ($d in $detalhes) { if ($d) { Write-Linha "       $d" "DarkRed" } }
    if ($dicas.Count -gt 0) {
        Write-Host ""
        Write-Linha "Como resolver:" "Yellow"
        foreach ($d in $dicas) { Write-Linha "  - $d" "Yellow" }
    }
    Write-Host ""
    Write-Linha ("Deploy interrompido após {0}. Nada foi alterado na versão em produção, exceto se indicado acima." -f (Format-Duracao $script:Relogio.Elapsed)) "DarkGray"
    exit 1
}

# Executa um script bash na VPS (via stdin, sem problemas de aspas) e devolve código + linhas.
# $porLinha, se informado, é chamado para cada linha recebida (saída em tempo real).
function Invoke-Remoto([string]$scriptBash, [scriptblock]$porLinha = $null) {
    $scriptBash = $scriptBash -replace "`r`n", "`n"
    $linhas = New-Object System.Collections.Generic.List[string]
    $scriptBash | & ssh @SshOpts $Servidor "bash -s" 2>&1 | ForEach-Object {
        $linha = "$_"
        $linhas.Add($linha)
        if ($porLinha) { & $porLinha $linha }
    }
    return [pscustomobject]@{ Codigo = $LASTEXITCODE; Linhas = $linhas }
}

function Get-DicasSsh([string]$saida) {
    $dicas = New-Object System.Collections.Generic.List[string]
    if ($saida -match 'Permission denied|Authentication failed') {
        $dicas.Add("Usuário ou senha incorretos (ou a chave SSH não foi aceita). Confira o usuário em -Servidor.")
        $dicas.Add("Para não digitar a senha: ssh-keygen -t ed25519 ; ssh-copy-id $Servidor")
    }
    if ($saida -match 'timed out|Connection timed out|No route to host') {
        $dicas.Add("A VPS não respondeu: confira o IP, sua internet/VPN e se o firewall libera a porta 22 para o seu IP.")
    }
    if ($saida -match 'Could not resolve hostname|Name or service not known') {
        $dicas.Add("O nome/IP do servidor não foi encontrado: confira -Servidor.")
    }
    if ($saida -match 'Connection refused') {
        $dicas.Add("O servidor recusou a conexão: o SSH pode estar desligado ou em outra porta.")
    }
    if ($saida -match 'Host key verification failed|REMOTE HOST IDENTIFICATION HAS CHANGED') {
        $dicas.Add("A chave do servidor mudou (VPS recriada?). Se for esperado, rode: ssh-keygen -R <ip-do-servidor>")
    }
    if ($dicas.Count -eq 0) { $dicas.Add("Teste manualmente: ssh $Servidor") }
    return , $dicas.ToArray()
}

# --------------------------------------------------------------------------
# Cabeçalho
# --------------------------------------------------------------------------
Write-Host ""
Write-Linha "=== Deploy: $Container ===" "White"
Write-Linha "    Servidor : $Servidor" "Gray"
Write-Linha "    Pasta    : $Pasta" "Gray"
Write-Linha "    Imagem   : $Imagem" "Gray"
if ($Rollback) { Write-Linha "    Modo     : ROLLBACK (volta para $Anterior)" "Yellow" }
elseif ($SemBuild) { Write-Linha "    Modo     : sem build (usa a imagem local existente)" "Gray" }
if ($EnviarCompose -and -not $Rollback) { Write-Linha "    Compose  : será copiado para a VPS (docker-compose.yml + mongo-init/)" "Gray" }

try {
    # ----------------------------------------------------------------------
    # Etapa: ambiente local
    # ----------------------------------------------------------------------
    if (-not $Rollback) {
        Start-Etapa "Verificando o ambiente local"

        if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
            Stop-Deploy "Docker não encontrado neste computador." @() @(
                "Instale o Docker Desktop e abra um novo terminal.")
        }
        if (-not (Get-Command ssh -ErrorAction SilentlyContinue)) {
            Stop-Deploy "Cliente SSH não encontrado." @() @(
                "Windows: Configurações > Aplicativos > Recursos opcionais > Cliente OpenSSH.")
        }
        if ($EnviarCompose -and -not (Get-Command scp -ErrorAction SilentlyContinue)) {
            Stop-Deploy "scp não encontrado (vem com o Cliente OpenSSH)." @() @(
                "Windows: Configurações > Aplicativos > Recursos opcionais > Cliente OpenSSH.")
        }

        $saidaDocker = (& docker info --format '{{.ServerVersion}}' 2>&1 | ForEach-Object { "$_" }) -join "`n"
        if ($LASTEXITCODE -ne 0) {
            $dicas = New-Object System.Collections.Generic.List[string]
            if ($saidaDocker -match 'dockerDesktopLinuxEngine|cannot find the file|daemon is running|failed to connect') {
                $dicas.Add("O Docker Desktop não está em execução: abra-o e espere o ícone ficar verde.")
            }
            if ($saidaDocker -match '500 Internal Server Error|_ping') {
                $dicas.Add("O motor do Docker ainda está iniciando ou travou: aguarde 1-2 minutos e tente de novo.")
            }
            $dicas.Add("Se persistir: feche o Docker Desktop, rode 'wsl --shutdown' e abra-o de novo.")
            $dicas.Add("Confirme com 'docker info' antes de repetir o deploy.")
            Stop-Deploy "O Docker não está respondendo." @($saidaDocker.Split("`n") | Select-Object -First 4) $dicas.ToArray()
        }

        if (-not $SemBuild -and -not (Test-Path (Join-Path $PSScriptRoot "Dockerfile"))) {
            Stop-Deploy "Dockerfile não encontrado em $PSScriptRoot." @() @(
                "Rode o script de dentro da pasta do projeto, junto do Dockerfile.")
        }
        if ($EnviarCompose -and -not ((Test-Path (Join-Path $PSScriptRoot "docker-compose.yml")) -and (Test-Path (Join-Path $PSScriptRoot "mongo-init")))) {
            Stop-Deploy "docker-compose.yml ou mongo-init/ não encontrados em $PSScriptRoot." @() @(
                "Rode o script de dentro da pasta do projeto.")
        }

        Complete-Etapa ("Docker {0} e SSH disponíveis" -f $saidaDocker.Trim())
    }

    # ----------------------------------------------------------------------
    # Etapa: build
    # ----------------------------------------------------------------------
    if (-not $Rollback -and -not $SemBuild) {
        Start-Etapa "Gerando a imagem $Imagem"
        $versaoApp = "dev"
        $arquivoVersao = Join-Path $PSScriptRoot "VERSION"
        if (Test-Path $arquivoVersao) { $versaoApp = (Get-Content $arquivoVersao -Raw).Trim() }
        & docker build --build-arg "APP_VERSION=$versaoApp" -t $Imagem .
        if ($LASTEXITCODE -ne 0) {
            Stop-Deploy "O build da imagem falhou." @("Veja a saída do docker build acima para a linha exata do erro.") @(
                "Erro ao baixar a imagem base: confira a tag do FROM no Dockerfile e sua conexão.",
                "Erro no pip install: confira o requirements.txt.",
                "'read-only file system' ou erro 500: reinicie o Docker Desktop (veja a etapa 1).")
        }
        $tamanho = (& docker image inspect $Imagem --format '{{.Size}}' 2>$null)
        $mb = if ($tamanho -match '^\d+$') { [math]::Round([double]$tamanho / 1MB) } else { "?" }
        Complete-Etapa "Imagem gerada (versão $versaoApp, $mb MB)"
    }
    elseif (-not $Rollback -and $SemBuild) {
        & docker image inspect $Imagem *> $null
        if ($LASTEXITCODE -ne 0) {
            Stop-Deploy "A imagem $Imagem não existe localmente (usou -SemBuild)." @() @(
                "Rode sem -SemBuild para gerar a imagem.")
        }
    }

    # ----------------------------------------------------------------------
    # Etapa: verificar a VPS
    # ----------------------------------------------------------------------
    Start-Etapa "Verificando a VPS ($Servidor)"

    if ($EnviarCompose -and -not $Rollback) {
        $r = Invoke-Remoto "mkdir -p '$Pasta/mongo-init' && echo '##FIM'"
        if ($r.Codigo -ne 0 -or (($r.Linhas -join "`n") -notmatch '##FIM')) {
            Stop-Deploy "Não foi possível falar com a VPS." @($r.Linhas | Where-Object { $_ } | Select-Object -First 4) (Get-DicasSsh ($r.Linhas -join "`n"))
        }
        $saidaScp = & scp @SshOpts (Join-Path $PSScriptRoot "docker-compose.yml") "${Servidor}:$Pasta/docker-compose.yml" 2>&1 | ForEach-Object { "$_" }
        if ($LASTEXITCODE -ne 0) {
            Stop-Deploy "Falha ao copiar o docker-compose.yml para a VPS." @($saidaScp | Where-Object { $_ } | Select-Object -Last 4) (Get-DicasSsh ($saidaScp -join "`n"))
        }
        $saidaScp = & scp @SshOpts (Join-Path $PSScriptRoot "mongo-init\01-usuario-app.sh") "${Servidor}:$Pasta/mongo-init/01-usuario-app.sh" 2>&1 | ForEach-Object { "$_" }
        if ($LASTEXITCODE -ne 0) {
            Stop-Deploy "Falha ao copiar o mongo-init para a VPS." @($saidaScp | Where-Object { $_ } | Select-Object -Last 4) (Get-DicasSsh ($saidaScp -join "`n"))
        }
        # O script de init precisa de quebras de linha LF.
        $null = Invoke-Remoto "sed -i 's/\r$//' '$Pasta/mongo-init/01-usuario-app.sh'"
        Write-Linha "    docker-compose.yml e mongo-init/ copiados (o .env nunca é copiado)." "DarkGray"
    }

    # Guarda a versão atual como ":anterior" e remove só a imagem que era a ":anterior"
    # (nunca um prune global: a VPS tem outras aplicações).
    $tagAnterior = if ($Rollback) { "" } else {
        @'
if docker image inspect '@@IMG@@' >/dev/null 2>&1; then
  antigo=$(docker image inspect -f '{{.Id}}' '@@ANT@@' 2>/dev/null)
  docker tag '@@IMG@@' '@@ANT@@' && echo '##ANTERIOR_OK'
  atual=$(docker image inspect -f '{{.Id}}' '@@ANT@@' 2>/dev/null)
  if [ -n "$antigo" ] && [ "$antigo" != "$atual" ]; then docker rmi "$antigo" >/dev/null 2>&1 || true; fi
fi
'@.Replace('@@IMG@@', $Imagem).Replace('@@ANT@@', $Anterior)
    }
    $listaVars = ($VariaveisObrigatorias | Where-Object { $_ }) -join " "
    $preflight = @'
cd '@@PASTA@@' 2>/dev/null || { echo '##ERR_PASTA'; exit 0; }
[ -f docker-compose.yml ] || echo '##ERR_COMPOSE'
[ -f mongo-init/01-usuario-app.sh ] || echo '##ERR_MONGOINIT'
[ -f .env ] || echo '##ERR_ENV'
command -v docker >/dev/null 2>&1 || { echo '##ERR_DOCKER'; exit 0; }
docker info >/dev/null 2>&1 || { echo '##ERR_DAEMON'; exit 0; }
docker compose version >/dev/null 2>&1 || echo '##ERR_COMPOSECLI'
if [ -f .env ]; then
  faltando=""
  for v in @@VARS@@; do
    grep -Eq "^${v}=.+" .env || faltando="$faltando $v"
  done
  [ -z "$faltando" ] || echo "##ERR_VARS$faltando"
fi
@@TAGANTERIOR@@
if [ -n '@@VAR@@' ] && grep -q '^@@VAR@@=' .env 2>/dev/null; then echo '##AVISO_VAR'; fi
echo '##FIM'
'@
    $preflight = $preflight.Replace('@@PASTA@@', $Pasta).Replace('@@TAGANTERIOR@@', $tagAnterior).Replace('@@VAR@@', $VariavelImagem).Replace('@@VARS@@', $listaVars)

    $r = Invoke-Remoto $preflight
    $texto = ($r.Linhas -join "`n")

    if ($r.Codigo -ne 0 -or $texto -notmatch '##FIM') {
        Stop-Deploy "Não foi possível falar com a VPS." @($r.Linhas | Where-Object { $_ } | Select-Object -First 4) (Get-DicasSsh $texto)
    }
    if ($texto -match '##ERR_PASTA') {
        Stop-Deploy "A pasta $Pasta não existe na VPS." @() @(
            "Rode o primeiro deploy com -EnviarCompose (cria a pasta e copia o compose e o mongo-init).",
            "Depois crie o .env na VPS a partir do .env.example e rode: chmod 600 $Pasta/.env")
    }
    if ($texto -match '##ERR_COMPOSE' -or $texto -match '##ERR_MONGOINIT') {
        Stop-Deploy "Faltam arquivos do Compose em $Pasta na VPS (docker-compose.yml ou mongo-init/)." @() @(
            "Rode com -EnviarCompose para copiá-los.")
    }
    if ($texto -match '##ERR_ENV') {
        Stop-Deploy "Falta o arquivo .env em $Pasta na VPS (credenciais da aplicação)." @() @(
            "Crie o .env na VPS a partir do .env.example (senhas do Mongo, chave do eLaw, AWS) e rode: chmod 600 $Pasta/.env",
            "O .env nunca é copiado por este script.")
    }
    if ($texto -match '##ERR_VARS(.*)') {
        Stop-Deploy "O .env da VPS está sem valor para:$($Matches[1])" @() @(
            "Edite $Pasta/.env na VPS e preencha essas variáveis (veja o .env.example).",
            "ELAW_CREDENTIALS_KEY: python -c ""from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())""",
            "Senhas do Mongo: openssl rand -hex 24 (só letras, números, _ e -).")
    }
    if ($texto -match '##ERR_DOCKER') {
        Stop-Deploy "O Docker não está instalado na VPS." @() @("Instale o Docker Engine com o plugin Compose.")
    }
    if ($texto -match '##ERR_DAEMON') {
        Stop-Deploy "O Docker da VPS não está respondendo (ou o usuário não tem permissão)." @() @(
            "Na VPS: systemctl status docker",
            "Se não for root, o usuário precisa estar no grupo 'docker'.")
    }
    if ($texto -match '##ERR_COMPOSECLI') {
        Stop-Deploy "O plugin 'docker compose' não está instalado na VPS." @() @("Instale o docker-compose-plugin.")
    }
    if ($texto -match '##AVISO_VAR') {
        Write-Aviso "O .env da VPS define $VariavelImagem; o script a sobrescreve com '$Imagem' (pode remover a linha)."
    }
    if ($Rollback) {
        Complete-Etapa "VPS pronta para o rollback"
    }
    elseif ($texto -match '##ANTERIOR_OK') {
        Complete-Etapa "VPS pronta; versão atual guardada como $Anterior (para rollback)"
    }
    else {
        Complete-Etapa "VPS pronta (primeiro deploy: não havia versão anterior)"
    }

    # ----------------------------------------------------------------------
    # Etapa: enviar a imagem
    # ----------------------------------------------------------------------
    if (-not $Rollback) {
        Start-Etapa "Enviando a imagem para a VPS"
        Write-Linha "    Transferindo (sem barra de progresso: o tempo depende do tamanho da imagem e do link)..." "DarkGray"
        $opts = $SshOpts -join " "
        $saidaEnvio = & cmd /c "docker save $Imagem | ssh $opts $Servidor docker load" 2>&1 | ForEach-Object { "$_" }
        $codigoEnvio = $LASTEXITCODE
        if ($codigoEnvio -ne 0 -or -not (($saidaEnvio -join "`n") -match 'Loaded image')) {
            $dicas = New-Object System.Collections.Generic.List[string]
            $dicas.Add("Se caiu no meio: rode de novo com -SemBuild para reenviar sem refazer o build.")
            $dicas.Add("Confira o espaço em disco da VPS: ssh $Servidor 'df -h /var/lib/docker'")
            Stop-Deploy "Falha ao enviar a imagem." @($saidaEnvio | Where-Object { $_ } | Select-Object -Last 4) $dicas.ToArray()
        }
        Complete-Etapa (($saidaEnvio | Where-Object { $_ -match 'Loaded image' } | Select-Object -Last 1).ToString().Trim())
    }

    # ----------------------------------------------------------------------
    # Etapa: recriar o container e verificar a saúde
    # ----------------------------------------------------------------------
    Start-Etapa $(if ($Rollback) { "Restaurando a versão anterior e verificando" } else { "Recriando o container e verificando a saúde" })

    $retag = if ($Rollback) {
        "docker image inspect '$Anterior' >/dev/null 2>&1 || { echo '##ERR_SEM_ANTERIOR'; exit 93; }`nruim=`$(docker image inspect -f '{{.Id}}' '$Imagem' 2>/dev/null)`ndocker tag '$Anterior' '$Imagem'"
    } else { "ruim=" }
    $prefixoEnv = if ($VariavelImagem) { "$VariavelImagem='$Imagem' " } else { "" }
    $tentativas = [int][math]::Ceiling($TempoLimite / 3)

    # Só o serviço da aplicação é recriado (mongo continua como está, com o volume intacto).
    $deploy = @'
cd '@@PASTA@@' || exit 90
@@RETAG@@
echo '##UP'
@@ENV@@docker compose up -d --no-build 2>&1 || { echo '##ERR_UP'; exit 91; }
echo '##CHECK'
ok=0
for i in $(seq 1 @@N@@); do
  estado=$(docker inspect -f '{{.State.Status}}' '@@CONTAINER@@' 2>/dev/null)
  [ -n "$estado" ] || estado=ausente
  saude=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}-{{end}}' '@@CONTAINER@@' 2>/dev/null)
  [ -n "$saude" ] || saude=-
  code=-
  if [ "$estado" = "running" ] && { [ "$saude" = "healthy" ] || [ "$saude" = "-" ]; }; then
    if [ -n '@@URL@@' ]; then
      code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 -H 'X-Maestro-User-Id: deploy-check' -H 'X-Maestro-User-Name: deploy-check' '@@URL@@' 2>/dev/null)
      [ "$code" = "200" ] && ok=1
    else
      ok=1
    fi
  fi
  echo "##TENT $i $estado $saude $code"
  [ "$ok" = "1" ] && break
  sleep 3
done
if [ "$ok" = "1" ]; then
  if [ -n "$ruim" ]; then docker rmi "$ruim" >/dev/null 2>&1 || true; fi
  echo '##OK'
  exit 0
fi
echo "##TIMEOUT $code"
docker logs --tail 40 '@@CONTAINER@@' 2>&1
exit 92
'@
    $deploy = $deploy.Replace('@@PASTA@@', $Pasta).Replace('@@RETAG@@', $retag).Replace('@@ENV@@', $prefixoEnv).
        Replace('@@N@@', "$tentativas").Replace('@@CONTAINER@@', $Container).Replace('@@URL@@', $UrlSaude)

    $porLinha = {
        param($l)
        if ($l -match '^##TENT (\d+) (\S+) (\S+) (\S+)$') {
            Write-Linha ("    ... tentativa {0}/{1}: container={2} saúde={3} http={4}" -f [int]$Matches[1], $tentativas, $Matches[2], $Matches[3], $Matches[4]) "DarkGray"
        }
        elseif ($l -match '^##') { }
        elseif ($l.Trim()) { Write-Linha "    $l" "DarkGray" }
    }

    $r = Invoke-Remoto $deploy $porLinha
    $texto = ($r.Linhas -join "`n")

    if ($texto -match '##ERR_SEM_ANTERIOR') {
        Stop-Deploy "Não existe versão anterior ($Anterior) na VPS para o rollback." @() @(
            "Ela só é criada a partir do segundo deploy.")
    }
    if ($texto -match '##ERR_UP') {
        Stop-Deploy "O docker compose não conseguiu subir o container." @($r.Linhas | Where-Object { $_ -and $_ -notmatch '^##' } | Select-Object -Last 6) @(
            "Confira o docker-compose.yml e o .env na VPS.",
            "'port is already allocated': outra coisa usa a porta publicada (confira com: ss -ltnp | grep 18081).",
            "'Pool overlaps with other one': a sub-rede PAN_SUBNET conflita com outra rede Docker; escolha outra no .env.",
            "'No such image': o envio da imagem não concluiu; rode de novo.")
    }
    if ($texto -match '##TIMEOUT (\S+)') {
        $codigoHttp = $Matches[1]
        $dicas = New-Object System.Collections.Generic.List[string]
        $dicas.Add("Os logs do container aparecem acima. Causas comuns: variável faltando no .env, Mongo ainda iniciando, S3 inacessível, erro de código.")
        if ($codigoHttp -eq "403") {
            $dicas.Add("HTTP 403: o peer visto pelo app não é o gateway esperado. Veja o IP recusado nos logs ('Acesso recusado ... peer=') e ajuste PAN_GATEWAY/TRUSTED_PROXY_CIDRS (só o IP exato, /32).")
        }
        if ($codigoHttp -eq "404") {
            $dicas.Add("HTTP 404: o prefixo da URL não bate com MAESTRO_BASE_PATH no .env.")
        }
        $dicas.Add("Para voltar a versão anterior agora: .\deploy.ps1 -Rollback")
        $dicas.Add("Para ver o estado: ssh $Servidor 'docker ps -a --filter name=$Container'")
        Stop-Deploy "A nova versão NÃO ficou saudável em $TempoLimite s." @("O container pode estar reiniciando em loop.") $dicas.ToArray()
    }
    if ($r.Codigo -ne 0 -or $texto -notmatch '##OK') {
        Stop-Deploy "A verificação na VPS terminou de forma inesperada (código $($r.Codigo))." @($r.Linhas | Where-Object { $_ } | Select-Object -Last 6) (Get-DicasSsh $texto)
    }

    Complete-Etapa "Aplicação respondendo (healthcheck e HTTP pela porta publicada)"
}
finally {
    $null = $null
}

# --------------------------------------------------------------------------
# Resumo
# --------------------------------------------------------------------------
Write-Host ""
Write-Linha ("    " + (Format-Barra 100)) "Green"
Write-Linha $(if ($Rollback) { "ROLLBACK CONCLUÍDO" } else { "DEPLOY CONCLUÍDO" }) "Green"
Write-Host ""
foreach ($e in $script:Concluidas) {
    Write-Linha ("  [OK] {0,-52} {1}" -f $e.Etapa, $e.Duracao) "Gray"
}
Write-Linha ("  Tempo total: {0}" -f (Format-Duracao $script:Relogio.Elapsed)) "White"
if (-not $Rollback) {
    Write-Host ""
    Write-Linha "Se algo estiver errado na nova versão: .\deploy.ps1 -Rollback" "DarkGray"
}
Write-Host ""

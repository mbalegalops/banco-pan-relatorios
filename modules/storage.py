"""Armazenamento dos relatórios gerados no S3 (bucket compartilhado do
escritório). Toda a interação com S3 fica concentrada aqui, para
`modules/elaw.py` continuar só com automação de página do eLaw.

Layout: cada execução tem sua própria pasta, dentro do dia em que começou:
`{S3_PREFIX_BASE}/AAAA-MM-DD/execucao-N/ARQUIVO.xlsx`. Nada é sobrescrito;
uma retentativa copia (no próprio S3) os relatórios reaproveitados da
execução anterior para a sua pasta, que fica completa por si só."""

import logging
from pathlib import Path
from typing import Optional

import boto3
from botocore.config import Config

from modules.config import agora, inteiro, texto

logger = logging.getLogger(__name__)

# `boto3.client(...)` lê AWS_ACCESS_KEY_ID/AWS_SECRET_ACCESS_KEY do
# ambiente sozinho; a região vem de AWS_REGION.
S3_BUCKET = texto("S3_BUCKET", "mascarenhas-lake")
S3_PREFIX_BASE = texto("S3_PREFIX_BASE", "operacional/orquestra/banco-pan/relatorios")

# Validade das URLs pré-assinadas de download (segundos).
DOWNLOAD_URL_TTL_S = inteiro("DOWNLOAD_URL_TTL_S", 600)

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

_client = None


def _s3():
    global _client
    if _client is None:
        # SigV4 + endpoint regional: o padrão do boto3 pode assinar URLs
        # pré-assinadas com SigV2, recusada em regiões novas.
        _client = boto3.client(
            "s3",
            region_name=texto("AWS_REGION") or None,
            config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}),
        )
    return _client


def pasta_do_dia() -> str:
    """Retorna `AAAA-MM-DD` de hoje (fuso da aplicação) — o "subdiretório"
    (na verdade só um prefixo de chave) onde os relatórios do dia ficam no S3."""
    return agora().strftime("%Y-%m-%d")


def pasta_da_execucao(run_id: int, dia: Optional[str] = None) -> str:
    """Retorna `AAAA-MM-DD/execucao-N` — a pasta (prefixo de chave) onde os
    relatórios da execução `run_id` ficam no S3. `dia` é o dia de início da
    execução (padrão: hoje)."""
    return f"{dia or pasta_do_dia()}/execucao-{run_id}"


def chave(pasta: str, nome_arquivo: str) -> str:
    return f"{S3_PREFIX_BASE}/{pasta}/{nome_arquivo}"


_chave = chave


def copiar_para_execucao(chave_origem: str, pasta: str) -> str:
    """Copia, no próprio S3 (sem baixar), um relatório já existente para a
    pasta `pasta`, mantendo o nome do arquivo. Retorna a nova chave."""
    nome_arquivo = chave_origem.rsplit("/", 1)[-1]
    destino = _chave(pasta, nome_arquivo)
    if destino != chave_origem:
        _s3().copy_object(
            Bucket=S3_BUCKET, Key=destino,
            CopySource={"Bucket": S3_BUCKET, "Key": chave_origem},
        )
        logger.info(f"Relatório copiado no S3: {chave_origem} -> {destino}")
    return destino


def enviar_relatorio(caminho_local: Path, pasta: str) -> str:
    """Envia o arquivo local para o S3, na pasta `pasta`, e retorna a chave."""
    chave = _chave(pasta, caminho_local.name)
    _s3().upload_file(str(caminho_local), S3_BUCKET, chave)
    logger.info(f"Relatório enviado para s3://{S3_BUCKET}/{chave}")
    return chave


def url_download(chave: str, ttl_s: Optional[int] = None) -> str:
    """URL pré-assinada (GET) para o navegador baixar o relatório direto do
    S3. Os relatórios passam de 25 MiB (até centenas de MiB) e não cabem nos
    limites do proxy do Maestro (60 s por requisição, 15 s sem dados)."""
    nome_arquivo = chave.rsplit("/", 1)[-1].replace('"', "")
    return _s3().generate_presigned_url(
        "get_object",
        Params={
            "Bucket": S3_BUCKET,
            "Key": chave,
            "ResponseContentDisposition": f'attachment; filename="{nome_arquivo}"',
            "ResponseContentType": XLSX_MIME,
        },
        ExpiresIn=ttl_s or DOWNLOAD_URL_TTL_S,
    )


def obter_bytes(chave: str) -> bytes:
    """Lê um objeto pequeno do S3 direto para memória (ex.: log de uma
    execução, dezenas de KiB). Relatórios usam `url_download`."""
    return _s3().get_object(Bucket=S3_BUCKET, Key=chave)["Body"].read()


def obter_texto(chave: str) -> str:
    """Igual a `obter_bytes`, decodificado como texto — usado para o log de
    uma execução, servido pela GUI direto do S3 (nunca do disco local)."""
    return obter_bytes(chave).decode("utf-8")


def chave_log(pasta: str, run_id: int) -> str:
    return f"{S3_PREFIX_BASE}/logs/{pasta}/{run_id}.log"


def enviar_log(caminho_local: Path, pasta: str, run_id: int) -> str:
    """Envia o log de uma execução para o S3 (subpasta `logs/`, separada
    dos relatórios) e retorna a chave — gravada em `runs.log_uri` no
    MongoDB, para a GUI buscar o log ali em vez de depender do disco local
    da máquina que rodou a execução."""
    chave = chave_log(pasta, run_id)
    _s3().upload_file(str(caminho_local), S3_BUCKET, chave)
    logger.info(f"Log da execução #{run_id} enviado para s3://{S3_BUCKET}/{chave}")
    return chave

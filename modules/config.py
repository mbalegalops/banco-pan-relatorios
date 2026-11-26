"""Configuração da aplicação, lida exclusivamente de variáveis de ambiente.

Nada aqui lê arquivo `.env`: no servidor, as variáveis chegam pelo
`env_file` do Docker Compose (ver docker-compose.yml e .env.example)."""

import os
import socket
from datetime import datetime

import pytz


def texto(nome: str, padrao: str = "") -> str:
    return os.environ.get(nome, padrao).strip()


def obrigatorio(nome: str) -> str:
    valor = texto(nome)
    if not valor:
        raise RuntimeError(f"Variável de ambiente {nome} não configurada.")
    return valor


def booleano(nome: str, padrao: bool) -> bool:
    valor = texto(nome)
    if not valor:
        return padrao
    return valor.lower() in ("1", "true", "sim", "yes", "on")


def inteiro(nome: str, padrao: int) -> int:
    valor = texto(nome)
    return int(valor) if valor else padrao


# Fuso único da aplicação: horários das execuções, pasta do dia no S3 e
# agendamentos. Padrão UTC-4 (America/Manaus, sem horário de verão).
APP_TZ = pytz.timezone(texto("APP_TZ", "America/Manaus"))


def agora() -> datetime:
    """Data/hora atual no fuso da aplicação, sem tzinfo (formato já gravado
    no histórico do MongoDB)."""
    return datetime.now(APP_TZ).replace(tzinfo=None)


def _base_path(valor: str) -> str:
    valor = "/" + valor.strip().strip("/")
    if valor == "/":
        raise RuntimeError("MAESTRO_BASE_PATH não pode ser a raiz.")
    return valor


# Identifica este processo nos locks/disparos gravados no MongoDB.
INSTANCIA = f"{socket.gethostname()}:{os.getpid()}"


# Prefixo público da aplicação no Maestro, preservado pelo proxy no caminho.
BASE_PATH = _base_path(texto("MAESTRO_BASE_PATH", "/aplicacoes/pan-relatorios"))

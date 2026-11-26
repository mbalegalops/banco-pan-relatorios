"""Credenciais do eLaw, guardadas no MongoDB com a senha cifrada.

- Documento `config/credenciais_elaw`: e-mail em claro (exibido na tela),
  senha cifrada com Fernet (AES-128-CBC + HMAC-SHA256) e quem/quando alterou.
- A chave fica só no servidor, em ELAW_CREDENTIALS_KEY (nunca no MongoDB).
  Aceita várias chaves separadas por vírgula para rotação: a primeira
  cifra, todas decifram.
- A senha nunca sai do servidor: a API só informa se ela existe.

Gerar uma chave:
    python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
"""

from dataclasses import dataclass
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

import modules.history as history
from modules.config import agora, texto
from modules.login import LoginConfig, LoginError

DOC_ID = "credenciais_elaw"


class CredenciaisError(RuntimeError):
    """Chave ausente/inválida ou senha que não pode ser decifrada."""


@dataclass(frozen=True)
class EstadoCredenciais:
    email: str
    tem_senha: bool
    atualizado_em: Optional[str] = None
    atualizado_por: Optional[str] = None


def _fernet() -> MultiFernet:
    chaves = [c.strip() for c in texto("ELAW_CREDENTIALS_KEY").split(",") if c.strip()]
    if not chaves:
        raise CredenciaisError("ELAW_CREDENTIALS_KEY não configurada no servidor.")
    try:
        return MultiFernet([Fernet(c.encode()) for c in chaves])
    except (ValueError, TypeError) as exc:
        raise CredenciaisError("ELAW_CREDENTIALS_KEY inválida (esperada chave Fernet).") from exc


def _colecao():
    return history._database().config


def estado() -> EstadoCredenciais:
    doc = _colecao().find_one({"_id": DOC_ID}) or {}
    return EstadoCredenciais(
        email=doc.get("email") or "",
        tem_senha=bool(doc.get("senha_cifrada")),
        atualizado_em=doc.get("updated_at"),
        atualizado_por=doc.get("updated_by"),
    )


def credenciais_atuais() -> tuple[str, bool]:
    """(email, tem_senha) — nunca a senha em si."""
    e = estado()
    return e.email, e.tem_senha


def salvar(email: str, senha: Optional[str], usuario: str, usuario_id: str) -> None:
    """Grava o e-mail e, se `senha` for informada, a senha cifrada.
    `senha=None` mantém a senha atual (troca só do e-mail)."""
    campos = {
        "email": email,
        "updated_at": agora().isoformat(timespec="seconds"),
        "updated_by": usuario,
        "updated_by_id": usuario_id,
    }
    if senha:
        campos["senha_cifrada"] = _fernet().encrypt(senha.encode("utf-8")).decode("ascii")
    _colecao().update_one({"_id": DOC_ID}, {"$set": campos}, upsert=True)


def login_config() -> LoginConfig:
    """Credenciais decifradas para o login do robô."""
    doc = _colecao().find_one({"_id": DOC_ID}) or {}
    email, cifrada = doc.get("email"), doc.get("senha_cifrada")
    if not email or not cifrada:
        raise LoginError('Credenciais do eLaw não configuradas. Configure em "Credenciais" no painel.')
    try:
        senha = _fernet().decrypt(cifrada.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise CredenciaisError(
            "Não foi possível decifrar a senha do eLaw com ELAW_CREDENTIALS_KEY "
            "(chave trocada?). Cadastre a senha novamente em \"Credenciais\".") from exc
    return LoginConfig(email=email, password=senha)

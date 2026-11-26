"""Controle de acesso do servidor atrás do proxy do Maestro.

Fluxo na VPS: Maestro -> Traefik da VPS -> porta publicada só no loopback
(127.0.0.1:18081) -> container. O peer TCP visto pelo app é o gateway da
rede Docker do Compose (IPAM fixo), então só esse IP exato é confiável.

Regras:
- Peer fora de TRUSTED_PROXY_CIDRS: 403. Só são aceitas entradas de host
  único (/32 ou /128) — nunca uma sub-rede inteira.
- /health/* só a partir do loopback (healthcheck do próprio container).
- Rotas da aplicação exigem X-Maestro-User-Id (injetado pelo proxy): 401.
- Mutações (POST/PUT/PATCH/DELETE) exigem Origin igual à origem pública: 403.
"""

import ipaddress
from dataclasses import dataclass
from typing import Optional
from urllib.parse import unquote

from modules.config import texto

# Gateway da rede Docker definida em docker-compose.yml (IPAM fixo).
GATEWAY_PADRAO = "172.16.3.1/32"

METODOS_MUTACAO = {"POST", "PUT", "PATCH", "DELETE"}
CAMINHOS_HEALTH = ("/health/live", "/health/ready")
LOOPBACK = (ipaddress.ip_network("127.0.0.0/8"), ipaddress.ip_network("::1/128"))

HEADER_USER_ID = "x-maestro-user-id"
HEADER_USER_NAME = "x-maestro-user-name"


def parse_cidrs(valor: str) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    redes = []
    for item in (p.strip() for p in valor.split(",")):
        if not item:
            continue
        rede = ipaddress.ip_network(item, strict=True)
        if rede.num_addresses != 1:
            raise ValueError(
                f"TRUSTED_PROXY_CIDRS aceita só IPs exatos (/32 ou /128), não sub-redes: {item}")
        redes.append(rede)
    if not redes:
        raise ValueError("TRUSTED_PROXY_CIDRS vazio: nenhum proxy confiável.")
    return redes


def _origem_publica(valor: str) -> str:
    valor = valor.strip().rstrip("/")
    if not valor.startswith(("https://", "http://")):
        raise ValueError(f"MAESTRO_PUBLIC_ORIGIN inválida: {valor!r}")
    return valor


TRUSTED_PROXIES = parse_cidrs(texto("TRUSTED_PROXY_CIDRS", GATEWAY_PADRAO))
PUBLIC_ORIGIN = _origem_publica(texto("MAESTRO_PUBLIC_ORIGIN", "https://orquestra.mascarenhasbarbosa.com.br"))


@dataclass(frozen=True)
class Usuario:
    id: str
    nome: str


def _ip(peer: Optional[str]):
    try:
        return ipaddress.ip_address(peer or "")
    except ValueError:
        return None


def peer_confiavel(peer: Optional[str], redes=None) -> bool:
    ip = _ip(peer)
    return ip is not None and any(ip in rede for rede in (redes or TRUSTED_PROXIES))


def peer_loopback(peer: Optional[str]) -> bool:
    ip = _ip(peer)
    return ip is not None and any(ip in rede for rede in LOOPBACK)


def usuario_dos_headers(headers) -> Optional[Usuario]:
    user_id = (headers.get(HEADER_USER_ID) or "").strip()
    if not user_id:
        return None
    # O Maestro envia o nome com encodeURIComponent.
    nome = unquote(headers.get(HEADER_USER_NAME) or "").strip()
    return Usuario(id=user_id, nome=nome or user_id)


def verificar(metodo: str, caminho: str, peer: Optional[str], headers) -> tuple[Optional[int], str, Optional[Usuario]]:
    """Decide o acesso. Retorna (status de erro ou None, motivo, usuário)."""
    if caminho in CAMINHOS_HEALTH:
        if peer_loopback(peer):
            return None, "", None
        return 403, "Acesso negado.", None

    if not peer_confiavel(peer):
        return 403, "Acesso negado: origem da conexão não é o proxy confiável.", None

    usuario = usuario_dos_headers(headers)
    if usuario is None:
        return 401, "Usuário não identificado pelo proxy.", None

    if metodo.upper() in METODOS_MUTACAO:
        origin = (headers.get("origin") or "").rstrip("/")
        if origin != PUBLIC_ORIGIN:
            return 403, "Origin não permitida.", usuario

    return None, "", usuario

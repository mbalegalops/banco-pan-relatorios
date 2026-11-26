"""Plano de retentativa: decide, para cada relatório, o que fazer ao
retentar uma execução anterior. É a única fonte da verdade dessa regra —
usada tanto pelo pipeline (para executar) quanto pela interface (para
mostrar ao usuário, antes de confirmar, exatamente o que vai acontecer).

Regra, por relatório da execução anterior:
- baixado com sucesso (`downloads`)              -> "reaproveitar" (copia o arquivo)
- exportado no elaw mas não baixado (tem ID)     -> "so_baixar"    (mesmo ID)
- não chegou a ser exportado                     -> "gerar"        (exporta de novo)
"""

from dataclasses import dataclass, field
from typing import Optional

REAPROVEITAR = "reaproveitar"
SO_BAIXAR = "so_baixar"
GERAR = "gerar"


@dataclass
class PlanoRetentativa:
    execucao_id: Optional[int]
    reaproveitar: dict[str, str] = field(default_factory=dict)  # nome -> chave S3
    so_baixar: dict[str, str] = field(default_factory=dict)     # nome -> ID no elaw
    gerar: list[str] = field(default_factory=list)

    def acao(self, nome: str) -> str:
        if nome in self.reaproveitar:
            return REAPROVEITAR
        if nome in self.so_baixar:
            return SO_BAIXAR
        return GERAR

    def resumo(self) -> str:
        def lista(nomes) -> str:
            return ", ".join(nomes) if nomes else "nenhum"
        return (
            f"reaproveitar: {lista(self.reaproveitar)}; "
            f"só baixar: {lista(f'{n} (ID {i})' for n, i in self.so_baixar.items())}; "
            f"gerar: {lista(self.gerar)}"
        )


def planejar(anterior: Optional[dict], todos_nomes: list[str]) -> PlanoRetentativa:
    """Monta o plano para retentar `anterior` (documento do histórico, como
    devolvido por `history.get_run`/`ultima_execucao`). Sem execução
    anterior, tudo é gerado."""
    if not anterior:
        return PlanoRetentativa(execucao_id=None, gerar=list(todos_nomes))

    downloads = anterior.get("downloads") or {}
    # `report_ids` existe a partir desta versão; execuções antigas só têm
    # os IDs dos que falharam no download (`failed_reports`).
    ids = {**(anterior.get("failed_reports") or {}), **(anterior.get("report_ids") or {})}

    plano = PlanoRetentativa(execucao_id=anterior.get("id"))
    for nome in todos_nomes:
        if downloads.get(nome):
            plano.reaproveitar[nome] = downloads[nome]
        elif ids.get(nome):
            plano.so_baixar[nome] = ids[nome]
        else:
            plano.gerar.append(nome)
    return plano

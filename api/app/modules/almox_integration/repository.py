"""Consulta do estado das propostas para a conciliação do Almox+."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.app.modules.almox_integration.state import ESTADOS, LIBERADA, RETIRADA, almox_state
from api.app.modules.proposals.domain import INITIAL_STATUS
from api.app.modules.proposals.models import Proposal
from api.app.modules.proposals.number_key import match_key
from api.app.modules.proposals.number_lookup import number_match_clause, resolve_candidates, row_match_key

LIMITE_RESULTADOS = 5000
#: Resposta para um número pedido que a produção não conhece, ou que ainda não foi liberado.
NAO_LIBERADA = "NAO_LIBERADA"
DESCONHECIDA = "DESCONHECIDA"


def _item(proposal: Proposal, estado: str, pedido: str | None = None) -> dict[str, Any]:
    """``numero_proposta_nomus`` e o numero PEDIDO (ou o oficial, quando nao houve pedido); ``numero_oficial`` e o da proposta."""
    return {
        "numero_proposta_nomus": pedido if pedido is not None else proposal.proposal_number,
        "numero_oficial": proposal.proposal_number,
        "estado": estado,
        "atualizado_em": proposal.updated_at.isoformat() if proposal.updated_at else None,
    }


async def listar_estados(
    session: AsyncSession, *, estado: str | None, numeros: list[str]
) -> list[dict[str, Any]]:
    """Estado das propostas pedidas por número ou, sem números, de todas num ``estado``."""
    if numeros:
        return await _por_numeros(session, numeros)
    assert estado in ESTADOS
    consulta = select(Proposal).where(Proposal.active.is_(True), Proposal.is_partial.is_(False))
    if estado == RETIRADA:
        consulta = consulta.where(Proposal.is_cancelled.is_(True))
    elif estado == LIBERADA:
        consulta = consulta.where(
            Proposal.is_cancelled.is_(False),
            Proposal.is_completed.is_(False),
            Proposal.current_status.is_not(None),
            Proposal.current_status != INITIAL_STATUS,
        )
    else:
        consulta = consulta.where(Proposal.is_cancelled.is_(False))
    consulta = consulta.order_by(Proposal.updated_at.desc()).limit(LIMITE_RESULTADOS)
    propostas = (await session.scalars(consulta)).all()
    return [_item(p, estado) for p in propostas if almox_state(p) == estado]


async def _por_numeros(session: AsyncSession, numeros: list[str]) -> list[dict[str, Any]]:
    """Estado por numero pedido, casando pela chave canonica (`CP 5252` == `cp05252`).

    Um item por numero PEDIDO (texto repetido, sem caixa/espacos nas pontas, vale uma vez): ``numero_proposta_nomus``
    repete o pedido e ``numero_oficial`` traz o numero da proposta achada (``None`` quando desconhecida). Chave com
    mais de uma proposta (duplicata antiga): ``resolve_candidates`` (viva vence cancelada; depois texto identico ao
    pedido); sem uma unica vencedora, ``DESCONHECIDA`` (nunca escolhe a esmo)."""
    pedidos: dict[str, str] = {}
    for numero in numeros:
        if numero.strip():
            pedidos.setdefault(numero.strip().lower(), numero)
    consulta = select(Proposal).where(
        Proposal.active.is_(True), Proposal.is_partial.is_(False), number_match_clause(pedidos.values()),
    ).order_by(Proposal.id)
    encontradas: dict[str, list[Proposal]] = {}
    for p in (await session.scalars(consulta)).all():
        encontradas.setdefault(row_match_key(p), []).append(p)
    itens: list[dict[str, Any]] = []
    for pedido in pedidos.values():
        candidatas = resolve_candidates(encontradas.get(match_key(pedido), []), pedido)
        if len(candidatas) != 1:
            itens.append(
                {"numero_proposta_nomus": pedido, "numero_oficial": None, "estado": DESCONHECIDA, "atualizado_em": None}
            )
        else:
            itens.append(_item(candidatas[0], almox_state(candidatas[0]) or NAO_LIBERADA, pedido))
    return itens

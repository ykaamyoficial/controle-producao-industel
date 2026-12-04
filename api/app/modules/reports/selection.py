"""Linhas da exportacao da selecao: so sai o que a lista da propria area mostra."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import lazyload

from api.app.modules.proposals import service as proposals
from api.app.modules.proposals.models import Proposal, ProposalItem
from api.app.modules.reports.labels import area_status_label, current_location


# shortcut: cada exportacao monta a lista inteira da area ate este teto; filtrar por id no SQL se ficar lento.
LIMITE_RELATORIO = 20000

SELECTION_COLUMNS = (
    ("proposta", "Proposta"),
    ("cliente", "Cliente"),
    ("obra_site", "Obra/Site"),
    ("etapa_status", "Etapa/Status"),
    ("prazo", "Prazo"),
    ("peso_saldo", "Peso/Saldo"),
    ("id", "ID"),
    ("tipo", "Tipo"),
    ("pedido", "PD / Pedido"),
    ("lote", "Lote"),
)


async def _visible_ids(session: AsyncSession, area: str) -> set[int]:
    page = {"limit": LIMITE_RELATORIO, "offset": 0}
    if area == "general":
        filters = dict.fromkeys(
            ("proposal_number", "customer", "project", "current_area", "current_status", "is_partial", "is_cancelled", "is_completed", "date_from", "date_to", "updated_after")
        )
        result = await proposals.list_proposals(session, **filters, sort_by="synced_at", sort_dir="desc", **page)
    elif area == "partials":
        result = await proposals.list_partial_proposals(session, search=None, **page)
    elif area == "warehouse":
        result = await proposals.list_warehouse_proposals(session, search=None, status=None, **page)
    elif area == "production":
        result = await proposals.list_production_proposals(session, search=None, status=None, **page)
    elif area == "shipping":
        result = await proposals.list_expedition_proposals(session, search=None, **page)
    elif area == "galvanization":
        result = await proposals.list_galvanization_candidates(session, search=None, **page)
        return {row.proposal_id for row in result.items}
    else:
        raise ValueError(area)
    return {row.id for row in result.items}


def _row(proposal: Proposal) -> dict[str, str]:
    kind = proposal.process_type or "PRINCIPAL"
    area, _label, status = current_location(
        {
            "tipo_processo": kind,
            "status_geral": proposal.general_status or proposal.current_status,
            "status_producao": proposal.production_status,
            "status_galvanizacao": proposal.galvanization_status,
            "status_expedicao": proposal.shipping_status,
        }
    )
    progress = proposals._production_list_item(proposal).progress
    weight = f"{progress.produced_weight.normalize():f}/{progress.total_weight.normalize():f} kg" if progress.weight_known_items else "-"
    partial = proposal.parent_proposal_id and proposal.partial_number
    return {
        "proposta": proposal.proposal_number,
        "cliente": proposal.customer_name,
        "obra_site": proposal.project_name or "",
        "etapa_status": area_status_label(area, status) if status else "-",
        "prazo": proposal.deadline_date.strftime("%d/%m/%Y") if proposal.deadline_date else "",
        "peso_saldo": weight,
        "id": f"{proposal.parent_proposal_id}-P{proposal.partial_number}" if partial else str(proposal.id),
        "tipo": kind,
        "pedido": proposal.order_reference or "",
        "lote": proposal.lot or "",
    }


async def selection_rows(session: AsyncSession, area: str, ids: list[int]) -> list[dict[str, str]]:
    visible = await _visible_ids(session, area)
    wanted = [proposal_id for proposal_id in dict.fromkeys(ids) if proposal_id in visible]
    if not wanted:
        return []
    stmt = (
        select(Proposal)
        .options(lazyload("*"), proposals._lean_items(ProposalItem.expedition_item, ProposalItem.production_allocations_sent, ProposalItem.production_allocations_received))
        .where(Proposal.id.in_(wanted))
        # as listas acima ja deixaram estes objetos na sessao com menos relacoes carregadas.
        .execution_options(populate_existing=True)
    )
    found = {proposal.id: proposal for proposal in (await session.execute(stmt)).scalars().unique()}
    return [_row(found[proposal_id]) for proposal_id in wanted]

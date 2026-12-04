"""Dashboard Executivo no servidor: formulas de app/services/api_reports.py::ApiExecutiveDashboardService."""

from __future__ import annotations

import sys
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.app.modules.auth.models import User
from api.app.modules.auth.permissions import EXPEDITION_VIEW, FISCAL_VIEW, GALVANIZATION_VIEW, PRODUCTION_VIEW
from api.app.modules.logistics.calendar_rules import local_today
from api.app.modules.proposals import service as proposals
from api.app.modules.proposals.models import Proposal, ProposalItem
from api.app.modules.reports.dashboard import can_view, parent_proposals
from api.app.modules.reports.operational import ACTIVE_EXPEDITION, ACTIVE_PRODUCTION, limit_warning, number_text, text_matches
from api.app.modules.reports.schemas import ExecAlert, ExecArea, ExecCard, ExecClient, ExecutiveResponse
from api.app.modules.reports.selection import LIMITE_RELATORIO


FINISHED = {"ENTREGUE", "CANCELADA", "FINALIZADO"}
_RETURNED_LOAD = "RETORNADA_GALVANIZACAO"
_WARNINGS = ("Dashboard executivo lido pela API/PostgreSQL.", "Tempos medios por area aguardam endpoint analitico dedicado da API.")


def _filter_row(proposal, *, area: str | None, status_geral: str, status_localizacao: str, **extra) -> dict:
    return {
        "proposta": proposal.proposal_number,
        "cliente": proposal.customer_name,
        "obra_site": proposal.project_name,
        "lote": proposal.lot,
        "localizacao": (area or "CONTROLE_GERAL").replace("_", " "),
        "status_geral": status_geral,
        "status_localizacao": status_localizacao,
        **extra,
    }


def _filtered(rows: list[dict], filtros: Mapping[str, str]) -> list[dict]:
    """`_filter_dashboard_proposals`: os mesmos filtros valem para propostas, producao e expedicao."""
    for key in ("proposta", "cliente", "obra_site", "lote"):
        needle = (filtros.get(key) or "").strip()
        if needle:
            rows = [row for row in rows if text_matches(key, needle, row[key])]
    for key, fields in (("area", ("localizacao", "status_geral")), ("status", ("status_geral", "status_localizacao"))):
        needle = (filtros.get(key) or "").strip().upper()
        if needle:
            rows = [row for row in rows if any(needle in row[field].upper() for field in fields)]
    return rows


async def _general_rows(session: AsyncSession) -> list[dict]:
    weights = dict(
        (await session.execute(
            select(ProposalItem.proposal_id, func.sum(ProposalItem.total_weight))
            .join(Proposal, Proposal.id == ProposalItem.proposal_id)
            .where(Proposal.parent_proposal_id.is_(None), ProposalItem.active.is_(True))
            .group_by(ProposalItem.proposal_id)
        )).all()
    )
    return [
        _filter_row(
            p, area=p.current_area, status_geral=p.current_status or "", status_localizacao=p.current_status or "",
            id=p.id, prazo=p.deadline_date, peso=weights.get(p.id) or Decimal("0"),
        )
        for p in await parent_proposals(session)
    ]


async def _production_rows(session: AsyncSession) -> list[dict]:
    session.expunge_all()
    page = await proposals.list_production_proposals(session, search=None, status=None, limit=sys.maxsize, offset=0)
    return [
        _filter_row(
            r, area=r.current_area, status_geral=r.general_status or r.current_status or "", status_localizacao=r.current_status or r.general_status or "",
            status=r.production_status or "", peso=r.progress.produced_weight,
        )
        for r in page.items
    ]


async def _expedition_rows(session: AsyncSession) -> tuple[list[dict], bool]:
    session.expunge_all()
    page = await proposals.list_expedition_proposals(session, search=None, limit=LIMITE_RELATORIO, offset=0)
    rows = [
        _filter_row(
            r, area="EXPEDICAO" if r.shipping_status != "ENTREGUE" else "FINALIZADO", status_geral=r.general_status or "EM_EXPEDICAO",
            status_localizacao=r.shipping_status or "",
            # pendencia 5 do dono: o "peso expedido" soma a quantidade de unidades entregues, como no desktop.
            status=r.shipping_status or "", peso=r.delivered_quantity,
        )
        for r in page.items
    ]
    return rows, page.total > LIMITE_RELATORIO


def _total(rows, field: str = "peso") -> Decimal:
    return sum((Decimal(str(row[field] or 0)) for row in rows), Decimal("0"))


def _count(value: int | None) -> str | None:
    return None if value is None else str(value)


def _weight(value: Decimal | None) -> str | None:
    return None if value is None else number_text(value)


def _ranking(rows: list[dict]) -> list[ExecClient]:
    grouped: dict[str, list] = {}
    for row in rows:
        entry = grouped.setdefault(row["cliente"] or "Sem cliente", [0, Decimal("0")])
        entry[0] += 1
        entry[1] += row["peso"]
    ordered = sorted(grouped.items(), key=lambda item: (-item[1][1], -item[1][0], item[0]))[:10]
    return [ExecClient(customer_name=name, proposals=count, weight_kg=number_text(weight)) for name, (count, weight) in ordered]


async def executive_dashboard(session: AsyncSession, user: User, filtros: Mapping[str, str]) -> ExecutiveResponse:
    # permissoes lidas antes de qualquer expunge da sessao.
    see = {code: can_view(user, code) for code in (PRODUCTION_VIEW, GALVANIZATION_VIEW, EXPEDITION_VIEW, FISCAL_VIEW)}
    warnings = list(_WARNINGS)
    rows = _filtered(await _general_rows(session), filtros)
    today = local_today()
    open_rows = [r for r in rows if r["prazo"] and r["status_geral"] not in FINISHED]
    overdue = sorted((r for r in open_rows if r["prazo"] < today), key=lambda r: (r["prazo"], r["proposta"]))
    next_week = sum(1 for r in open_rows if today <= r["prazo"] <= today + timedelta(days=7))

    produced = active_production = remanagements = None
    if see[PRODUCTION_VIEW]:
        production = _filtered(await _production_rows(session), filtros)
        produced = _total(production)
        active_production = sum(1 for r in production if r["status"] in ACTIVE_PRODUCTION)
        # pendencia 5 do dono: "Remanejamentos" conta itens pendentes de fabricacao.
        remanagements = sum(1 for r in production if r["status"] == "ITEM_PENDENTE_FABRICACAO")

    sent = returned = open_loads = None
    if see[GALVANIZATION_VIEW]:
        session.expunge_all()
        # as cargas nao passam pelos filtros (igual ao desktop).
        loads = (await proposals.list_galvanization_loads(session, status=None, search=None, limit=sys.maxsize, offset=0)).items
        sent = sum((load.total_weight for load in loads), Decimal("0"))
        returned = sum((load.total_weight for load in loads if load.status == _RETURNED_LOAD), Decimal("0"))
        open_loads = sum(1 for load in loads if load.status != _RETURNED_LOAD)

    delivered = active_expedition = None
    if see[EXPEDITION_VIEW]:
        expedition, truncated = await _expedition_rows(session)
        if truncated:
            warnings.append(limit_warning())
        expedition = _filtered(expedition, filtros)
        delivered = _total((r for r in expedition if r["status"] == "ENTREGUE"))
        active_expedition = sum(1 for r in expedition if r["status"] in ACTIVE_EXPEDITION)

    fiscal = await proposals.fiscal_indicators(session) if see[FISCAL_VIEW] else None

    def card(key: str, title: str, value: str | None, unit: str = "") -> ExecCard:
        return ExecCard(key=key, title=title, value=value, unit=unit)

    def fiscal_card(key: str, title: str, field: str, unit: str = "") -> ExecCard:
        value = None if fiscal is None else getattr(fiscal, field)
        return card(key, title, _weight(value) if unit else _count(value), unit)

    return ExecutiveResponse(
        operational_cards=[
            card("peso_produzido", "Peso produzido", _weight(produced), "kg"),
            card("peso_enviado_galvanizacao", "Peso enviado galvanizacao", _weight(sent), "kg"),
            card("peso_retornado_galvanizacao", "Peso retornado galvanizacao", _weight(returned), "kg"),
            card("peso_expedido", "Peso expedido", _weight(delivered), "kg"),
            card("atrasadas", "Propostas atrasadas", str(len(overdue))),
            card("vencendo_7_dias", "Vencendo em 7 dias", str(next_week)),
            card("remanejamentos", "Remanejamentos", _count(remanagements)),
            card("pendencias_criticas", "Pendencias criticas", _count(None if fiscal is None else len(overdue) + fiscal.entregues_sem_nf)),
        ],
        fiscal_cards=[
            fiscal_card("falta_emitir", "Falta emitir NF", "falta_emitir"),
            fiscal_card("nf_parcial", "NF parcial", "nf_parcial"),
            fiscal_card("nf_emitida", "NF emitida", "nf_emitida"),
            fiscal_card("entregue_sem_nf", "Entregue sem NF", "entregues_sem_nf"),
            fiscal_card("peso_pendente", "Peso fiscal pendente", "peso_pendente", "kg"),
            fiscal_card("peso_faturado", "Peso fiscal faturado", "peso_faturado", "kg"),
            fiscal_card("mais_7_dias", "+7 dias sem emissao", "mais_7_dias_sem_emissao"),
        ],
        areas=[
            ExecArea(area="producao", count=active_production, weight_kg=_weight(produced)),
            ExecArea(area="galvanizacao_enviada", count=open_loads, weight_kg=_weight(sent)),
            ExecArea(area="galvanizacao_retornada", count=None, weight_kg=_weight(returned)),
            ExecArea(area="expedicao", count=active_expedition, weight_kg=_weight(delivered)),
            ExecArea(area="pendencia_remanejamento", count=remanagements, weight_kg=None),
        ],
        ranking=_ranking(rows),
        alerts=[ExecAlert(proposal_id=r["id"], proposal_number=r["proposta"], customer_name=r["cliente"], deadline=r["prazo"], message="Proposta atrasada") for r in overdue[:20]],
        alerts_total=len(overdue),
        warnings=warnings,
        generated_at=datetime.now(UTC),
    )

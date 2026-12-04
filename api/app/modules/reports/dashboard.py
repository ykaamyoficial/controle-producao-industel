"""Painel Geral no servidor: contagens de app/services/backend_adapter.py (dashboard, dashboard_charts, prazos)."""

from __future__ import annotations

import sys
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import lazyload

from api.app.core import error_codes
from api.app.core.exceptions import ApiError, PermissionDeniedError
from api.app.modules.auth.models import User
from api.app.modules.auth.permissions import EXPEDITION_VIEW, FISCAL_VIEW, GALVANIZATION_VIEW, PRODUCTION_VIEW
from api.app.modules.auth.service import effective_permissions
from api.app.modules.logistics.calendar_rules import local_today
from api.app.modules.proposals import service as proposals
from api.app.modules.proposals.models import FiscalRecord, Proposal
from api.app.modules.reports.labels import STATUS_LABELS, area_status_label, current_location, fiscal_status_label, status_label
from api.app.modules.reports.schemas import DashboardNumber, DashboardResponse, DashboardRow
from api.app.modules.reports.selection import LIMITE_RELATORIO


_METRICS = (
    ("ativas", "Ativas"),
    ("vencidos", "Vencidos"),
    ("proximos_7_dias", "Próx. 7 dias"),
    ("producao", "Produção"),
    ("galvanizacao", "Galvanização"),
    ("expedicao", "Expedição"),
    ("entregues", "Entregues"),
)
_AREAS = (("producao", "Produção"), ("galvanizacao", "Galvanização"), ("expedicao", "Expedição"), ("fiscal", "Fiscal"))
_DEADLINES = (("vencidos", "Vencidos"), ("hoje", "Hoje"), ("proximos_7_dias", "Próx. 7 dias"), ("no_prazo", "No prazo"), ("entregues", "Entregues"))
_VIEW = {"producao": PRODUCTION_VIEW, "galvanizacao": GALVANIZATION_VIEW, "expedicao": EXPEDITION_VIEW, "fiscal": FISCAL_VIEW}


def can_view(user: User, permission: str) -> bool:
    return user.is_superuser or permission in effective_permissions(user)


async def parent_proposals(session: AsyncSession) -> list[Proposal]:
    """Todas as propostas mae (o Controle Geral), soltas da sessao para nao atrapalhar as listas de area."""
    stmt = select(Proposal).options(lazyload("*")).where(Proposal.parent_proposal_id.is_(None)).order_by(Proposal.updated_at.desc().nulls_last(), Proposal.id)
    rows = list((await session.execute(stmt)).scalars())
    session.expunge_all()
    return rows


async def _withdrawn_ids(session: AsyncSession) -> set[int]:
    stmt = select(FiscalRecord.proposal_id).join(FiscalRecord.proposal).where(*proposals._fiscal_base_conditions(), FiscalRecord.fiscal_situation == "NF_RETIRADA_CLIENTE")
    return set((await session.execute(stmt)).scalars())


def _deadline_buckets(rows: list[Proposal], withdrawn: set[int], today: date) -> dict[str, list[Proposal]]:
    buckets: dict[str, list[Proposal]] = {key: [] for key, _label in _DEADLINES}
    for row in rows:
        if row.id in withdrawn:
            continue
        if row.current_status == "ENTREGUE":
            buckets["entregues"].append(row)
            continue
        due = row.deadline_date
        if row.current_status in ("CANCELADA", "FINALIZADO") or due is None:
            continue
        if due < today:
            buckets["vencidos"].append(row)
        elif due == today:
            buckets["hoje"].append(row)
        elif due <= today + timedelta(days=7):
            buckets["proximos_7_dias"].append(row)
        else:
            buckets["no_prazo"].append(row)
    return buckets


class _General:
    """Recortes das propostas mae usados pelos numeros e pelas linhas, para os dois baterem."""

    def __init__(self, rows: list[Proposal], withdrawn: set[int]):
        kept = [row for row in rows if row.id not in withdrawn]
        self.deadlines = _deadline_buckets(rows, withdrawn, local_today())
        self.by_status: dict[str, list[Proposal]] = {}
        for row in kept:
            status = row.current_status or "-"
            if status.upper() != "ENTREGUE":
                self.by_status.setdefault(status, []).append(row)
        self.metrics = {
            "ativas": [row for row in kept if row.current_status not in ("ENTREGUE", "CANCELADA")],
            "vencidos": self.deadlines["vencidos"],
            "proximos_7_dias": self.deadlines["proximos_7_dias"],
            "entregues": [row for row in rows if row.current_status == "ENTREGUE"],
        }


async def _general(session: AsyncSession) -> _General:
    withdrawn = await _withdrawn_ids(session)
    return _General(await parent_proposals(session), withdrawn)


async def _queue(session: AsyncSession, key: str, limit: int) -> tuple[int, list[tuple]]:
    """(total, [(id, numero, cliente, obra, area, status)]) das filas de area."""
    session.expunge_all()
    if key == "producao":
        page = await proposals.list_production_proposals(session, search=None, status=None, limit=limit, offset=0)
        return page.total, [(r.id, r.proposal_number, r.customer_name, r.project_name, "Producao", area_status_label("PRODUCAO", r.production_status)) for r in page.items]
    if key == "expedicao":
        page = await proposals.list_expedition_proposals(session, search=None, limit=limit, offset=0)
        return page.total, [(r.id, r.proposal_number, r.customer_name, r.project_name, "Expedicao", area_status_label("EXPEDICAO", r.shipping_status)) for r in page.items]
    # galvanizacao: uma linha por proposta, nao por item candidato.
    page = await proposals.list_galvanization_candidates(session, search=None, limit=sys.maxsize, offset=0)
    found = {r.proposal_id: (r.proposal_id, r.proposal_number, r.customer_name, r.project_name, "Galvanizacao", area_status_label("GALVANIZACAO", "AGUARDANDO_ENVIO")) for r in page.items}
    return len(found), list(found.values())[:limit]


def _focus(numbers: dict[str, int | None]) -> str:
    """Texto de app/ui/dashboard_page.py::_focus_text, sobre as filas que o usuario enxerga."""
    queues = [(label, numbers[key]) for key, label in _METRICS if key in ("producao", "galvanizacao", "expedicao") and numbers[key] is not None]
    if not queues:
        queue_text = "filas sem permissao de acesso"
    else:
        label, value = max(queues, key=lambda item: item[1])
        queue_text = f"maior fila em {label} ({value})" if value else "sem filas operacionais"
    alerts = []
    if numbers["vencidos"]:
        alerts.append(f"{numbers['vencidos']} vencida(s)")
    if numbers["proximos_7_dias"]:
        alerts.append(f"{numbers['proximos_7_dias']} vencendo em 7 dias")
    return f"Foco operacional: {queue_text}. Alertas: {', '.join(alerts) or 'sem atrasos críticos'}."


async def dashboard(session: AsyncSession, user: User) -> DashboardResponse:
    visible = {key: can_view(user, permission) for key, permission in _VIEW.items()}
    general = await _general(session)
    numbers: dict[str, int | None] = {key: len(rows) for key, rows in general.metrics.items()}
    for key in ("producao", "expedicao", "galvanizacao"):
        numbers[key] = (await _queue(session, key, 0))[0] if visible[key] else None
    fiscal = None
    if visible["fiscal"]:
        indicators = await proposals.fiscal_indicators(session)
        fiscal = indicators.falta_emitir + indicators.nf_parcial
    areas = {**numbers, "fiscal": fiscal}
    return DashboardResponse(
        metrics=[DashboardNumber(key=key, label=label, value=numbers[key]) for key, label in _METRICS],
        areas=[DashboardNumber(key=key, label=label, value=areas[key]) for key, label in _AREAS],
        statuses=[DashboardNumber(key=status, label=status_label(status), value=len(rows)) for status, rows in general.by_status.items()],
        deadlines=[DashboardNumber(key=key, label=label, value=len(general.deadlines[key])) for key, label in _DEADLINES],
        focus=_focus(numbers),
        generated_at=datetime.now(UTC),
    )


def _proposal_row(proposal: Proposal) -> DashboardRow:
    _key, location, status = current_location(
        {
            "tipo_processo": proposal.process_type or "PRINCIPAL",
            "status_geral": proposal.current_status,  # o mesmo status que conta no painel
            "status_producao": proposal.production_status,
            "status_galvanizacao": proposal.galvanization_status,
            "status_expedicao": proposal.shipping_status,
        }
    )
    return DashboardRow(
        proposal_id=proposal.id,
        proposal_number=proposal.proposal_number,
        customer_name=proposal.customer_name,
        project_name=proposal.project_name,
        location=location,
        status_label=area_status_label(_key, status) if status else "-",
        date=proposal.deadline_date,
    )


async def _queue_rows(session: AsyncSession, key: str) -> list[DashboardRow]:
    _total, entries = await _queue(session, key, LIMITE_RELATORIO)
    deadlines = dict((await session.execute(select(Proposal.id, Proposal.deadline_date).where(Proposal.id.in_([entry[0] for entry in entries])))).all())
    return [
        DashboardRow(proposal_id=pid, proposal_number=number, customer_name=customer, project_name=project, location=location, status_label=status, date=deadlines.get(pid))
        for pid, number, customer, project, location, status in entries
    ]


async def _fiscal_rows(session: AsyncSession) -> list[DashboardRow]:
    records = [record for indicator in ("falta_emitir", "nf_parcial") for record in await proposals.fiscal_indicator_records(session, indicator)]
    return [
        DashboardRow(
            proposal_id=r.proposal_id, proposal_number=r.proposal_number, customer_name=r.customer_name, project_name=r.project_name,
            location="Fiscal", status_label=fiscal_status_label(r.status_fiscal), date=r.entry_date,
        )
        for r in records
    ]


def _invalid_key() -> ApiError:
    return ApiError(error_codes.VALIDATION_ERROR, "Numero do painel desconhecido.", status_code=422)


async def dashboard_rows(session: AsyncSession, user: User, source: str, key: str) -> list[DashboardRow]:
    area = key if (source == "area" and key in _VIEW) or (source == "metric" and key in ("producao", "galvanizacao", "expedicao")) else None
    if area:
        if not can_view(user, _VIEW[area]):
            raise PermissionDeniedError()
        rows = await (_fiscal_rows(session) if area == "fiscal" else _queue_rows(session, area))
    else:
        general = await _general(session)
        groups = {"metric": general.metrics, "deadline": general.deadlines, "status": general.by_status}.get(source)
        if groups is None or (key not in groups and not (source == "status" and key and key in STATUS_LABELS)):
            raise _invalid_key()
        rows = [_proposal_row(proposal) for proposal in groups.get(key, [])]
    return sorted(rows, key=lambda row: (row.customer_name, row.proposal_number))

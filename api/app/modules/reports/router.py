from __future__ import annotations

import asyncio
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from api.app.core import error_codes
from api.app.core.exceptions import ApiError
from api.app.database.session import get_db_session
from api.app.modules.auth.dependencies import require_all_permissions, require_permission
from api.app.modules.auth.models import User
from api.app.modules.auth.permissions import EXPEDITION_VIEW, FISCAL_VIEW, GALVANIZATION_VIEW, PRODUCTION_VIEW, PROPOSALS_VIEW, REPORTS_EXPORT
from api.app.modules.reports.dashboard import dashboard, dashboard_rows
from api.app.modules.reports.executive import executive_dashboard
from api.app.modules.reports.export import attachment_response, csv_bytes, pdf_bytes, report_csv_response
from api.app.modules.reports.fiscal import fiscal_report
from api.app.modules.reports.operational import AREAS, operational_report
from api.app.modules.reports.schemas import EXPORT_MEDIA_TYPES, DashboardResponse, DashboardRow, ExecutiveResponse, ExportFormat, ReportResponse
from api.app.modules.reports.selection import SELECTION_COLUMNS, selection_rows


router = APIRouter(prefix="/reports", tags=["reports"])

_AREA_VIEW = {
    "general": PROPOSALS_VIEW,
    "partials": PROPOSALS_VIEW,
    "warehouse": PROPOSALS_VIEW,
    "production": PRODUCTION_VIEW,
    "shipping": EXPEDITION_VIEW,
    "galvanization": GALVANIZATION_VIEW,
}
_MAX_IDS = 500
_MAX_ID = 2**63 - 1


def _parse_ids(raw: str) -> list[int]:
    parts = raw.split(",")
    if len(parts) <= _MAX_IDS and all(part.isascii() and part.isdigit() and 0 < int(part) <= _MAX_ID for part in parts):
        return [int(part) for part in parts]
    raise ApiError(error_codes.VALIDATION_ERROR, f"Informe de 1 a {_MAX_IDS} ids inteiros positivos separados por virgula.", status_code=422)


def _register_selection_export(area: str, view_permission: str) -> None:
    async def export_selection(
        ids: str = Query(..., max_length=_MAX_IDS * 20),
        file_format: ExportFormat = Query("csv", alias="format"),
        session: AsyncSession = Depends(get_db_session),
        _actor: User = Depends(require_all_permissions(REPORTS_EXPORT, view_permission)),
    ):
        rows = await selection_rows(session, area, _parse_ids(ids))
        build = (csv_bytes, SELECTION_COLUMNS, rows) if file_format == "csv" else (pdf_bytes, "Processos selecionados", SELECTION_COLUMNS, rows)
        data = await asyncio.to_thread(*build)
        return attachment_response(data, f"processos_selecionados.{file_format}", EXPORT_MEDIA_TYPES[file_format])

    router.add_api_route(f"/export/{area}", export_selection, methods=["GET"], name=f"export_selection_{area}")


for _area, _view in _AREA_VIEW.items():
    _register_selection_export(_area, _view)


_OPERATIONAL_VIEW = {
    "production": PRODUCTION_VIEW,
    "galvanization": GALVANIZATION_VIEW,
    "expedition": EXPEDITION_VIEW,
    "warehouse": PROPOSALS_VIEW,
    "remanagements": EXPEDITION_VIEW,
}


def _operational_filters(
    proposta: str = Query("", max_length=180),
    cliente: str = Query("", max_length=180),
    obra_site: str = Query("", max_length=180),
    lote: str = Query("", max_length=180),
    status: str = Query("", max_length=180),
) -> dict[str, str]:
    return {"proposta": proposta, "cliente": cliente, "obra_site": obra_site, "lote": lote, "status": status}


def _remanagement_filters(filtros: dict = Depends(_operational_filters), proposal_id: int | None = Query(None, gt=0, le=_MAX_ID)) -> dict:
    return {**filtros, "proposal_id": proposal_id}


def _register_operational(area: str, view_permission: str) -> None:
    filters = _remanagement_filters if area == "remanagements" else _operational_filters

    async def report(
        filtros: dict = Depends(filters),
        session: AsyncSession = Depends(get_db_session),
        _actor: User = Depends(require_permission(view_permission)),
    ):
        return await operational_report(session, area, filtros)

    async def export_report(
        filtros: dict = Depends(filters),
        file_format: Literal["csv"] = Query("csv", alias="format"),
        session: AsyncSession = Depends(get_db_session),
        _actor: User = Depends(require_all_permissions(REPORTS_EXPORT, view_permission)),
    ):
        return await report_csv_response(await operational_report(session, area, filtros), f"relatorio_operacional_{AREAS[area][-1]}.csv")

    router.add_api_route(f"/operational/{area}", report, methods=["GET"], response_model=ReportResponse, name=f"operational_{area}")
    router.add_api_route(f"/operational/{area}/export", export_report, methods=["GET"], name=f"export_operational_{area}")


for _area, _view in _OPERATIONAL_VIEW.items():
    _register_operational(_area, _view)


def _fiscal_filters(
    customer: str = Query("", max_length=180),
    project: str = Query("", max_length=180),
    status: str = Query("", max_length=60),
    date_from: date | None = Query(None),
    date_to: date | None = Query(None),
    alert: Literal["", "critica", "7"] = Query(""),
) -> dict:
    return {"customer": customer, "project": project, "status": status, "date_from": date_from, "date_to": date_to, "alert": alert}


@router.get("/fiscal/{report_type}", response_model=ReportResponse)
async def get_fiscal_report(
    report_type: str,
    filtros: dict = Depends(_fiscal_filters),
    session: AsyncSession = Depends(get_db_session),
    _actor: User = Depends(require_permission(FISCAL_VIEW)),
):
    return await fiscal_report(session, report_type, filtros)


@router.get("/fiscal/{report_type}/export")
async def export_fiscal_report(
    report_type: str,
    filtros: dict = Depends(_fiscal_filters),
    file_format: Literal["csv"] = Query("csv", alias="format"),
    session: AsyncSession = Depends(get_db_session),
    _actor: User = Depends(require_all_permissions(REPORTS_EXPORT, FISCAL_VIEW)),
):
    return await report_csv_response(await fiscal_report(session, report_type, filtros), "relatorio_fiscal.csv")


@router.get("/dashboard", response_model=DashboardResponse)
async def get_dashboard(session: AsyncSession = Depends(get_db_session), actor: User = Depends(require_permission(PROPOSALS_VIEW))):
    return await dashboard(session, actor)


@router.get("/dashboard/rows", response_model=list[DashboardRow])
async def get_dashboard_rows(
    source: str = Query(..., max_length=20),
    key: str = Query(..., max_length=60),
    session: AsyncSession = Depends(get_db_session),
    actor: User = Depends(require_permission(PROPOSALS_VIEW)),
):
    return await dashboard_rows(session, actor, source, key)


@router.get("/executive", response_model=ExecutiveResponse)
async def get_executive_dashboard(
    proposta: str = Query("", max_length=180),
    cliente: str = Query("", max_length=180),
    obra_site: str = Query("", max_length=180),
    lote: str = Query("", max_length=180),
    area: str = Query("", max_length=180),
    status: str = Query("", max_length=180),
    session: AsyncSession = Depends(get_db_session),
    actor: User = Depends(require_permission(PROPOSALS_VIEW)),
):
    filtros = {"proposta": proposta, "cliente": cliente, "obra_site": obra_site, "lote": lote, "area": area, "status": status}
    return await executive_dashboard(session, actor, filtros)

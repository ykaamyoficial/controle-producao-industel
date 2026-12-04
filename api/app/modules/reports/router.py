from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from api.app.core import error_codes
from api.app.core.exceptions import ApiError
from api.app.database.session import get_db_session
from api.app.modules.auth.dependencies import require_all_permissions
from api.app.modules.auth.models import User
from api.app.modules.auth.permissions import EXPEDITION_VIEW, GALVANIZATION_VIEW, PRODUCTION_VIEW, PROPOSALS_VIEW, REPORTS_EXPORT
from api.app.modules.reports.export import attachment_response, csv_bytes, pdf_bytes
from api.app.modules.reports.schemas import EXPORT_MEDIA_TYPES, ExportFormat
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
        data = csv_bytes(SELECTION_COLUMNS, rows) if file_format == "csv" else pdf_bytes("Processos selecionados", SELECTION_COLUMNS, rows)
        return attachment_response(data, f"processos_selecionados.{file_format}", EXPORT_MEDIA_TYPES[file_format])

    router.add_api_route(f"/export/{area}", export_selection, methods=["GET"], name=f"export_selection_{area}")


for _area, _view in _AREA_VIEW.items():
    _register_selection_export(_area, _view)

"""Planilha e relatorios da Logistica gerados no servidor (colunas e desenho do desktop)."""

from __future__ import annotations

import asyncio
import io
from collections.abc import Sequence
from datetime import date

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from sqlalchemy.ext.asyncio import AsyncSession

from api.app.modules.logistics import schemas, service

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PAGE_SIZE = 500

STAGE_LABELS = {"reservada": "Data reservada", "docs": "Documentação enviada", "aprovada": "Aprovada para entrega", "entregue": "Entregue"}

# (cabecalho, campo de LogOut, largura)
COLUMNS = (
    ("LOG", "code", 14),
    ("Estado", "state", 12),
    ("Data pedida", "requested_date", 14),
    ("Data reservada", "reserved_date", 15),
    ("Carregamento", "loading_date", 14),
    ("Entrega no CD", "delivery_date", 15),
    ("Etapa", "display_stage", 24),
    ("Dias na etapa", "days_in_stage", 14),
    ("Propostas", "proposal_count", 11),
    ("Carga", "load_code", 12),
    ("Entregue em", "delivered_on", 14),
)


def _xlsx_bytes(logs: Sequence[schemas.LogOut]) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "LOGs"
    for column, (title, _field, width) in enumerate(COLUMNS, start=1):
        sheet.cell(row=1, column=column, value=title).font = Font(bold=True)
        sheet.column_dimensions[get_column_letter(column)].width = width
    for row, log in enumerate(logs, start=2):
        for column, (_title, field, _width) in enumerate(COLUMNS, start=1):
            value = getattr(log, field)
            if field == "display_stage":
                value = STAGE_LABELS.get(value, value)
            cell = sheet.cell(row=row, column=column, value=value)
            if isinstance(value, str):
                # openpyxl trata "=..." como formula; "s" grava como texto, sem injecao.
                cell.data_type = "s"
            elif isinstance(value, date):
                cell.number_format = "DD/MM/YYYY"
    sheet.auto_filter.ref = f"A1:{get_column_letter(len(COLUMNS))}{len(logs) + 1}"
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


async def build_logs_xlsx(
    session: AsyncSession, *, stage: str | None, search: str | None, in_load: bool | None, state: str | None
) -> bytes:
    logs: list[schemas.LogOut] = []
    while True:
        page = await service.list_logs(
            session, stage=stage, search=search, in_load=in_load, state=state, limit=PAGE_SIZE, offset=len(logs)
        )
        logs.extend(page.items)
        if not page.items or len(logs) >= page.total:
            break
    return await asyncio.to_thread(_xlsx_bytes, logs)

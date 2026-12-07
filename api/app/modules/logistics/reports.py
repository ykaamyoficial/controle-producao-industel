"""Planilha e relatorios da Logistica gerados no servidor (colunas e desenho do desktop)."""

from __future__ import annotations

import asyncio
import html
import io
import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import fitz
from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.app.core import error_codes
from api.app.core.exceptions import ApiError
from api.app.modules.logistics import calendar_rules, schemas, service
from api.app.modules.proposals.models import ProposalItem
from api.app.modules.reports.export import pdf_cell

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


# --- relatorio PDF do LOG e da carga -----------------------------------------------------------

# (peso conhecido ou None se nenhum item tem peso, itens sem peso)
Weights = Mapping[int, tuple[Decimal | None, int]]

PDF_MEDIA_TYPE = "application/pdf"
_ASSETS = Path(__file__).with_name("assets")
# separa os blocos que nao podem ser partidos entre paginas; texto do banco e escapado e nao o forma.
_UNIT = "<!--u-->"
_CSS = "body{font-family:sans-serif;margin:0;padding:0} p{text-align:center;font-weight:bold;margin:0;padding:5px 0} .nota{font-weight:normal;font-size:10pt;color:#666}"
_FOOTER_HEIGHT = 20.0


async def proposal_weights(session: AsyncSession, proposal_ids: list[int]) -> dict[int, tuple[Decimal | None, int]]:
    totals: dict[int, tuple[Decimal | None, int]] = {pid: (None, 0) for pid in proposal_ids}
    if not totals:
        return totals
    rows = await session.execute(
        select(ProposalItem.proposal_id, ProposalItem.quantity, ProposalItem.unit_weight)
        .where(ProposalItem.proposal_id.in_(totals), ProposalItem.active.is_(True))
    )
    for proposal_id, quantity, unit_weight in rows:
        total, missing = totals[proposal_id]
        if unit_weight is not None and unit_weight > 0 and quantity > 0:
            totals[proposal_id] = ((total or Decimal(0)) + unit_weight * quantity, missing)
        else:
            totals[proposal_id] = (total, missing + 1)
    return totals


async def weight_rows(session: AsyncSession, items: Iterable[schemas.LogItemOut]) -> list[schemas.ReportWeightOut]:
    """Uma linha por proposta, mesmo que ela apareca em mais de um LOG."""
    unique = {item.proposal_id: item for item in items}
    weights = await proposal_weights(session, list(unique))
    return [
        schemas.ReportWeightOut(
            proposal_id=pid, proposal_number=item.proposal_number, customer_name=item.customer_name,
            total_kg=weights[pid][0], missing_items=weights[pid][1],
        )
        for pid, item in unique.items()
    ]


def _esc(value: object) -> str:
    return "—" if value in (None, "") else html.escape(pdf_cell(value))


def _short(day: date | None) -> str:
    return f"{day:%d/%m}" if day else "—"


def _kg(value: Decimal | None) -> str:
    if value is None:
        return "—"
    return f"{int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP)):,}".replace(",", ".") + " Kg"


def _big(text: str, size: int = 14, highlight: bool = False) -> str:
    if highlight:
        text = f"<span style='background-color:#ffff00'>{text}</span>"
    return f"<p style='font-size:{size}pt'>{text}</p>"


def _note(text: str) -> str:
    return f"<p class='nota'>{text}</p>"


def _summarize(items: Sequence, weights: Weights) -> tuple[Decimal | None, int, int]:
    """(peso conhecido, propostas incompletas, propostas) contando cada proposta uma vez."""
    found = [weights.get(pid, (None, 0)) for pid in dict.fromkeys(item.proposal_id for item in items)]
    known = [total for total, _missing in found if total is not None]
    incomplete = sum(1 for total, missing in found if total is None or missing)
    return (sum(known) if known else None), incomplete, len(found)


def _total(label: str, items: Sequence, weights: Weights) -> str:
    total, incomplete, count = _summarize(items, weights)
    text = _big(f"{label}: {_kg(total)}", 18)
    if incomplete:
        text += _note(f"{incomplete} de {count} propostas com peso ausente ou incompleto.")
    return text


def _top(label: str, items: Sequence, weights: Weights) -> str:
    return f"<p><img src='logo.png' width='130'></p>{_big(f'{label}: {_kg(_summarize(items, weights)[0])}', 20)}"


def _log_units(log, weights: Weights, total_label: str) -> list[str]:
    """Titulo, datas e primeira proposta ficam no mesmo bloco: o titulo nunca sobra no fim da pagina."""
    lines, partial = [], False
    for item in log.items:
        total, missing = weights.get(item.proposal_id, (None, 0))
        mark = " *" if total is not None and missing else ""
        partial = partial or bool(mark)
        lines.append(_big(f"{_esc(item.proposal_number)} – {_esc(item.pd_code)} – {_kg(total)}{mark}"))
    lines = lines or [_big("Nenhuma proposta neste LOG")]
    dates = f"CARREGA {_short(log.loading_date)} ENTREGA {_short(log.delivered_on or log.delivery_date)}"
    notes = _note("* peso parcial: há itens sem peso informado nesta proposta.") if partial else ""
    return [_big(_esc(log.code), 18) + _big(dates, 14, True) + lines[0], *lines[1:], notes + _total(total_label, log.items, weights)]


def log_report_html(log, weights: Weights) -> str:
    return _UNIT.join([_top("PESO TOTAL", log.items, weights), *_log_units(log, weights, "PESO TOTAL")])


def load_report_html(load, weights: Weights) -> str:
    items = [item for log in load.logs for item in log.items]
    units = [unit for log in load.logs for unit in _log_units(log, weights, "PESO DO LOG")]
    title = _big(f"CARGA {_esc(load.code)}", 18) + _big(f"SAÍDA {_short(load.departed_on or load.departure_date)}", 14, True)
    units = [title + units[0], *units[1:]] if units else [title]
    return _UNIT.join([_top("PESO TOTAL DA CARGA", items, weights), *units, _total("PESO TOTAL DA CARGA", items, weights)])


def report_filename(kind: str, code: str) -> str:
    return f"{kind} " + re.sub(r'[\\/:*?"<>|]', "_", code) + ".pdf"


def render_pdf(html: str, issued_by: str, issued_at: datetime) -> bytes:
    """A4 com margem de 15 mm; cada bloco vai inteiro para a pagina seguinte quando nao cabe no resto."""
    page = fitz.paper_rect("a4")
    margin = 15 * 72 / 25.4
    body = page + (margin, margin, -margin, -margin - _FOOTER_HEIGHT)
    archive = fitz.Archive(str(_ASSETS))
    units = html.split(_UNIT)
    buffer = io.BytesIO()
    writer = fitz.DocumentWriter(buffer)
    device, top, pages = writer.begin_page(page), body.y0, 1
    for unit in units:
        # sem altura util o MuPDF recebe um retangulo invertido e desenha o texto fora da pagina.
        if top > body.y1 - 12:
            writer.end_page()
            device, top, pages = writer.begin_page(page), body.y0, pages + 1
        while True:
            story = fitz.Story(unit, user_css=_CSS, archive=archive)
            more, filled = story.place(fitz.Rect(body.x0, top, body.x1, body.y1))
            # bloco maior que a pagina inteira e dividido; o resto dele segue no mesmo Story.
            if not more or top == body.y0:
                story.draw(device)
                top = filled[3]
                while more:
                    writer.end_page()
                    pages += 1
                    # mesmo teto de reports/export: sem ele um conteudo que nao cabe repetiria para sempre.
                    if pages > 2 * len(units) + 2:
                        raise ApiError(error_codes.VALIDATION_ERROR, "Ha um texto grande demais para o PDF.", status_code=422)
                    device = writer.begin_page(page)
                    more, filled = story.place(body)
                    story.draw(device)
                    top = filled[3]
                break
            writer.end_page()
            device, top, pages = writer.begin_page(page), body.y0, pages + 1
    writer.end_page()
    writer.close()
    return _with_footer(buffer.getvalue(), issued_by, issued_at, body)


def _with_footer(data: bytes, issued_by: str, issued_at: datetime, body: fitz.Rect) -> bytes:
    issued = f"Emitido por {issued_by or '-'} em {issued_at.astimezone(calendar_rules.LOCAL_TZ):%d/%m/%Y %H:%M}"
    with fitz.open(stream=data, filetype="pdf") as document:
        for number, page in enumerate(document, start=1):
            count = f"página {number} de {document.page_count}"
            baseline = body.y1 + _FOOTER_HEIGHT - 4
            page.insert_text((body.x0, baseline), issued, fontsize=8, color=(0.4, 0.4, 0.4))
            page.insert_text((body.x1 - fitz.get_text_length(count, fontsize=8), baseline), count, fontsize=8, color=(0.4, 0.4, 0.4))
        return document.tobytes(garbage=3, deflate=True)

"""Arquivos de relatorio: CSV que o Excel abre sem rodar formula e PDF em A4 paisagem."""

from __future__ import annotations

import asyncio
import csv
import html
import io
import re
from collections.abc import Iterable, Mapping, Sequence

import fitz
from fastapi import Response

from api.app.core import error_codes
from api.app.core.exceptions import ApiError
from api.app.modules.reports.schemas import EXPORT_MEDIA_TYPES, ReportResponse


_FORMULA_PREFIXES = ("=", "+", "@", "\t", "\r")
_NEGATIVE_NUMBER = re.compile(r"-\d+([.,]\d+)?")


def _text(value: object) -> str:
    return "" if value is None else str(value)


def _csv_cell(value: object) -> str:
    text = _text(value)
    if text.startswith(_FORMULA_PREFIXES) or (text.startswith("-") and not _NEGATIVE_NUMBER.fullmatch(text)):
        return f"'{text}"
    return text


def csv_bytes(columns: Sequence[tuple[str, str]], rows: Iterable[Mapping[str, object]]) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";")
    writer.writerow([label for _key, label in columns])
    writer.writerows([_csv_cell(row.get(key)) for key, _label in columns] for row in rows)
    return buffer.getvalue().encode("utf-8-sig")


_CSS = "body{font-family:sans-serif;font-size:8px} h2{font-size:13px} th,td{border:1px solid #888;padding:2px;text-align:left}"


# celula maior que isto pode deixar a linha mais alta que a pagina.
_PDF_CELL_LIMIT = 500


def _pdf_cell(value: object) -> str:
    text = _text(value)
    return text if len(text) <= _PDF_CELL_LIMIT else text[: _PDF_CELL_LIMIT - 3] + "..."


def pdf_bytes(title: str, columns: Sequence[tuple[str, str]], rows: Iterable[Mapping[str, object]]) -> bytes:
    def line(tag: str, values: Iterable[object]) -> str:
        return "<tr>" + "".join(f"<{tag}>{html.escape(_pdf_cell(value))}</{tag}>" for value in values) + "</tr>"

    rows = list(rows)

    table = line("th", (label for _key, label in columns))
    table += "".join(line("td", (row.get(key) for key, _label in columns)) for row in rows)
    story = fitz.Story(f"<h2>{html.escape(title)}</h2><table>{table}</table>", user_css=_CSS)
    page = fitz.paper_rect("a4-l")
    buffer = io.BytesIO()
    writer = fitz.DocumentWriter(buffer)
    more = True
    pages = 0
    while more:
        # cada pagina antes da ultima leva ao menos uma linha; passar disto e linha que nao cabe, e o Story repetiria para sempre.
        pages += 1
        if pages > len(rows) + 1:
            raise ApiError(error_codes.VALIDATION_ERROR, "Ha uma linha grande demais para o PDF. Exporte em CSV.", status_code=422)
        device = writer.begin_page(page)
        more, _filled = story.place(page + (28, 28, -28, -28))
        story.draw(device)
        writer.end_page()
    writer.close()
    return buffer.getvalue()


async def report_csv_response(report: ReportResponse, filename: str) -> Response:
    """CSV de um relatorio, gerado fora do loop de eventos; o aviso de corte vai tambem no arquivo."""
    columns = [(column.key, column.label) for column in report.columns]
    rows = report.rows + ([{columns[0][0]: report.warnings[-1]}] if report.truncated else [])
    return attachment_response(await asyncio.to_thread(csv_bytes, columns, rows), filename, EXPORT_MEDIA_TYPES["csv"])


def attachment_response(data: bytes, filename: str, media_type: str) -> Response:
    return Response(content=data, media_type=media_type, headers={"Content-Disposition": f'attachment; filename="{filename}"'})

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel


ExportFormat = Literal["csv", "pdf"]
EXPORT_MEDIA_TYPES: dict[str, str] = {"csv": "text/csv; charset=utf-8", "pdf": "application/pdf"}


class ReportColumn(BaseModel):
    key: str
    label: str


class ReportCard(BaseModel):
    key: str
    title: str
    value: str
    unit: str = ""
    row_indexes: list[int]


class ReportResponse(BaseModel):
    area: str
    title: str
    columns: list[ReportColumn]
    cards: list[ReportCard]
    rows: list[dict[str, str | int | None]]
    warnings: list[str]
    total: int
    truncated: bool
    generated_at: datetime

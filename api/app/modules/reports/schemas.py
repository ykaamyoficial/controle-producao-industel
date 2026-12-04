from __future__ import annotations

from datetime import date, datetime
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


class DashboardNumber(BaseModel):
    key: str
    label: str
    value: int | None  # None = sem permissao


class DashboardResponse(BaseModel):
    metrics: list[DashboardNumber]
    areas: list[DashboardNumber]
    statuses: list[DashboardNumber]
    deadlines: list[DashboardNumber]
    focus: str
    generated_at: datetime


class DashboardRow(BaseModel):
    proposal_id: int
    proposal_number: str
    customer_name: str
    project_name: str | None
    location: str
    status_label: str
    date: date | None

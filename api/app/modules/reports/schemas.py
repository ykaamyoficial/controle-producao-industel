from __future__ import annotations

from typing import Literal


ExportFormat = Literal["csv", "pdf"]
EXPORT_MEDIA_TYPES: dict[str, str] = {"csv": "text/csv; charset=utf-8", "pdf": "application/pdf"}

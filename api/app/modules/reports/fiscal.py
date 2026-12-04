"""Relatorios fiscais no servidor: tipos e colunas do desktop (app/models/fiscal_report_table_model.py)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from api.app.core import error_codes
from api.app.core.exceptions import ApiError
from api.app.modules.proposals import service as proposals
from api.app.modules.reports.labels import fiscal_status_label
from api.app.modules.reports.operational import build_report, date_br, datetime_br, number_text
from api.app.modules.reports.schemas import ReportCard, ReportResponse
from api.app.modules.reports.selection import LIMITE_RELATORIO


_BASE = (("proposta", "Proposta"), ("cliente", "Cliente"), ("obra_site", "Obra/Site"), ("status_fiscal", "Status fiscal"), ("data_entrada_fiscal", "Entrada fiscal"))
_RECORDS = (*_BASE, ("data_ultima_emissao", "Ultima emissao"), ("quantidade_itens", "Itens"), ("itens_pendentes", "Pendentes"), ("peso_pendente", "Peso pendente"), ("alerta", "Alerta"))
_ITEMS = (
    *_BASE, ("numero_item", "Item"), ("codigo_produto", "Codigo"), ("descricao", "Descricao"), ("quantidade_total", "Qtd. total"),
    ("quantidade_faturada", "Qtd. faturada"), ("quantidade_pendente", "Qtd. pendente"), ("peso_total", "Peso total"), ("peso_faturado", "Peso faturado"),
    ("peso_pendente", "Peso pendente"), ("status_item_fiscal", "Status item"),
)
_EMISSIONS = (
    *_BASE, ("data_emissao", "Data emissao"), ("numero_controle", "NF/Controle"), ("tipo_emissao", "Tipo"), ("usuario", "Usuario"),
    ("observacao", "Observacao"), ("quantidade_itens", "Itens"), ("quantidade_emitida", "Qtd. emitida"), ("peso_emitido", "Peso emitido"),
)
_TOTALS = (
    ("propostas", "Propostas"), ("falta_emitir", "Falta emitir"), ("nf_parcial", "NF parcial"), ("nf_emitida", "NF emitida"),
    ("peso_total", "Peso total"), ("peso_faturado", "Peso faturado"), ("peso_pendente", "Peso pendente"),
)

# tipo -> (titulo, colunas, status fixo do tipo)
REPORT_TYPES: dict[str, tuple[str, tuple[tuple[str, str], ...], str | None]] = {
    "PENDENTES": ("Propostas com NF pendente", _RECORDS, "FALTA_EMITIR_NOTA_FISCAL"),
    "PARCIAIS": ("Propostas com NF parcial", _RECORDS, "NOTA_FISCAL_PARCIAL"),
    "EMITIDAS": ("Propostas com NF emitida", _RECORDS, "NOTA_FISCAL_EMITIDA"),
    "CRITICAS": ("Pendência fiscal crítica", _RECORDS, None),
    "ENTREGUES_SEM_NF": ("Propostas entregues sem NF", _RECORDS, None),
    "ITENS_PENDENTES": ("Itens pendentes de faturamento", _ITEMS, None),
    "EMISSOES": ("Histórico de emissões fiscais", _EMISSIONS, None),
    "POR_CLIENTE": ("Fiscal por cliente", (("cliente", "Cliente"), *_TOTALS), None),
    "POR_PERIODO": ("Fiscal por periodo", (("periodo", "Periodo"), *_TOTALS), None),
    "MAIS_7_DIAS": ("Propostas há mais de 7 dias sem emissão", _RECORDS, None),
}


def _weight(value: Decimal | None) -> str:
    """`format_weight` do desktop: ate duas casas, sem zeros sobrando."""
    number = float(value or 0)
    text = str(int(number)) if number.is_integer() else f"{number:.2f}".rstrip("0").rstrip(".")
    return f"{text} kg"


def _alerts(record) -> str:
    """Titulos de app/ui/fiscal_page.py::_alerts."""
    titles = []
    if record.critical_pending:
        titles += ["Pendência Fiscal Crítica", "Entregue sem NF"]
    if record.older_than_7_days:
        titles.append("Mais de 7 dias sem emissão")
    if record.status_fiscal == "NOTA_FISCAL_PARCIAL":
        titles.append("Nota Fiscal Parcial")
    return " | ".join(titles) or "Sem alerta"


def _base_row(record) -> dict:
    return {
        "proposta": record.proposal_number,
        "cliente": record.customer_name,
        "obra_site": record.project_name or "",
        "status_fiscal": fiscal_status_label(record.status_fiscal),
        "data_entrada_fiscal": date_br(record.entry_date),
        "proposal_id": record.proposal_id,
        "fiscal_record_id": record.id,
    }


def _record_rows(records) -> tuple[list[dict], list[Decimal]]:
    rows = [
        {
            **_base_row(r),
            "data_ultima_emissao": datetime_br(r.last_emission_at),
            "quantidade_itens": r.item_count,
            "itens_pendentes": r.pending_items,
            "peso_pendente": _weight(r.pending_weight),
            "alerta": _alerts(r),
        }
        for r in records
    ]
    return rows, [r.pending_weight for r in records]


def _item_rows(details) -> tuple[list[dict], list[Decimal]]:
    pairs = [(record, item) for record in details for item in record.items if item.status != "FATURADO"]
    rows = [
        {
            **_base_row(record),
            "numero_item": item.item_number,
            "codigo_produto": item.product_code or "",
            "descricao": item.description or "",
            "quantidade_total": number_text(item.total_quantity),
            "quantidade_faturada": number_text(item.billed_quantity),
            "quantidade_pendente": number_text(item.pending_quantity),
            "peso_total": _weight(item.total_weight),
            "peso_faturado": _weight(item.billed_weight),
            "peso_pendente": _weight(item.pending_weight),
            "status_item_fiscal": fiscal_status_label(item.status),
        }
        for record, item in pairs
    ]
    return rows, [item.pending_weight or Decimal("0") for _record, item in pairs]


def _emission_rows(details) -> tuple[list[dict], list[Decimal]]:
    rows = [
        {
            **_base_row(record),
            "data_emissao": datetime_br(invoice.issued_at),
            "numero_controle": invoice.invoice_number,
            "tipo_emissao": invoice.emission_type,
            "usuario": invoice.source or "",
            "observacao": invoice.observation or "",
            "quantidade_itens": invoice.item_count,
            "quantidade_emitida": number_text(invoice.quantity),
            "peso_emitido": _weight(invoice.weight),
        }
        for record in details
        for invoice in record.invoices
    ]
    return rows, []


def _grouped_rows(records, column: str, key, label) -> tuple[list[dict], list[Decimal]]:
    groups: dict = {}
    for record in records:
        groups.setdefault(key(record), []).append(record)
    rows = []
    for group_key in sorted(groups):
        members = groups[group_key]
        statuses = [r.status_fiscal for r in members]
        rows.append(
            {
                column: label(group_key),
                "propostas": len(members),
                "falta_emitir": statuses.count("FALTA_EMITIR_NOTA_FISCAL"),
                "nf_parcial": statuses.count("NOTA_FISCAL_PARCIAL"),
                "nf_emitida": statuses.count("NOTA_FISCAL_EMITIDA"),
                **{field: _weight(sum((getattr(r, source) for r in members), Decimal("0"))) for field, source in (("peso_total", "total_weight"), ("peso_faturado", "billed_weight"), ("peso_pendente", "pending_weight"))},
            }
        )
    return rows, [r.pending_weight for r in records]


async def fiscal_report(session: AsyncSession, report_type: str, filtros: Mapping) -> ReportResponse:
    if report_type not in REPORT_TYPES:
        raise ApiError(error_codes.NOT_FOUND, "Relatorio fiscal inexistente.", status_code=404)
    title, columns, fixed_status = REPORT_TYPES[report_type]
    page = await proposals.list_fiscal_records(
        session,
        search=None,
        status=fixed_status or filtros.get("status") or None,
        situation=None,
        critical=report_type in ("CRITICAS", "ENTREGUES_SEM_NF") or filtros.get("alert") == "critica",
        older_than_7_days=report_type == "MAIS_7_DIAS" or filtros.get("alert") == "7",
        customer=filtros.get("customer") or None,
        project=filtros.get("project") or None,
        date_from=filtros.get("date_from"),
        date_to=filtros.get("date_to"),
        limit=LIMITE_RELATORIO,
        offset=0,
    )
    records = page.items
    if report_type in ("ITENS_PENDENTES", "EMISSOES"):
        # todos os registros de uma vez; sem uma consulta por proposta.
        loaded = {r.id: r for r in await proposals._load_fiscal_records(session, record_ids=[r.id for r in records])}
        details = [proposals._fiscal_record_detail(loaded[r.id]) for r in records]
        rows, pending = (_item_rows if report_type == "ITENS_PENDENTES" else _emission_rows)(details)
    elif report_type == "POR_CLIENTE":
        rows, pending = _grouped_rows(records, "cliente", lambda r: r.customer_name, lambda name: name)
    elif report_type == "POR_PERIODO":
        rows, pending = _grouped_rows(records, "periodo", lambda r: (r.entry_date.year, r.entry_date.month), lambda k: f"{k[1]:02d}/{k[0]}")
    else:
        rows, pending = _record_rows(records)
    indicators = await proposals.fiscal_indicators(session)

    def cards(kept: Sequence[dict]) -> list[ReportCard]:
        values = [
            ("nf_pendente", "NF pendente", str(indicators.falta_emitir), ""),
            ("nf_parcial", "NF parcial", str(indicators.nf_parcial), ""),
            ("nf_emitida", "NF emitida", str(indicators.nf_emitida), ""),
            ("critica", "Pendencia critica", str(indicators.pendencia_critica), ""),
            ("mais_7_dias", "+7 dias sem emissão", str(indicators.mais_7_dias_sem_emissao), ""),
            ("peso_pendente", "Peso conhecido pendente", number_text(sum(pending, Decimal("0"))), "kg"),
        ]
        return [ReportCard(key=key, title=card, value=value, unit=unit, row_indexes=[]) for key, card, value, unit in values]

    return build_report("FISCAL", title, columns, rows, cards, [], page.total > LIMITE_RELATORIO)

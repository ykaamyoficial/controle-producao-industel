"""Relatorios operacionais: linhas, cartoes e filtros do desktop (app/services/api_reports.py), sem o corte de 200."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.app.modules.logistics.calendar_rules import LOCAL_TZ
from api.app.modules.proposals import service as proposals
from api.app.modules.proposals.models import GalvanizationLoad, GalvanizationLoadItem, Proposal, ProposalItem
from api.app.modules.proposals.number_lookup import number_search_matches
from api.app.modules.reports.labels import area_status_label, load_status_label, status_label
from api.app.modules.reports.schemas import ReportCard, ReportColumn, ReportResponse
from api.app.modules.reports.selection import LIMITE_RELATORIO


ACTIVE_PRODUCTION = {"NAO_INICIADO", "ITEM_PENDENTE_FABRICACAO", "INICIADO", "PARADO", "FINALIZADO_PARCIAL"}
ACTIVE_EXPEDITION = {"EM_SEPARACAO", "AGUARDANDO_SEPARACAO_PARCIAL", "SEPARACAO_INICIADA", "SEPARADO", "ENTREGUE_PARCIAL"}

# filtro -> chaves da linha; as chaves com "_" so servem para filtrar e cartoes e nao saem na resposta.
_TEXT_FILTERS = {
    "proposta": ("proposta", "proposta_origem", "proposta_destino"),
    "cliente": ("cliente", "cliente_origem", "cliente_destino"),
    "obra_site": ("obra_site", "_obra_origem", "_obra_destino"),
    "lote": ("lote", "_lote_origem", "_lote_destino"),
}


def text_matches(filter_key: str, needle: str, value: object) -> bool:
    """Trecho sem diferenciar maiusculas; proposta tambem casa pela chave canonica (CP5252 acha CP 05252)."""
    text = str(value or "")
    return needle.casefold() in text.casefold() or (filter_key == "proposta" and number_search_matches(needle, text))


def number_text(value: object) -> str:
    return "" if value is None else f"{Decimal(str(value)).quantize(Decimal('0.0001')).normalize():f}"


def date_br(value: date | None) -> str:
    return value.strftime("%d/%m/%Y") if value else ""


def datetime_br(value: datetime | None) -> str:
    if value is None:
        return ""
    aware = value if value.tzinfo else value.replace(tzinfo=UTC)
    return aware.astimezone(LOCAL_TZ).strftime("%d/%m/%Y %H:%M:%S")


def count_card(key: str, title: str, rows: Sequence[Mapping], match) -> ReportCard:
    indexes = [index for index, row in enumerate(rows) if match(row)]
    return ReportCard(key=key, title=title, value=str(len(indexes)), row_indexes=indexes)


def sum_card(key: str, title: str, rows: Sequence[Mapping], field: str, unit: str = "") -> ReportCard:
    values = [Decimal(str(row.get(field) or 0)) for row in rows]
    return ReportCard(key=key, title=title, value=number_text(sum(values, Decimal("0"))), unit=unit, row_indexes=[index for index, value in enumerate(values) if value > 0])


def _distinct_card(key: str, title: str, rows: Sequence[Mapping], field: str, match=lambda row: True) -> ReportCard:
    indexes = [index for index, row in enumerate(rows) if row.get(field) and match(row)]
    return ReportCard(key=key, title=title, value=str(len({rows[index][field] for index in indexes})), row_indexes=indexes)


def limit_warning() -> str:
    return f"Relatorio limitado a {LIMITE_RELATORIO} linhas. Use os filtros."


def build_report(area: str, title: str, columns: Sequence[tuple[str, str]], rows: list[dict], cards, warnings: Sequence[str], truncated: bool) -> ReportResponse:
    """`cards` recebe as linhas ja cortadas no teto, para os indices baterem com a resposta."""
    truncated = truncated or len(rows) > LIMITE_RELATORIO
    rows = rows[:LIMITE_RELATORIO]
    return ReportResponse(
        area=area,
        title=title,
        columns=[ReportColumn(key=key, label=label) for key, label in columns],
        cards=cards(rows),
        rows=[{key: value for key, value in row.items() if not key.startswith("_")} for row in rows],
        warnings=[*warnings, *([limit_warning()] if truncated else [])],
        total=len(rows),
        truncated=truncated,
        generated_at=datetime.now(UTC),
    )


async def _production_rows(session: AsyncSession, filtros) -> tuple[list[dict], bool]:
    result = await proposals.list_production_proposals(session, search=None, status=None, limit=LIMITE_RELATORIO, offset=0)
    rows = [
        {
            "proposta": item.proposal_number,
            "cliente": item.customer_name,
            "status_producao": area_status_label("PRODUCAO", item.production_status),
            "obra_site": item.project_name or "",
            "peso_produzido_atual": number_text(item.progress.produced_weight),
            "lote": item.lot or "",
            "total_itens": item.progress.total_items,
            "itens_produzidos": item.progress.produced_items,
            "peso_total_itens": number_text(item.progress.total_weight),
            "proposal_id": item.id,
            "_status": item.production_status or "",
        }
        for item in result.items
    ]
    return rows, result.total > LIMITE_RELATORIO


async def _expedition_rows(session: AsyncSession, filtros) -> tuple[list[dict], bool]:
    result = await proposals.list_expedition_proposals(session, search=None, limit=LIMITE_RELATORIO, offset=0)
    rows = [
        {
            "proposta": item.proposal_number,
            "cliente": item.customer_name,
            "status_expedicao": area_status_label("EXPEDICAO", item.shipping_status),
            "obra_site": item.project_name or "",
            # pendencia 5 do dono: "kg entregue" e a quantidade de unidades, como no desktop.
            "kg_entregue_atual": number_text(item.delivered_quantity),
            "lote": item.lot or "",
            "total_itens": item.item_count,
            "itens_entregues": number_text(item.delivered_quantity),
            "itens_pendentes": number_text(item.pending_quantity),
            "proposal_id": item.id,
            "_status": item.shipping_status or "",
            "_geral": item.general_status or "",
        }
        for item in result.items
    ]
    return rows, result.total > LIMITE_RELATORIO


async def _warehouse_rows(session: AsyncSession, filtros) -> tuple[list[dict], bool]:
    # consulta direta: a lista geral nao devolve o status do Almoxarifado.
    stmt = (
        select(Proposal.id, Proposal.proposal_number, Proposal.customer_name, Proposal.project_name, Proposal.lot, Proposal.warehouse_status)
        .where(Proposal.parent_proposal_id.is_(None), Proposal.active.is_(True), proposals._proposal_operational_clause(), Proposal.warehouse_status != "")
        .order_by(Proposal.updated_at.desc().nulls_last(), Proposal.id.desc())
        .limit(LIMITE_RELATORIO + 1)
    )
    found = (await session.execute(stmt)).all()
    rows = [
        {
            "proposta": row.proposal_number,
            "cliente": row.customer_name,
            "status_almoxarifado": area_status_label("ALMOXARIFADO", row.warehouse_status),
            "obra_site": row.project_name or "",
            "lote": row.lot or "",
            "necessita_almoxarifado": status_label("NAO" if row.warehouse_status == "SEM_PARAFUSOS" else "SIM"),
            "proposal_id": row.id,
            "_status": row.warehouse_status,
        }
        for row in found
    ]
    return rows, len(found) > LIMITE_RELATORIO


def _group_galvanization(found) -> list[dict]:
    """Uma linha por (carga, proposta), na ordem em que a consulta devolve os itens."""
    groups: dict[tuple[int, int], list] = {}
    for item in found:
        groups.setdefault((item.load_id, item.proposal_id), []).append(item)
    rows = []
    for (load_id, proposal_id), items in groups.items():
        head = items[0]
        totals = proposals.galvanization_proposal_totals(items)
        rows.append(
            {
                "proposta": head.proposal_number,
                "cliente": head.customer_name,
                "status_galvanizacao": area_status_label("GALVANIZACAO", totals["status"]),
                "carga_id": load_id,
                "status_carga": load_status_label(head.load_status),
                "obra_site": head.project_name or "",
                "peso_enviado": number_text(totals["sent_weight"]),
                "lote": head.lot or "",
                "data_envio_galv": datetime_br(head.sent_at),
                "data_prevista_retorno": date_br(head.expected_return_date),
                "data_retorno": datetime_br(head.returned_at),
                "peso_retornado": number_text(totals["returned_weight"]),
                "peso_pendente": number_text(totals["pending_weight"]),
                "proposal_id": proposal_id,
                "load_id": load_id,
                "_status": totals["status"],
                "_status_carga": head.load_status,
            }
        )
    return rows


async def _galvanization_rows(session: AsyncSession, filtros) -> tuple[list[dict], bool]:
    # duas consultas so de colunas, qualquer que seja o numero de cargas: carregar os objetos puxa o grafo inteiro.
    active = GalvanizationLoad.active.is_(True)
    newest = (GalvanizationLoad.created_at.desc(), GalvanizationLoad.id.desc())
    total = (await session.execute(select(func.count()).select_from(GalvanizationLoad).where(active))).scalar_one()
    page = select(GalvanizationLoad.id).where(active).order_by(*newest).limit(LIMITE_RELATORIO)
    item = GalvanizationLoadItem
    stmt = (
        select(
            item.load_id, item.proposal_id, item.sent_quantity, item.returned_quantity, item.sent_weight, item.returned_weight,
            GalvanizationLoad.status.label("load_status"), GalvanizationLoad.sent_at, GalvanizationLoad.expected_return_date, GalvanizationLoad.returned_at,
            Proposal.proposal_number, Proposal.customer_name, Proposal.project_name, Proposal.lot,
        )
        .join(GalvanizationLoad, GalvanizationLoad.id == item.load_id)
        .join(Proposal, Proposal.id == item.proposal_id)
        .where(item.active.is_(True), item.load_id.in_(page))
        .order_by(*newest, item.proposal_id, item.id)
    )
    found = (await session.execute(stmt)).all()
    return await asyncio.to_thread(_group_galvanization, found), total > LIMITE_RELATORIO


async def _remanagement_rows(session: AsyncSession, filtros) -> tuple[list[dict], bool]:
    proposal_id = int(filtros["proposal_id"]) if filtros.get("proposal_id") else None
    page = await proposals.list_remanagements(session, proposal_id=proposal_id, limit=LIMITE_RELATORIO, offset=0)
    proposal_ids = {pid for op in page.items for pid in (op.source_proposal_id, op.destination_proposal_id)}
    item_ids = {item.source_item_id for op in page.items for item in op.items}
    found = {
        row.id: row
        for row in (await session.execute(select(Proposal.id, Proposal.proposal_number, Proposal.customer_name, Proposal.project_name, Proposal.lot).where(Proposal.id.in_(proposal_ids)))).all()
    }
    items = {row.id: row for row in (await session.execute(select(ProposalItem.id, ProposalItem.item_number, ProposalItem.description).where(ProposalItem.id.in_(item_ids)))).all()}
    users = await proposals._user_display_names(session, [op.created_by for op in page.items])
    rows: list[dict] = []
    for op in page.items:
        source, destination = found.get(op.source_proposal_id), found.get(op.destination_proposal_id)
        for line in op.items:
            item = items.get(line.source_item_id)
            weight = line.quantity * line.weight_snapshot if line.weight_snapshot is not None else None
            rows.append(
                {
                    "data_hora": datetime_br(op.created_at),
                    "usuario": users.get(op.created_by) or "",
                    "proposta_origem": source.proposal_number if source else "",
                    "cliente_origem": source.customer_name if source else "",
                    "proposta_destino": destination.proposal_number if destination else "",
                    "cliente_destino": destination.customer_name if destination else "",
                    "numero_item": item.item_number if item else "",
                    "codigo_produto": line.product_code or "",
                    "item_descricao": (item.description if item else "") or "",
                    "quantidade": number_text(line.quantity),
                    "peso_remanejado": number_text(weight),
                    "observacao": op.reason,
                    "source_proposal_id": op.source_proposal_id,
                    "destination_proposal_id": op.destination_proposal_id,
                    "proposal_id": op.source_proposal_id,
                    "_obra_origem": source.project_name if source else "",
                    "_obra_destino": destination.project_name if destination else "",
                    "_lote_origem": source.lot if source else "",
                    "_lote_destino": destination.lot if destination else "",
                }
            )
    return rows, page.total > LIMITE_RELATORIO


def _production_cards(rows):
    return [
        count_card("em_producao", "Propostas em producao", rows, lambda r: r["_status"] in ACTIVE_PRODUCTION),
        count_card("completa", "Producao completa", rows, lambda r: r["_status"] == "FINALIZADO"),
        count_card("parcial", "Producao parcial", rows, lambda r: r["_status"] == "FINALIZADO_PARCIAL"),
        sum_card("peso_produzido", "Peso produzido atual", rows, "peso_produzido_atual", "kg"),
        count_card("pend_remanejamento", "Pend. remanejamento", rows, lambda r: r["_status"] == "ITEM_PENDENTE_FABRICACAO"),
    ]


def _galvanization_cards(rows):
    returned = "RETORNADA_GALVANIZACAO"
    return [
        _distinct_card("cargas_abertas", "Cargas abertas", rows, "load_id", lambda r: r["_status_carga"] != returned),
        _distinct_card("cargas_finalizadas", "Cargas finalizadas", rows, "load_id", lambda r: r["_status_carga"] == returned),
        sum_card("kg_enviados", "Kg enviados", rows, "peso_enviado", "kg"),
        sum_card("kg_retornados", "Kg retornados", rows, "peso_retornado", "kg"),
        sum_card("kg_pendentes", "Kg pendentes", rows, "peso_pendente", "kg"),
        count_card("pendentes_retorno", "Pendentes de retorno", rows, lambda r: Decimal(r["peso_pendente"] or "0") > 0),
    ]


def _expedition_cards(rows):
    return [
        count_card("entregues_completas", "Entregues completas", rows, lambda r: "ENTREGUE" in (r["_status"], r["_geral"])),
        count_card("entregues_parciais", "Entregues parciais", rows, lambda r: r["_status"] == "ENTREGUE_PARCIAL"),
        count_card("pendentes_entrega", "Pendentes entrega", rows, lambda r: r["_status"] in ACTIVE_EXPEDITION),
        sum_card("itens_pendentes", "Itens pendentes", rows, "itens_pendentes"),
        sum_card("kg_entregue", "Kg entregue atual", rows, "kg_entregue_atual", "kg"),
    ]


def _warehouse_cards(rows):
    return [
        count_card("pendentes", "Pendentes almox.", rows, lambda r: r["_status"] in {"AGUARDANDO_CONFIRMACAO", "EM_SEPARACAO"}),
        count_card("em_separacao", "Em separacao", rows, lambda r: r["_status"] == "EM_SEPARACAO"),
        count_card("separadas", "Separadas", rows, lambda r: r["_status"] == "SEPARADO"),
        count_card("sem_parafusos", "Sem parafusos", rows, lambda r: r["_status"] == "SEM_PARAFUSOS"),
        count_card("entregue", "Almox. entregue", rows, lambda r: r["_status"] == "ALMOXARIFADO_ENTREGUE"),
    ]


def _remanagement_cards(rows):
    return [
        count_card("remanejamentos", "Remanejamentos", rows, lambda r: True),
        _distinct_card("origens", "Origem distintas", rows, "source_proposal_id"),
        _distinct_card("destinos", "Destino distintos", rows, "destination_proposal_id"),
        sum_card("itens", "Itens remanejados", rows, "quantidade"),
        sum_card("peso", "Peso remanejado", rows, "peso_remanejado", "kg"),
    ]


_PROPOSTA_CLIENTE = (("proposta", "Proposta"), ("cliente", "Cliente"))

# slug -> (area do desktop, titulo, colunas, linhas, cartoes, avisos, nome no arquivo)
AREAS = {
    "production": (
        "PRODUCAO", "Relatorio de Producao",
        (*_PROPOSTA_CLIENTE, ("status_producao", "Status produção"), ("obra_site", "Obra/Site"), ("peso_produzido_atual", "Peso produzido"), ("lote", "Lote"),
         ("total_itens", "Itens"), ("itens_produzidos", "Produzidos"), ("peso_total_itens", "Peso total")),
        _production_rows, _production_cards,
        ("Dados lidos do PostgreSQL exclusivamente pela API.", "Pesos dependem dos itens oficiais ja cadastrados na proposta."),
        "producao",
    ),
    "galvanization": (
        "GALVANIZACAO", "Relatorio de Galvanizacao",
        (*_PROPOSTA_CLIENTE, ("status_galvanizacao", "Status galv."), ("carga_id", "Carga"), ("status_carga", "Status carga"), ("obra_site", "Obra/Site"),
         ("peso_enviado", "Peso enviado"), ("lote", "Lote"), ("data_envio_galv", "Envio"), ("data_prevista_retorno", "Prev. retorno"), ("data_retorno", "Retorno"),
         ("peso_retornado", "Peso retornado"), ("peso_pendente", "Peso pendente")),
        _galvanization_rows, _galvanization_cards,
        ("Dados de galvanizacao usam cargas oficiais retornadas pela API.",),
        "galvanizacao",
    ),
    "expedition": (
        "EXPEDICAO", "Relatorio de Expedicao",
        (*_PROPOSTA_CLIENTE, ("status_expedicao", "Status expedição"), ("obra_site", "Obra/Site"), ("kg_entregue_atual", "Kg entregue"), ("lote", "Lote"),
         ("total_itens", "Itens"), ("itens_entregues", "Entregues"), ("itens_pendentes", "Pendentes")),
        _expedition_rows, _expedition_cards,
        ("Expedicao consultada no modulo oficial da API.",),
        "expedicao",
    ),
    "warehouse": (
        "ALMOXARIFADO", "Relatorio de Almoxarifado",
        (*_PROPOSTA_CLIENTE, ("status_almoxarifado", "Status almox."), ("obra_site", "Obra/Site"), ("lote", "Lote"), ("necessita_almoxarifado", "Necessita")),
        _warehouse_rows, _warehouse_cards,
        ("Almoxarifado lido da proposta oficial no PostgreSQL.",),
        "almoxarifado",
    ),
    "remanagements": (
        "REMANEJAMENTOS", "Relatorio de Remanejamentos",
        (("data_hora", "Data"), ("usuario", "Usuário"), ("proposta_origem", "Origem"), ("cliente_origem", "Cliente origem"), ("proposta_destino", "Destino"),
         ("cliente_destino", "Cliente destino"), ("numero_item", "Item"), ("codigo_produto", "Código"), ("item_descricao", "Descrição"), ("quantidade", "Qtd."),
         ("peso_remanejado", "Peso remanej."), ("observacao", "Observação")),
        _remanagement_rows, _remanagement_cards,
        ("Operacoes compensadas: material pronto A para B e producao realocada B para A. Nao representam entrega ao cliente.",),
        "remanejamentos",
    ),
}


def _apply_filters(rows: list[dict], filtros: Mapping[str, str]) -> Iterable[dict]:
    for name, keys in _TEXT_FILTERS.items():
        needle = (filtros.get(name) or "").strip()
        if needle:
            rows = [row for row in rows if any(text_matches(name, needle, row.get(key)) for key in keys)]
    status = (filtros.get("status") or "").strip().upper()
    if status:
        # remanejamentos nao tem status de proposta: o filtro nao se aplica (igual ao desktop).
        rows = [row for row in rows if "_status" not in row or status in (row["_status"] or row.get("_geral") or "").upper()]
    return rows


async def operational_report(session: AsyncSession, area: str, filtros: Mapping[str, str]) -> ReportResponse:
    code, title, columns, load, cards, warnings, _filename = AREAS[area]
    rows, truncated = await load(session, filtros)
    return await asyncio.to_thread(lambda: build_report(code, title, columns, list(_apply_filters(rows, filtros)), cards, warnings, truncated))

"""Relatorio de propostas duplicadas pela chave canonica do numero (D4 do plano da busca inteligente).

SOMENTE LEITURA: so executa SELECT, em transacao READ ONLY (o PostgreSQL recusa qualquer escrita).
Nao funde nem altera nada. Nao imprime cliente, senha nem URL de conexao: so numero da proposta,
ids e contagens. A chave e calculada em Python (`canonical_proposal_key`) a partir de
`proposal_number`, entao funciona mesmo antes da migration 0048 (coluna `proposal_number_key`).

Uso (banco por DATABASE_URL, como a API):
    set DATABASE_URL=postgresql+asyncpg://usuario:senha@127.0.0.1:55700/controle_producao_dev
    python scripts/relatorio_propostas_duplicadas.py
    python scripts/relatorio_propostas_duplicadas.py --json

Sai sempre com codigo 0 quando consegue rodar (relatorio informativo); erro de conexao sai com 2.
A ultima linha de texto e `Total de grupos duplicados: N`.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from collections import defaultdict
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api.app.modules.proposals.number_key import canonical_proposal_key  # noqa: E402

# Movimentos = eventos de historico + remanejamentos (origem ou destino) + baixa de estoque da entrada no Almoxarifado
# (nao ha tabela propria de movimento de estoque: a baixa fica em proposals.warehouse_stock_deducted_at).
PROPOSALS_SQL = """
SELECT p.id, p.proposal_number, p.current_status, p.is_partial, p.created_at,
       (SELECT count(*) FROM proposal_items i WHERE i.proposal_id = p.id) AS items,
       (SELECT count(*) FROM proposal_events e WHERE e.proposal_id = p.id) AS events,
       (SELECT count(*) FROM proposal_remanagements r
         WHERE r.source_proposal_id = p.id OR r.destination_proposal_id = p.id) AS remanagements,
       (p.warehouse_stock_deducted_at IS NOT NULL) AS stock_deducted
FROM proposals p
ORDER BY p.id
"""

_ONLY_SELECT = re.compile(r"^\s*SELECT\b", re.IGNORECASE)
_WRITE_WORDS = re.compile(r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|GRANT|REVOKE|COPY|MERGE|CALL)\b", re.IGNORECASE)


def assert_select_only(sql: str) -> str:
    """Recusa qualquer SQL que nao seja um unico SELECT (defesa extra alem da transacao READ ONLY)."""
    if not _ONLY_SELECT.match(sql) or ";" in sql.strip().rstrip(";") or _WRITE_WORDS.search(sql):
        raise ValueError("Este relatorio so executa SELECT.")
    return sql


def group_duplicates(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Agrupa propostas pela chave canonica e devolve so os grupos com mais de uma. Logica pura, sem I/O.

    Cada linha precisa de `id` e `proposal_number`; o resto e repassado. Numero sem digito (chave vazia) nao agrupa.
    """
    by_key: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        key = canonical_proposal_key(row.get("proposal_number"))
        if key:
            by_key[key].append(dict(row))
    groups = []
    for key, members in by_key.items():
        if len(members) > 1:
            members.sort(key=lambda m: m["id"])
            groups.append({"key": key, "count": len(members), "proposals": members})
    groups.sort(key=lambda g: g["key"])
    return groups


def _fmt_date(value: Any) -> str:
    return value.strftime("%Y-%m-%d %H:%M") if hasattr(value, "strftime") else str(value or "-")


def format_text(groups: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for group in groups:
        lines.append(f"Chave {group['key']} ({group['count']} propostas)")
        for p in group["proposals"]:
            movimentos = (p.get("events") or 0) + (p.get("remanagements") or 0) + (1 if p.get("stock_deducted") else 0)
            lines.append(
                f"  id={p['id']} numero={p['proposal_number']!r} status={p.get('current_status') or '-'} "
                f"itens={p.get('items', 0)} movimentos={movimentos} "
                f"(eventos={p.get('events', 0)} remanejamentos={p.get('remanagements', 0)} "
                f"baixa_estoque={'sim' if p.get('stock_deducted') else 'nao'}) "
                f"criada={_fmt_date(p.get('created_at'))} parcial={'sim' if p.get('is_partial') else 'nao'}"
            )
    lines.append(f"Total de grupos duplicados: {len(groups)}")
    return "\n".join(lines)


def format_json(groups: list[dict[str, Any]]) -> str:
    return json.dumps({"total_grupos": len(groups), "grupos": groups}, ensure_ascii=False, indent=2, default=str)


async def fetch_rows() -> list[dict[str, Any]]:
    # Import tardio: a logica de agrupamento (e o teste) nao precisa de driver nem de configuracao.
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    from api.app.core.config import get_settings

    url = get_settings().database_url.strip()
    if not url:
        raise RuntimeError("DATABASE_URL nao configurada.")
    # default_transaction_read_only: o servidor recusa escrita em qualquer transacao desta conexao.
    engine = create_async_engine(url, connect_args={"server_settings": {"default_transaction_read_only": "on"}})
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SET TRANSACTION READ ONLY"))
            result = await conn.execute(text(assert_select_only(PROPOSALS_SQL)))
            return [dict(row) for row in result.mappings()]
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Lista propostas duplicadas pela chave canonica do numero (somente leitura).")
    parser.add_argument("--json", action="store_true", help="Saida em JSON.")
    args = parser.parse_args(argv)
    try:
        rows = asyncio.run(fetch_rows())
    except Exception as exc:  # nao ecoa a URL: a mensagem do driver pode conter host/usuario
        print(f"Falha ao ler o banco ({type(exc).__name__}). Confira DATABASE_URL.", file=sys.stderr)
        return 2
    groups = group_duplicates(rows)
    print(format_json(groups) if args.json else format_text(groups))
    return 0


if __name__ == "__main__":
    sys.exit(main())

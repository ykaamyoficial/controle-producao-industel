"""proposals: chave canonica do numero (proposal_number_key) com backfill e indice nao unico

Revision ID: 20261123_0048
Revises: 20261109_0047
Create Date: 2026-11-23
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = "20261123_0048"
down_revision: str | None = "20261109_0047"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# COPIA congelada de api/app/modules/proposals/number_key.py::canonical_proposal_key.
# Migration nao importa codigo da aplicacao; api/tests/test_proposal_number_key.py garante que as duas batem.
def _canonical_proposal_key(text: str | None) -> str:
    if not text:
        return ""
    cleaned = re.sub(r"[\s._/\\]+", "", unicodedata.normalize("NFKC", text).upper())
    first_digit = re.search(r"[0-9]", cleaned)
    if first_digit is None:
        return ""
    prefix = re.sub(r"[^A-Z]", "", cleaned[: first_digit.start()]) or "CP"
    match = re.match(r"^([0-9]+)(.*)$", cleaned[first_digit.start():], re.DOTALL)
    digits, suffix = match.groups()
    return f"{prefix}{digits.lstrip('0') or '0'}{suffix}"[:80]


def upgrade() -> None:
    # NOT NULL com default '' (constante, sem reescrever a tabela): codigo antigo que insira sem a coluna continua funcionando.
    op.add_column("proposals", sa.Column("proposal_number_key", sa.String(length=80), nullable=False, server_default=""))
    bind = op.get_bind()
    rows = bind.execute(sa.text("SELECT id, proposal_number FROM proposals")).all()
    updates = [{"id": row.id, "key": _canonical_proposal_key(row.proposal_number)} for row in rows]
    if updates:
        bind.execute(sa.text("UPDATE proposals SET proposal_number_key = :key WHERE id = :id"), updates)
    # Nao unico: existem duplicatas reais (ex.: CP 05530 e CP05530).
    op.create_index("ix_proposals_proposal_number_key", "proposals", ["proposal_number_key"])


def downgrade() -> None:
    op.drop_index("ix_proposals_proposal_number_key", table_name="proposals")
    op.drop_column("proposals", "proposal_number_key")

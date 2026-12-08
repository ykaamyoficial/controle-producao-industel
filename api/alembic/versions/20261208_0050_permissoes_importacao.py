"""permissions: cria nomus.read e proposals.import e concede a quem ja tem proposals.create

Revision ID: 20261208_0050
Revises: 20261204_0049
Create Date: 2026-12-08
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op


revision: str = "20261208_0050"
down_revision: str | None = "20261204_0049"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "INSERT INTO permissions (code, name, module, description) VALUES "
        "('nomus.read', 'Consultar o Nomus', 'proposals', NULL), "
        "('proposals.import', 'Importar propostas (PDF e Nomus)', 'proposals', NULL) "
        "ON CONFLICT (code) DO NOTHING"
    )
    op.execute(
        """
        INSERT INTO role_permissions (role_id, permission_id)
        SELECT role_permissions.role_id, novo.id
          FROM role_permissions
          JOIN permissions AS cria ON cria.id = role_permissions.permission_id AND cria.code = 'proposals.create'
         CROSS JOIN permissions AS novo
         WHERE novo.code IN ('nomus.read', 'proposals.import')
        ON CONFLICT DO NOTHING
        """
    )


def downgrade() -> None:
    op.execute("DELETE FROM role_permissions WHERE permission_id IN (SELECT id FROM permissions WHERE code IN ('nomus.read', 'proposals.import'))")
    op.execute("DELETE FROM permissions WHERE code IN ('nomus.read', 'proposals.import')")

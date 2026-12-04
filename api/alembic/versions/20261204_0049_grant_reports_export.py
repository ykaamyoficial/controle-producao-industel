"""permissions: cria reports.export e concede a quem ja ve propostas, areas, fiscal ou logistica

Revision ID: 20261204_0049
Revises: 20261123_0048
Create Date: 2026-12-04
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op


revision: str = "20261204_0049"
down_revision: str | None = "20261123_0048"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "INSERT INTO permissions (code, name, module, description) "
        "VALUES ('reports.export', 'Exportar listas e relatorios', 'reports', NULL) ON CONFLICT (code) DO NOTHING"
    )
    op.execute(
        """
        INSERT INTO role_permissions (role_id, permission_id)
        SELECT DISTINCT role_permissions.role_id, novo.id
          FROM role_permissions
          JOIN permissions AS ver ON ver.id = role_permissions.permission_id
         CROSS JOIN permissions AS novo
         WHERE novo.code = 'reports.export'
           AND ver.code IN ('proposals.view', 'proposal_items.view', 'production.view', 'galvanization.view',
                            'expedition.view', 'fiscal.view', 'logistics.view')
        ON CONFLICT DO NOTHING
        """
    )


def downgrade() -> None:
    op.execute("DELETE FROM role_permissions WHERE permission_id IN (SELECT id FROM permissions WHERE code = 'reports.export')")
    op.execute("DELETE FROM permissions WHERE code = 'reports.export'")

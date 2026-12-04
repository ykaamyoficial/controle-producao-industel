"""Permissao dos relatorios fiscais (F4a-T7). Roda sem banco."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from api.app.core.exceptions import ApiError
from api.app.database.session import get_db_session
from api.app.main import create_app
from api.app.modules.auth.dependencies import get_current_active_user
from api.app.modules.reports import router

EXPORTAR = "/api/v1/reports/fiscal/PENDENTES/export"


class FiscalReportPermissionTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(router, "fiscal_report", AsyncMock(side_effect=ApiError("PASSOU", "passou", status_code=418)))
        patcher.start()
        self.addCleanup(patcher.stop)

    def _como(self, codigos):
        role = SimpleNamespace(active=True, permissions=[SimpleNamespace(code=code, active=True) for code in codigos])
        user = SimpleNamespace(id=1, active=True, is_superuser=False, roles=[role])
        app = create_app()
        app.dependency_overrides[get_current_active_user] = lambda: user
        app.dependency_overrides[get_db_session] = lambda: None
        self.client = TestClient(app)

    def test_ver_exige_fiscal_view(self):
        self._como(["proposals.view", "reports.export"])
        self.assertEqual(self.client.get("/api/v1/reports/fiscal/PENDENTES").status_code, 403)
        self._como(["fiscal.view"])
        self.assertEqual(self.client.get("/api/v1/reports/fiscal/PENDENTES").status_code, 418)

    def test_exportar_exige_reports_export(self):
        self._como(["fiscal.view"])
        self.assertEqual(self.client.get(EXPORTAR).status_code, 403)
        self._como(["reports.export"])
        self.assertEqual(self.client.get(EXPORTAR).status_code, 403)
        self._como(["fiscal.view", "reports.export"])
        self.assertEqual(self.client.get(EXPORTAR).status_code, 418)


if __name__ == "__main__":
    unittest.main()

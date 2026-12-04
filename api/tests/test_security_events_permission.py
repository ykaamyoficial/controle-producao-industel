"""Auditoria de seguranca so para superusuario (F4a-T4). Roda sem banco."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from api.app.core.exceptions import ApiError
from api.app.database.session import get_db_session
from api.app.main import create_app
from api.app.modules.auth.dependencies import get_current_active_user
from api.app.modules.security_events import service


class SecurityEventsPermissionTests(unittest.TestCase):
    def setUp(self):
        passed = AsyncMock(side_effect=ApiError("PASSOU", "passou", status_code=418))
        for name in ("list_events", "get_event"):
            patcher = patch.object(service, name, passed)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _como(self, *, superuser, codigos):
        role = SimpleNamespace(active=True, permissions=[SimpleNamespace(code=code, active=True) for code in codigos])
        user = SimpleNamespace(id=1, active=True, is_superuser=superuser, roles=[role])
        app = create_app()
        app.dependency_overrides[get_current_active_user] = lambda: user
        app.dependency_overrides[get_db_session] = lambda: None
        self.client = TestClient(app)

    def test_audit_view_nao_basta(self):
        self._como(superuser=False, codigos=["audit.view"])
        self.assertEqual(self.client.get("/api/v1/security-events").status_code, 403)
        self.assertEqual(self.client.get("/api/v1/security-events/1").status_code, 403)

    def test_superusuario_passa(self):
        self._como(superuser=True, codigos=[])
        self.assertEqual(self.client.get("/api/v1/security-events").status_code, 418)
        self.assertEqual(self.client.get("/api/v1/security-events/1").status_code, 418)


if __name__ == "__main__":
    unittest.main()

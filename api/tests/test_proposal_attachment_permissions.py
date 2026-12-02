from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from api.app.core.exceptions import ApiError
from api.app.database.session import get_db_session
from api.app.main import create_app
from api.app.modules.auth import permissions as p
from api.app.modules.auth.dependencies import get_current_active_user
from api.app.modules.proposal_attachments import service

WRITE_PERMISSIONS = (
    p.PROPOSALS_UPDATE,
    p.PRODUCTION_UPDATE,
    p.GALVANIZATION_UPDATE,
    p.EXPEDITION_UPDATE,
    p.FISCAL_REGISTER_EMISSION,
)


def _user(*codes: str, superuser: bool = False) -> SimpleNamespace:
    role = SimpleNamespace(active=True, permissions=[SimpleNamespace(code=code, active=True) for code in codes])
    return SimpleNamespace(id=1, active=True, is_superuser=superuser, roles=[role])


class ProposalAttachmentUploadPermissionTests(unittest.TestCase):
    def _upload(self, user):
        app = create_app()
        app.dependency_overrides[get_current_active_user] = lambda: user
        app.dependency_overrides[get_db_session] = lambda: None
        passed = ApiError("PASSOU", "passou", status_code=418)
        with patch.object(service, "upload_attachment", AsyncMock(side_effect=passed)) as upload:
            response = TestClient(app).post(
                "/api/v1/proposals/1/attachments", files={"file": ("foto.jpg", b"x", "image/jpeg")}
            )
        return response, upload

    def _assert_denied(self, user):
        response, upload = self._upload(user)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["error"]["code"], "PERMISSION_DENIED")
        upload.assert_not_awaited()

    def test_view_only_cannot_upload(self):
        self._assert_denied(_user(p.PROPOSALS_VIEW))

    def test_each_write_permission_can_upload(self):
        for code in WRITE_PERMISSIONS:
            with self.subTest(code=code):
                response, _ = self._upload(_user(p.PROPOSALS_VIEW, code))
                self.assertEqual(response.status_code, 418)

    def test_superuser_can_upload(self):
        response, _ = self._upload(_user(superuser=True))
        self.assertEqual(response.status_code, 418)

    def test_other_write_permissions_cannot_upload(self):
        for code in (p.CHAT_SEND, p.INSPECTION_EDIT, p.LOGISTICS_EDIT):
            with self.subTest(code=code):
                self._assert_denied(_user(p.PROPOSALS_VIEW, code))


if __name__ == "__main__":
    unittest.main()

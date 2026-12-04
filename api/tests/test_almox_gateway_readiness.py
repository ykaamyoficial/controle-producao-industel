"""A producao pronta para o gateway do Almox+ (fusao, F3-T4). Roda sem banco."""

from __future__ import annotations

import asyncio
import os
import tempfile
import time
import unittest
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import jwt
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from api.app.core.config import SUPPORTED_FEATURES, get_settings
from api.app.database.session import get_db_session, get_engine
from api.app.main import create_app
from api.app.maintenance.middleware import MaintenanceMiddleware
from api.app.maintenance.models import MaintenanceReasonCode, MaintenanceState, MaintenanceStateName
from api.app.modules.auth.tokens import create_service_token, decode_access_token
from api.app.modules.chat import router as chat_router


GATEWAY = {"X-Client-Kind": "almox"}


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


class GatewayReadinessTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, {
            "DATABASE_URL": "",
            "SECRET_KEY": "chave-de-teste-com-mais-de-32-caracteres!",
            "ALMOX_SERVICE_SECRET": "segredo-de-servico-de-teste-com-mais-de-32",
            "CLIENT_VERSION_ENFORCEMENT_ENABLED": "true",
            "MAINTENANCE_STATE_DIR": tmp.name,
        })
        env.start()
        self.addCleanup(get_engine.cache_clear)
        self.addCleanup(get_settings.cache_clear)
        self.addCleanup(env.stop)
        get_settings.cache_clear()
        get_engine.cache_clear()

        self.user = SimpleNamespace(
            id=7, username="pessoa", display_name="Pessoa", email=None, active=True, is_superuser=False,
            password_must_change=False, locked_until=None, roles=[], avatar_bytes=None, avatar_mime=None,
        )
        lookup = patch("api.app.modules.auth.repository.get_user_by_id", AsyncMock(return_value=self.user))
        lookup.start()
        self.addCleanup(lookup.stop)
        self.app = create_app()
        self.app.dependency_overrides[get_db_session] = lambda: None
        self.client = TestClient(self.app, raise_server_exceptions=False)

    def _token(self) -> str:
        return create_service_token(7)[0]

    def _claims(self, **changes) -> dict:
        return {**decode_access_token(self._token()), **changes}

    def _me(self, token: str, **headers):
        return self.client.get("/api/v1/auth/me", headers={**GATEWAY, **_bearer(token), **headers})

    def _assert_refused(self, response, code: str = "TOKEN_INVALID"):
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (401, code), response.text)

    def test_chat_ws_solta_a_conexao_antes_de_aceitar(self):
        order: list[str] = []
        session = SimpleNamespace(close=AsyncMock(side_effect=lambda: order.append("session.close")))
        websocket = MagicMock(
            accept=AsyncMock(side_effect=lambda: order.append("accept")),
            receive_text=AsyncMock(side_effect=WebSocketDisconnect()),
            close=AsyncMock(),
        )
        self.user.is_superuser = True
        with patch.object(chat_router, "get_current_user_ws", AsyncMock(return_value=(self.user, int(time.time()) + 60))):
            asyncio.run(chat_router.chat_websocket(websocket, session))
        self.assertEqual(order, ["session.close", "accept"])

    def test_pedido_do_gateway_passa_com_enforcement_de_versao(self):
        token = self._token()
        self.assertEqual(self.client.get("/api/v1/auth/me", headers=_bearer(token)).status_code, 426)
        self.assertEqual(self._me(token).status_code, 200)

    def test_manutencao_ativa_bloqueia_negocio_do_gateway(self):
        now = datetime.now(UTC)
        state = MaintenanceState(
            state=MaintenanceStateName.ACTIVE, maintenance_id="m-1", reason_code=MaintenanceReasonCode.EMERGENCY_MAINTENANCE,
            message="Em manutencao", policy_revision=1, updated_at=now, started_at=now,
        )
        client = TestClient(MaintenanceMiddleware(self.app, service=SimpleNamespace(get_state=lambda: state)), raise_server_exceptions=False)
        blocked = client.get("/api/v1/proposals", headers={**GATEWAY, **_bearer(self._token())})
        self.assertEqual((blocked.status_code, blocked.json()["error"]["code"]), (503, "MAINTENANCE_MODE_ACTIVE"), blocked.text)
        self.assertIn("Retry-After", blocked.headers)
        # a rota de token segue ate a conferencia de assinatura, que recusa o pedido sem assinatura
        token_route = client.post("/api/v1/integrations/almox/token", headers=GATEWAY, json={"producao_user_id": 7})
        self.assertEqual(token_route.status_code, 401, token_route.text)

    def test_token_forjado_recusado(self):
        forged = jwt.encode(self._claims(), "outra-chave-com-mais-de-32-caracteres!!", algorithm="HS256")
        self._assert_refused(self._me(forged))

    def test_token_de_servico_vencido_recusado(self):
        past = int(time.time()) - 600
        expired = jwt.encode(self._claims(iat=past, exp=past + 300), get_settings().secret_key, algorithm="HS256")
        self._assert_refused(self._me(expired), "TOKEN_EXPIRED")

    def test_token_de_servico_pela_internet_recusado_em_rota_de_negocio(self):
        token = self._token()
        for header in ("x-forwarded-for", "x-forwarded-host", "cf-connecting-ip", "cf-ray"):
            with self.subTest(header=header):
                self._assert_refused(self.client.get("/api/v1/proposals", headers={**GATEWAY, **_bearer(token), header: "x"}))

    def test_token_de_servico_sem_cabecalho_de_proxy_aceito(self):
        response = self._me(self._token())
        self.assertEqual((response.status_code, response.json()["id"]), (200, 7), response.text)

    def test_feature_almox_gateway_publicada(self):
        self.assertIn("almox_gateway", SUPPORTED_FEATURES)


if __name__ == "__main__":
    unittest.main()

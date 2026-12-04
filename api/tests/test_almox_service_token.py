"""Token de servico do Almox+ e revogacao de sessoes pedida por ele (fusao, F2-T10).

A primeira classe roda sem banco; a segunda exige o PostgreSQL de teste.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from api.app.channels.db_models import ClientInstallation
from api.app.core.client_version_middleware import ClientVersionMiddleware
from api.app.core.config import get_settings
from api.app.core.exceptions import ApiError, install_exception_handlers
from api.app.database.session import dispose_engine, get_db_session, get_sessionmaker
from api.app.main import create_app
from api.app.maintenance.middleware import is_allowlisted
from api.app.modules.almox_integration import service as almox_service
from api.app.modules.almox_integration.signing import sign_service
from api.app.modules.auth import service as auth_service
from api.app.modules.auth.dependencies import get_current_user, get_current_user_ws
from api.app.modules.auth.models import AuthSession, SecurityEvent, User
from api.app.modules.auth.tokens import create_access_token, create_service_token, decode_access_token
from api.app.modules.notifications import device_service
from api.app.modules.notifications.models import NotificationDevice
from api.app.modules.notifications.schemas import NotifierDeviceRegisterPayload
from api.tests import test_auth_integration as auth_base


SEGREDO = "segredo-de-servico-de-teste-com-mais-de-32"
TOKEN_PATH = "/api/v1/integrations/almox/token"


def revoke_path(user_id: int) -> str:
    return f"/api/v1/integrations/almox/users/{user_id}/revoke-sessions"


class ServiceTokenUnitTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"SECRET_KEY": "chave-de-teste-com-mais-de-32-caracteres!"})
        env.start()
        self.addCleanup(get_settings.cache_clear)
        self.addCleanup(env.stop)
        get_settings.cache_clear()

    def test_token_de_servico_dura_300s_sem_sid_com_act(self):
        token, expires_at = create_service_token(7)
        payload = decode_access_token(token)
        self.assertEqual((payload["sub"], payload["type"], payload["act"]), ("7", "access", "almox"))
        self.assertNotIn("sid", payload)
        self.assertEqual(payload["exp"] - payload["iat"], 300)
        self.assertEqual(int(expires_at.timestamp()), payload["exp"])

    def test_token_de_servico_pela_internet_e_recusado(self):
        user = SimpleNamespace(id=7, active=True, password_must_change=True)
        token, _ = create_service_token(7)
        headers = {"authorization": f"Bearer {token}"}
        app = FastAPI()
        install_exception_handlers(app)
        app.dependency_overrides[get_db_session] = lambda: None

        @app.get("/api/v1/proposals")
        async def rota(current=Depends(get_current_user)):
            return {"id": current.id}

        client = TestClient(app)
        with patch("api.app.modules.auth.repository.get_user_by_id", AsyncMock(return_value=user)):
            # sem proxy: nem sessao nem troca obrigatoria
            self.assertEqual(client.get("/api/v1/proposals", headers=headers).json(), {"id": 7})
            refused = client.get("/api/v1/proposals", headers={**headers, "cf-ray": "abc"})
            self.assertEqual((refused.status_code, refused.json()["error"]["code"]), (401, "TOKEN_INVALID"))

            socket = SimpleNamespace(headers=headers)
            self.assertIs(asyncio.run(get_current_user_ws(socket, None))[0], user)
            proxied = SimpleNamespace(headers={**headers, "x-forwarded-host": "api.exemplo"})
            self.assertIsNone(asyncio.run(get_current_user_ws(proxied, None)))
            user.active = False
            self.assertIsNone(asyncio.run(get_current_user_ws(socket, None)))

    def test_token_de_servico_nao_registra_agente_de_avisos(self):
        # credencial longa: recusada aqui, mesmo em chamada direta pela rede interna
        user = SimpleNamespace(id=7, active=True, is_superuser=True, password_must_change=False, roles=[])
        app = create_app()
        app.dependency_overrides[get_db_session] = lambda: None
        client = TestClient(app, raise_server_exceptions=False)
        registered = {"device_token": "t" * 32, "expires_at": "2030-01-01T00:00:00Z", "user": {"id": 7, "username": "p", "display_name": "P"}}

        def post(token):
            return client.post("/api/v1/notifications/devices", json={"installation_id": "inst-0001-aaaa"}, headers={"Authorization": f"Bearer {token}"})

        with patch("api.app.modules.auth.repository.get_user_by_id", AsyncMock(return_value=user)), patch(
            "api.app.modules.notifications.device_service.register_device", AsyncMock(return_value=registered)
        ) as register:
            refused = post(create_service_token(7)[0])
            self.assertEqual((refused.status_code, refused.json()["error"]["code"]), (403, "PERMISSION_DENIED"), refused.text)
            register.assert_not_awaited()
            self.assertEqual(post(create_access_token(7)[0]).status_code, 201)
            register.assert_awaited_once()

    def test_manutencao_libera_so_as_rotas_de_servico(self):
        self.assertTrue(is_allowlisted(TOKEN_PATH))
        self.assertTrue(is_allowlisted(revoke_path(7)))
        self.assertFalse(is_allowlisted("/api/v1/integrations/almox/proposals"))
        self.assertFalse(is_allowlisted("/api/v1/users"))

    def test_x_client_kind_almox_passa_sem_versao(self):
        os.environ["CLIENT_VERSION_ENFORCEMENT_ENABLED"] = "true"
        get_settings.cache_clear()
        app = FastAPI()
        app.add_middleware(ClientVersionMiddleware)

        @app.get("/api/v1/proposals")
        async def rota():
            return {}

        client = TestClient(app)
        self.assertEqual(client.get("/api/v1/proposals").status_code, 426)
        self.assertEqual(client.get("/api/v1/proposals", headers={"X-Client-Kind": "outro"}).status_code, 426)
        self.assertEqual(client.get("/api/v1/proposals", headers={"X-Client-Kind": "almox"}).status_code, 200)


# Mesmo banco, limpeza e atalhos de test_auth_integration, sem rodar os testes dela de novo.
_AuthHarness = type(
    "_AuthHarness",
    (unittest.TestCase,),
    {k: v for k, v in vars(auth_base.AuthIntegrationTests).items() if not k.startswith(("test_", "__d", "__w"))},
)


class ServiceRoutesIntegrationTests(_AuthHarness):
    @classmethod
    def setUpClass(cls):
        env = patch.dict(os.environ, {"ALMOX_SERVICE_SECRET": SEGREDO})
        env.start()
        cls.addClassCleanup(get_settings.cache_clear)
        cls.addClassCleanup(env.stop)
        auth_base.AuthIntegrationTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        auth_base.AuthIntegrationTests.tearDownClass.__func__(cls)

    def _service_post(self, path: str, payload: dict):
        body = json.dumps(payload, separators=(",", ":")).encode()
        headers = sign_service(SEGREDO, "POST", path, int(time.time()), body)
        return self.client.post(path, content=body, headers={**headers, "Content-Type": "application/json"})

    def _revoke(self, user_id: int = 1, motivo: str = "usuario_desativado"):
        return self._service_post(revoke_path(user_id), {"motivo": motivo})

    def _rows(self, statement):
        async def run():
            async with get_sessionmaker()() as session:
                return (await session.execute(statement)).scalars().all()

        return asyncio.run(run())

    def _set_admin(self, **values):
        async def run():
            async with get_sessionmaker()() as session:
                user = await session.get(User, 1)
                for key, value in values.items():
                    setattr(user, key, value)
                await session.commit()

        asyncio.run(run())

    def test_rotas_de_servico_exigem_assinatura(self):
        for path, payload in ((TOKEN_PATH, {"producao_user_id": 1}), (revoke_path(1), {"motivo": "senha_alterada"})):
            self.assertEqual(self.client.post(path, json=payload).status_code, 401)

    def test_token_usuario_inexistente_404(self):
        response = self._service_post(TOKEN_PATH, {"producao_user_id": 999})
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (404, "USER_NOT_FOUND"))

    def test_token_inativo_403(self):
        self._set_admin(active=False)
        response = self._service_post(TOKEN_PATH, {"producao_user_id": 1})
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (403, "ACCOUNT_INACTIVE"))

    def test_token_sem_autenticacao_configurada_503(self):
        with patch.dict(os.environ, {"SECRET_KEY": "curta"}):
            get_settings.cache_clear()
            response = self._service_post(TOKEN_PATH, {"producao_user_id": 1})
        get_settings.cache_clear()
        self.assertEqual(response.status_code, 503)

    def test_token_ok_abre_auth_me_sem_sessao_e_com_troca_obrigatoria_pendente(self):
        self._set_admin(password_must_change=True)
        response = self._service_post(TOKEN_PATH, {"producao_user_id": 1})
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual((body["expires_in"], body["user"]["id"]), (300, 1))
        headers = {"Authorization": f"Bearer {body['access_token']}"}
        self.assertEqual(self._me(headers).status_code, 200)
        self.assertEqual(self.client.get("/api/v1/users", headers=headers).status_code, 200)
        self.assertEqual(self._rows(select(AuthSession.id)), [])
        self._set_admin(active=False)
        self.assertEqual(self._me(headers).status_code, 401)

    def _proxied_service_headers(self):
        token, _ = create_service_token(1)
        return {"Authorization": f"Bearer {token}", "cf-ray": "abc"}

    def test_token_de_servico_nao_registra_instalacao_na_politica_de_versao(self):
        def check(headers, installation_id):
            response = self.client.get(
                "/api/v1/system/compatibility",
                params={"desktop_version": "2.10.0", "installation_id": installation_id},
                headers=headers,
            )
            self.assertEqual(response.status_code, 200, response.text)
            return self._rows(select(ClientInstallation.installation_id).where(ClientInstallation.installation_id == installation_id))

        suffix = str(time.time_ns())  # a tabela nao entra na limpeza entre testes
        session_headers, _ = self._session()
        # caso positivo: sem ele a lista vazia passaria com o registro quebrado
        self.assertEqual(check(session_headers, f"sessao-{suffix}"), [f"sessao-{suffix}"])
        self.assertEqual(check(self._proxied_service_headers(), f"servico-{suffix}"), [])

    def test_token_de_servico_nao_baixa_atualizacao_do_desktop(self):
        response = self.client.get("/api/v1/updates/desktop/2.10.2/manifest", headers=self._proxied_service_headers())
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (401, "TOKEN_INVALID"))

    def test_revogar_encerra_sessoes_agente_de_avisos_e_registra_evento(self):
        headers, body = self._session()

        async def register():
            async with get_sessionmaker()() as session:
                user = await session.get(User, 1)
                payload = NotifierDeviceRegisterPayload(installation_id="inst-0001-aaaa", os_user="heriq", device_name="PC-01")
                await device_service.register_device(session, user, payload)

        asyncio.run(register())
        response = self._revoke(motivo="senha_alterada")
        self.assertEqual((response.status_code, response.json()), (200, {"revoked": True}))
        self.assertEqual(self._rows(select(AuthSession.id).where(AuthSession.revoked_at.is_(None))), [])
        self.assertEqual(self._rows(select(NotificationDevice.revoke_reason)), ["almox_senha_alterada"])
        events = self._rows(select(SecurityEvent).where(SecurityEvent.event_type == "SESSIONS_REVOKED_BY_ALMOX"))
        self.assertEqual([(e.target_user_id, e.details) for e in events], [(1, {"motivo": "senha_alterada"})])
        self._assert_revoked(self._me(headers))
        self._assert_revoked(self._refresh(body))
        self.assertEqual(self._rows(select(SecurityEvent.id).where(SecurityEvent.event_type == "TOKEN_REUSE_DETECTED")), [])

    def test_revogar_repetido_e_usuario_inexistente_200(self):
        for user_id in (1, 1, 999):
            self.assertEqual(self._revoke(user_id).json(), {"revoked": True})
        self.assertEqual(self._revoke(motivo="qualquer").status_code, 422)

    def test_refresh_e_revogacao_simultaneos_nao_deixam_sessao_viva(self):
        async def run():
            await dispose_engine()  # o pool pertence ao laco anterior
            factory = get_sessionmaker()
            try:
                for _ in range(20):
                    async with factory() as login:
                        tokens = await auth_service.login(login, "admin", "Senha forte de teste 123")
                    async with factory() as renewing, factory() as revoking:
                        results = await asyncio.gather(
                            auth_service.refresh(renewing, tokens.refresh_token),
                            almox_service.revogar_sessoes(revoking, 1, "usuario_desativado"),
                            return_exceptions=True,
                        )
                    self.assertIsNone(results[1])
                    if isinstance(results[0], Exception):
                        self.assertIsInstance(results[0], ApiError)
                    async with factory() as watching:
                        alive = (await watching.execute(select(AuthSession.id).where(AuthSession.revoked_at.is_(None)))).all()
                    self.assertEqual(alive, [])
            finally:
                await dispose_engine()

        asyncio.run(run())

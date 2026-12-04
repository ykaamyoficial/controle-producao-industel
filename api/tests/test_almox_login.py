"""Login da producao conferido no Almox+ (fusao, F2-T11, ALMOX_LOGIN_ENABLED).

A primeira classe roda sem banco (servidor local no lugar do Almox+); a segunda exige o PostgreSQL de teste
e troca ``conferir_credenciais`` por um falso.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import unittest
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import AsyncMock, patch

from sqlalchemy import select

from api.app.core import error_codes
from api.app.core.config import get_settings
from api.app.core.exceptions import ApiError
from api.app.database.session import get_sessionmaker
from api.app.modules.almox_integration import login_client
from api.app.modules.almox_integration import service as almox_service
from api.app.modules.almox_integration.signing import verify_service
from api.app.modules.auth import ip_rate_limit
from api.app.modules.auth.models import AuthSession, SecurityEvent, User
from api.app.modules.auth.tokens import utcnow
from api.tests import test_auth_integration as auth_base


SEGREDO = "segredo-de-servico-de-teste-com-mais-de-32"
SENHA = "senha-do-almox-que-nao-pode-vazar"
SENHA_LOCAL = "Senha forte de teste 123"
CAMINHO = "/api/v1/integracoes/producao/credenciais"


def _settings_env(test: unittest.TestCase, **values: str) -> None:
    env = patch.dict(os.environ, values)
    env.start()
    test.addCleanup(get_settings.cache_clear)
    test.addCleanup(env.stop)
    get_settings.cache_clear()


class LoginClientTests(unittest.TestCase):
    def setUp(self):
        self.reply = (200, {"resultado": "OK", "bloqueado_ate": None})
        self.requests = []
        self.hold = threading.Event()
        self.delay = 0.0
        # o fileConfig do Alembic (outros testes) desliga os loggers ja criados
        enabled = patch.object(logging.getLogger("api.almox"), "disabled", False)
        enabled.start()
        self.addCleanup(enabled.stop)
        test = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                test.requests.append((self.path, dict(self.headers), body))
                if test.delay:
                    test.hold.wait(test.delay)
                status, payload = test.reply
                raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                try:
                    self.send_response(status)
                    if status in (302, 307):
                        self.send_header("Location", "/outro-lugar")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                except OSError:
                    pass  # o cliente desistiu (timeout)

            def do_GET(self):
                test.requests.append((self.path, dict(self.headers), b""))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"resultado":"OK","bloqueado_ate":null}')

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.hold.set)
        # proxy de ambiente apontando para o nada: a senha nunca pode passar por ele
        _settings_env(
            self,
            ALMOX_INTERNAL_BASE_URL=f"http://127.0.0.1:{self.server.server_port}/",
            ALMOX_SERVICE_SECRET=SEGREDO,
            HTTP_PROXY="http://127.0.0.1:1",
            http_proxy="http://127.0.0.1:1",
        )

    def _check(self):
        return asyncio.run(login_client.conferir_credenciais(7, SENHA, request_id="req-1"))

    def _assert_unavailable(self, case):
        with self.subTest(case), self.assertLogs("api.almox", level="DEBUG") as logs:
            with self.assertRaises(ApiError) as raised:
                self._check()
            self.assertEqual((raised.exception.code, raised.exception.status_code), ("AUTH_SERVICE_UNAVAILABLE", 503))
            for secret in (SENHA, SEGREDO, "sha256="):
                self.assertNotIn(secret, "\n".join(logs.output) + raised.exception.message)

    def test_assina_e_le_o_resultado(self):
        self.assertEqual(self._check(), login_client.CredenciaisResultado("OK", None))
        path, headers, body = self.requests[0]
        headers = {k.lower(): v for k, v in headers.items()}
        self.assertEqual(path, CAMINHO)
        self.assertEqual(json.loads(body), {"producao_user_id": 7, "password": SENHA})
        self.assertTrue(verify_service([SEGREDO], "POST", path, headers["x-timestamp"], headers["x-signature"], body))
        self.assertEqual(headers["x-request-id"], "req-1")
        self.assertEqual(headers["user-agent"], "Industel-Integracao/1.0 (controle-producao)")

        self.reply = (200, {"resultado": "BLOQUEADA", "bloqueado_ate": "2026-12-04T10:00:00+00:00"})
        blocked = self._check()
        self.assertEqual((blocked.resultado, blocked.bloqueado_ate.hour), ("BLOQUEADA", 10))

    def test_401_500_corpo_invalido_resultado_desconhecido_timeout_e_sem_configuracao_viram_503(self):
        ok = {"resultado": "OK", "bloqueado_ate": None}
        for reply in (
            (401, {}),
            (500, {}),
            (201, ok),
            (302, {}),
            (307, {}),
            (200, b"<html>"),
            (200, []),
            (200, {}),
            (200, {"resultado": "TALVEZ"}),
            (200, {"resultado": ["OK"]}),
            (200, {"resultado": "BLOQUEADA", "bloqueado_ate": "ontem"}),
        ):
            self.reply = reply
            self._assert_unavailable(reply)
        self.assertNotIn("/outro-lugar", [path for path, _, _ in self.requests])

        self.reply, self.delay = (200, ok), 5.0
        with patch.object(login_client, "TIMEOUT_SECONDS", 0.2):
            self._assert_unavailable("timeout")
        self.delay = 0.0
        self.hold.set()

        for name, value in (
            ("ALMOX_INTERNAL_BASE_URL", ""),
            ("ALMOX_INTERNAL_BASE_URL", "file:///tmp/x"),
            ("ALMOX_INTERNAL_BASE_URL", "http://127.0.0.1:1"),
            ("ALMOX_SERVICE_SECRET", ""),
        ):
            with patch.dict(os.environ, {name: value}):
                get_settings.cache_clear()
                self._assert_unavailable(f"{name}={'<vazio>' if not value else value}")
            get_settings.cache_clear()

    def test_senha_nao_aparece_no_log(self):
        self.reply = (500, {"detail": SENHA})
        self._assert_unavailable("eco da senha no corpo")


# Mesmo banco, limpeza e atalhos de test_auth_integration, sem rodar os testes dela de novo.
_AuthHarness = type(
    "_AuthHarness",
    (unittest.TestCase,),
    {k: v for k, v in vars(auth_base.AuthIntegrationTests).items() if not k.startswith(("test_", "__d", "__w"))},
)


class AlmoxLoginIntegrationTests(_AuthHarness):
    @classmethod
    def setUpClass(cls):
        auth_base.AuthIntegrationTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        auth_base.AuthIntegrationTests.tearDownClass.__func__(cls)

    def setUp(self):
        _AuthHarness.__dict__["setUp"](self)
        ip_rate_limit.reset()
        self.addCleanup(ip_rate_limit.reset)
        _settings_env(
            self,
            ALMOX_LOGIN_ENABLED="true",
            ALMOX_INTERNAL_BASE_URL="http://almox-backend:8000",
            ALMOX_SERVICE_SECRET=SEGREDO,
            LOGIN_IP_MAX_FAILURES="20",
        )
        patcher = patch("api.app.modules.auth.service.login_client.conferir_credenciais", new_callable=AsyncMock)
        self.almox = patcher.start()
        self.addCleanup(patcher.stop)
        self._answer("OK")

    def _answer(self, resultado: str):
        self.almox.side_effect = None
        self.almox.return_value = login_client.CredenciaisResultado(resultado, None)

    def _flag(self, enabled: bool):
        os.environ["ALMOX_LOGIN_ENABLED"] = "true" if enabled else "false"
        get_settings.cache_clear()

    def _rows(self, statement):
        async def run():
            async with get_sessionmaker()() as session:
                return (await session.execute(statement)).scalars().all()

        return asyncio.run(run())

    def _admin(self) -> User:
        return self._rows(select(User).where(User.id == 1))[0]

    def _set_admin(self, **values):
        async def run():
            async with get_sessionmaker()() as session:
                user = await session.get(User, 1)
                for key, value in values.items():
                    setattr(user, key, value)
                await session.commit()

        asyncio.run(run())

    def _alive(self):
        return self._rows(select(AuthSession.id).where(AuthSession.revoked_at.is_(None)))

    def _assert_error(self, response, status: int, code: str):
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (status, code))

    def test_flag_desligada_nao_chama_o_almox(self):
        self._flag(False)
        self.assertEqual(self._login().status_code, 200)
        self.almox.assert_not_awaited()

    def test_ok_emite_sessao_mesmo_com_hash_local_diferente(self):
        self._set_admin(failed_login_attempts=1, locked_until=utcnow() + timedelta(minutes=5))
        response = self._login(password=SENHA)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(self._alive()), 1)
        self.assertEqual(self.almox.await_args.args, (1, SENHA))
        headers = {"Authorization": f"Bearer {response.json()['access_token']}"}
        self.assertEqual(self._me(headers).status_code, 200)

    def test_invalida_inativo_sem_vinculo_dao_mensagem_generica(self):
        locked_until = utcnow() + timedelta(minutes=5)
        self._set_admin(failed_login_attempts=1, locked_until=locked_until)
        messages = set()
        for resultado in ("INVALIDA", "INATIVO", "SEM_VINCULO"):
            self._answer(resultado)
            response = self._login()
            self._assert_error(response, 401, "INVALID_CREDENTIALS")
            messages.add(response.json()["error"]["message"])
        self.assertEqual(len(messages), 1)
        admin = self._admin()
        self.assertEqual((admin.failed_login_attempts, admin.locked_until), (1, locked_until))
        details = self._rows(select(SecurityEvent.details).where(SecurityEvent.event_type == "LOGIN_FAILED").order_by(SecurityEvent.id))
        self.assertEqual([d["reason"] for d in details], ["invalida", "inativo", "sem_vinculo"])
        self.assertEqual(self._alive(), [])

    def test_bloqueada_da_account_locked(self):
        self._answer("BLOQUEADA")
        for _ in range(3):
            self._assert_error(self._login(), 401, "ACCOUNT_LOCKED")
        admin = self._admin()
        self.assertEqual((admin.failed_login_attempts, admin.locked_until), (0, None))
        self.assertEqual(self._alive(), [])

    def test_usuario_inexistente_ou_inativo_local_nao_chama_o_almox(self):
        self._assert_error(self._login(username="ninguem"), 401, "INVALID_CREDENTIALS")
        self._set_admin(active=False)
        self._assert_error(self._login(), 401, "INVALID_CREDENTIALS")
        self.almox.assert_not_awaited()

    def test_ca5_almox_fora_sessao_continua(self):
        body = self._login().json()
        headers = {"Authorization": f"Bearer {body['access_token']}"}
        self.almox.side_effect = ApiError(error_codes.AUTH_SERVICE_UNAVAILABLE, "indisponivel", status_code=503)
        self.assertEqual(self._me(headers).status_code, 200)
        refreshed = self._refresh(body)
        self.assertEqual(refreshed.status_code, 200)
        before = self._rows(select(AuthSession.id))
        for _ in range(25):  # mais que o limite por IP: 503 nao conta como tentativa
            self._assert_error(self._login(), 503, "AUTH_SERVICE_UNAVAILABLE")
        self.assertEqual(self._rows(select(AuthSession.id)), before)

    def test_revogacao_durante_o_login_nao_deixa_sessao(self):
        async def revoke_then_ok(user_id, password, *, request_id):
            async with get_sessionmaker()() as session:
                await almox_service.revogar_sessoes(session, user_id, "usuario_desativado")
            return login_client.CredenciaisResultado("OK", None)

        self.almox.side_effect = revoke_then_ok
        self._assert_error(self._login(), 401, "INVALID_CREDENTIALS")
        self.assertEqual(self._alive(), [])
        # revogacao anterior ao pedido nao impede o login seguinte
        self._answer("OK")
        self.assertEqual(self._login().status_code, 200)

    def test_desativacao_local_durante_o_login_nao_deixa_sessao(self):
        async def deactivate_then_ok(user_id, password, *, request_id):
            async with get_sessionmaker()() as session:
                (await session.get(User, user_id)).active = False
                await session.commit()
            return login_client.CredenciaisResultado("OK", None)

        self.almox.side_effect = deactivate_then_ok
        self._assert_error(self._login(), 401, "INVALID_CREDENTIALS")
        self.assertEqual(self._alive(), [])

    def test_trocar_e_redefinir_senha_dao_409(self):
        headers = {"Authorization": f"Bearer {self._login().json()['access_token']}"}
        old_hash = self._admin().password_hash
        new = "Outra senha de teste 456"
        changed = self.client.post("/api/v1/users/me/change-password", json={"current_password": SENHA_LOCAL, "new_password": new, "confirm_password": new}, headers=headers)
        reset = self.client.post("/api/v1/users/1/reset-password", json={"password": new, "revoke_sessions": True}, headers=headers)
        for response in (changed, reset):
            self._assert_error(response, 409, "PASSWORD_MANAGED_BY_ALMOX")
        self.assertEqual(self._admin().password_hash, old_hash)
        self.assertEqual(len(self._alive()), 1)

    def test_troca_obrigatoria_nao_trava_com_a_flag(self):
        self._set_admin(password_must_change=True)
        login = self._login()
        self.assertFalse(login.json()["user"]["password_must_change"])
        token = login.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        self.assertEqual(self.client.get("/api/v1/users", headers=headers).status_code, 200)
        with self.client.websocket_connect("/api/v1/sync/ws", headers=headers) as socket:
            self.assertEqual(socket.receive_json()["type"], "sync.head")

    def test_login_aceito_regrava_o_hash_local(self):
        _settings_env(self, PASSWORD_MIN_LENGTH="10")
        curta = "oito-chr"
        self.assertEqual(self._login(password=curta).status_code, 200)
        rehashed = self._admin().password_hash
        self.assertEqual(self._login(password=curta).status_code, 200)
        self.assertEqual(self._admin().password_hash, rehashed)  # so regrava quando o hash nao confere
        self._flag(False)
        self.assertEqual(self._login(password=curta).status_code, 200)

    def test_desligar_a_flag_volta_ao_login_local(self):
        self._answer("INVALIDA")
        self._assert_error(self._login(), 401, "INVALID_CREDENTIALS")
        self._flag(False)
        self.assertEqual(self._login().status_code, 200)
        self._assert_error(self._login(password="errada"), 401, "INVALID_CREDENTIALS")
        self.assertEqual(self.almox.await_count, 1)

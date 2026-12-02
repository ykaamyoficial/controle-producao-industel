from __future__ import annotations

import asyncio
import os
import unittest
from pathlib import Path
from urllib.parse import urlparse

from alembic import command
from alembic.config import Config
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from starlette.websockets import WebSocketDisconnect

from api.app.core.config import get_settings
from api.app.core.exceptions import ApiError
from api.app.database.session import dispose_engine, get_engine, get_sessionmaker
from api.app.main import create_app
from api.app.modules.auth import service as auth_service
from api.app.modules.auth.models import AuthSession, Permission, Role, User
from api.app.modules.auth.permissions import ADMIN_PERMISSION_CODES
from api.app.modules.auth.security import hash_password
from api.app.modules.auth.tokens import decode_access_token, utcnow
from api.app.modules.notifications import device_service
from api.app.modules.notifications.models import NotificationDevice
from api.app.modules.notifications.schemas import NotifierDeviceRegisterPayload
from api.app.modules.system import service as system_service
from api.app.modules.users import service as users_service


ROOT = Path(__file__).resolve().parents[2]
API_DIR = ROOT / "api"
TEST_DATABASE_URL = os.environ.get("POSTGRES_TEST_DATABASE_URL", "")


def _database_name(url: str) -> str:
    parsed = urlparse(url.replace("postgresql+asyncpg://", "postgresql://", 1))
    return parsed.path.lstrip("/")


def _integration_enabled() -> bool:
    return (
        bool(TEST_DATABASE_URL)
        and os.environ.get("APP_ENV") == "test"
        and TEST_DATABASE_URL.startswith("postgresql+asyncpg://")
        and "test" in _database_name(TEST_DATABASE_URL).lower()
    )


def _alembic_config() -> Config:
    config = Config(str(API_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(API_DIR / "alembic"))
    return config


@unittest.skipUnless(_integration_enabled(), "PostgreSQL integration tests require APP_ENV=test and POSTGRES_TEST_DATABASE_URL.")
class AuthIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.previous = {
            "DATABASE_URL": os.environ.get("DATABASE_URL"),
            "APP_ENV": os.environ.get("APP_ENV"),
            "SECRET_KEY": os.environ.get("SECRET_KEY"),
            "LOGIN_MAX_FAILED_ATTEMPTS": os.environ.get("LOGIN_MAX_FAILED_ATTEMPTS"),
            "LOGIN_LOCK_MINUTES": os.environ.get("LOGIN_LOCK_MINUTES"),
        }
        os.environ["APP_ENV"] = "test"
        os.environ["DATABASE_URL"] = TEST_DATABASE_URL
        os.environ["SECRET_KEY"] = os.environ.get("SECRET_KEY") or "auth-integration-secret-key-more-than-32-chars"
        os.environ["LOGIN_MAX_FAILED_ATTEMPTS"] = "2"
        os.environ["LOGIN_LOCK_MINUTES"] = "15"
        get_settings.cache_clear()
        get_engine.cache_clear()
        command.downgrade(_alembic_config(), "base")
        command.upgrade(_alembic_config(), "head")

    @classmethod
    def tearDownClass(cls):
        command.upgrade(_alembic_config(), "head")
        asyncio.run(dispose_engine())
        for key, value in cls.previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        get_settings.cache_clear()
        get_engine.cache_clear()

    def setUp(self):
        asyncio.run(self._clean_and_seed_admin())
        self.client = TestClient(create_app())

    async def _clean_and_seed_admin(self):
        engine = get_engine()
        async with engine.begin() as conn:
            await conn.execute(text("TRUNCATE TABLE security_events, auth_sessions, proposal_events, proposal_items, proposals, sync_runs, role_permissions, user_roles, users, roles RESTART IDENTITY CASCADE"))
        session_factory = get_sessionmaker()
        async with session_factory() as session:
            permissions = (await session.execute(select(Permission).where(Permission.code.in_(ADMIN_PERMISSION_CODES)))).scalars().all()
            role = Role(code="admin", name="Administrador", description="Admin", active=True, system_role=True)
            role.permissions.extend(permissions)
            user = User(
                username="admin",
                display_name="Administrador",
                password_hash=hash_password("Senha forte de teste 123"),
                active=True,
                is_superuser=True,
                password_changed_at=utcnow(),
            )
            user.roles.append(role)
            session.add(user)
            await session.commit()

    def _login(self, username: str = "admin", password: str = "Senha forte de teste 123"):
        return self.client.post("/api/v1/auth/login", json={"username": username, "password": password})

    def test_login_me_refresh_reuse_logout_flow(self):
        login = self._login()
        self.assertEqual(login.status_code, 200)
        body = login.json()
        self.assertNotIn("password_hash", str(body))

        headers = {"Authorization": f"Bearer {body['access_token']}"}
        me = self.client.get("/api/v1/auth/me", headers=headers)
        self.assertEqual(me.status_code, 200)
        self.assertEqual(me.json()["username"], "admin")

        refreshed = self.client.post("/api/v1/auth/refresh", json={"refresh_token": body["refresh_token"]})
        self.assertEqual(refreshed.status_code, 200)
        reused = self.client.post("/api/v1/auth/refresh", json={"refresh_token": body["refresh_token"]})
        self.assertEqual(reused.status_code, 401)

        # reuso revoga a familia inteira: o access renovado morre junto
        renewed = {"Authorization": f"Bearer {refreshed.json()['access_token']}"}
        self._assert_revoked(self.client.get("/api/v1/auth/me", headers=renewed))
        logout = self.client.post("/api/v1/auth/logout", json={"refresh_token": refreshed.json()["refresh_token"]}, headers=renewed)
        self._assert_revoked(logout)

    def _session(self):
        body = self._login().json()
        return {"Authorization": f"Bearer {body['access_token']}"}, body

    def _me(self, headers):
        return self.client.get("/api/v1/auth/me", headers=headers)

    def _refresh(self, body):
        return self.client.post("/api/v1/auth/refresh", json={"refresh_token": body["refresh_token"]})

    def _logout(self, headers, payload):
        response = self.client.post("/api/v1/auth/logout", json=payload, headers=headers)
        self.assertEqual(response.status_code, 204)

    def _assert_revoked(self, response):
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["error"]["code"], "TOKEN_REVOKED")

    def test_logout_invalidates_access_token(self):
        headers, body = self._session()
        self._logout(headers, {"refresh_token": body["refresh_token"]})
        self._assert_revoked(self._me(headers))
        self.assertEqual(self._refresh(body).status_code, 401)

    def test_logout_without_refresh_token_revokes_session_by_sid(self):
        headers, body = self._session()
        self._logout(headers, {})
        self._assert_revoked(self._me(headers))
        self.assertEqual(self._refresh(body).status_code, 401)

    def test_refresh_rotation_keeps_previous_access_token(self):
        headers, body = self._session()
        refreshed = self._refresh(body)
        self.assertEqual(refreshed.status_code, 200)
        self.assertEqual(self._me(headers).status_code, 200)
        self.assertEqual(self._me({"Authorization": f"Bearer {refreshed.json()['access_token']}"}).status_code, 200)

    def test_logout_keeps_other_sessions(self):
        headers_a, body_a = self._session()
        headers_b, _ = self._session()
        self._logout(headers_a, {"refresh_token": body_a["refresh_token"]})
        self.assertEqual(self._me(headers_b).status_code, 200)

    def test_logout_all_and_password_reset_revoke_access_tokens(self):
        headers_a, _ = self._session()
        headers_b, _ = self._session()
        self.assertEqual(self.client.post("/api/v1/auth/logout-all", headers=headers_a).status_code, 204)
        self._assert_revoked(self._me(headers_a))
        self._assert_revoked(self._me(headers_b))
        headers_c, _ = self._session()
        reset = self.client.post("/api/v1/users/1/reset-password", json={"password": "Outra senha de teste 456", "revoke_sessions": True}, headers=headers_c)
        self.assertEqual(reset.status_code, 200)
        self._assert_revoked(self._me(headers_c))

    def test_concurrent_refresh_does_not_escape_revocation(self):
        async def logout(session, user, token):
            await auth_service.logout(session, token, user)

        async def logout_all(session, user, token):
            await auth_service.logout_all(session, user)

        async def reset_password(session, user, token):
            await users_service.reset_password(session, user.id, "Outra senha de teste 456", user, True)

        async def race(revoke, token):
            await dispose_engine()  # o pool pertence ao laco anterior
            factory = get_sessionmaker()
            paused, release = asyncio.Event(), asyncio.Event()
            try:
                async with factory() as renewing, factory() as revoking, factory() as watching:
                    user = (await revoking.execute(select(User).where(User.username == "admin"))).scalar_one()
                    commit = renewing.commit

                    async def held_commit():
                        paused.set()
                        await release.wait()
                        await commit()

                    renewing.commit = held_commit
                    renewal = asyncio.create_task(auth_service.refresh(renewing, token))
                    await asyncio.wait_for(paused.wait(), 10)
                    revocation = asyncio.create_task(revoke(revoking, user, token))
                    # so libera o refresh quando a revogacao ja esta parada num lock dele
                    waiting = text("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'")
                    for _ in range(200):
                        blocked = (await watching.execute(waiting)).scalar_one()
                        await watching.rollback()
                        if blocked:
                            break
                        await asyncio.sleep(0.05)
                    release.set()
                    await asyncio.wait_for(asyncio.gather(renewal, revocation), 10)
                    self.assertTrue(blocked, "a revogacao nao chegou a concorrer com o refresh")
                    alive = (await watching.execute(select(AuthSession.id).where(AuthSession.revoked_at.is_(None)))).scalars().all()
                    self.assertEqual(alive, [])
            finally:
                await dispose_engine()

        for revoke in (logout, logout_all, reset_password):
            with self.subTest(revoke=revoke.__name__):
                asyncio.run(self._clean_and_reseed())
                self.client = TestClient(create_app())
                _, body = self._session()
                asyncio.run(race(revoke, body["refresh_token"]))

    def _overlap(self, first, second):
        """`first` segura o commit ate `second` parar num lock dele. Cada um recebe (session, admin)."""

        async def run():
            await dispose_engine()  # o pool pertence ao laco anterior
            factory = get_sessionmaker()
            paused, release = asyncio.Event(), asyncio.Event()
            try:
                async with factory() as holding, factory() as contending, factory() as watching:
                    query = select(User).where(User.username == "admin")
                    holder = (await holding.execute(query)).scalar_one()
                    contender = (await contending.execute(query)).scalar_one()
                    commit = holding.commit

                    async def held_commit():
                        await holding.flush()  # como no meio do commit: as linhas ja estao travadas
                        paused.set()
                        await release.wait()
                        await commit()

                    holding.commit = held_commit
                    one =asyncio.create_task(first(holding, holder))
                    await asyncio.wait_for(paused.wait(), 10)
                    two = asyncio.create_task(second(contending, contender))
                    waiting = text("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'")
                    blocked = 0
                    for _ in range(100):
                        blocked = (await watching.execute(waiting)).scalar_one()
                        await watching.rollback()
                        if blocked or two.done():
                            break
                        await asyncio.sleep(0.05)
                    release.set()
                    results = await asyncio.wait_for(asyncio.gather(one, two, return_exceptions=True), 10)
                    sessions = (await watching.execute(select(AuthSession.id).where(AuthSession.revoked_at.is_(None)))).scalars().all()
                    devices = (await watching.execute(select(NotificationDevice.id).where(NotificationDevice.revoked_at.is_(None)))).scalars().all()
                    return results, bool(blocked), sessions, devices
            finally:
                await dispose_engine()

        return asyncio.run(run())

    def _fresh_session(self):
        asyncio.run(self._clean_and_reseed())
        self.client = TestClient(create_app())
        headers, body = self._session()
        asyncio.run(dispose_engine())
        return headers, body

    def test_concurrent_refresh_of_same_token_keeps_the_family(self):
        _, body = self._fresh_session()

        def renew(session, user):
            return auth_service.refresh(session, body["refresh_token"])

        (winner, loser), blocked, sessions, _ = self._overlap(renew, renew)
        self.assertTrue(blocked)
        self.assertIsInstance(loser, ApiError)
        # 503 e o status que o desktop 2.10.2 trata sem apagar a sessao local
        self.assertEqual((loser.code, loser.status_code), ("REFRESH_IN_PROGRESS", 503))
        self.assertEqual(len(sessions), 1)
        self.client = TestClient(create_app())
        self.assertEqual(self._refresh({"refresh_token": winner.refresh_token}).status_code, 200)

    def test_refresh_overlapping_logout_creates_no_session(self):
        _, body = self._fresh_session()
        (_, renewal), blocked, sessions, _ = self._overlap(
            lambda session, user: auth_service.logout(session, body["refresh_token"], user),
            lambda session, user: auth_service.refresh(session, body["refresh_token"]),
        )
        self.assertTrue(blocked)
        self.assertEqual(getattr(renewal, "status_code", None), 401)
        self.assertEqual(sessions, [])

    def test_login_with_old_password_loses_to_concurrent_reset(self):
        for revoke_sessions in (True, False):
            with self.subTest(revoke_sessions=revoke_sessions):
                asyncio.run(self._clean_and_reseed())
                (reset, login), blocked, sessions, _ = self._overlap(
                    lambda session, user: users_service.reset_password(session, user.id, "Outra senha de teste 456", user, revoke_sessions),
                    lambda session, user: auth_service.login(session, "admin", "Senha forte de teste 123"),
                )
                self.assertTrue(blocked)
                self.assertNotIsInstance(reset, Exception)
                self.assertEqual(getattr(login, "code", None), "INVALID_CREDENTIALS")
                self.assertEqual(sessions, [])

    def test_device_registered_during_revocation_does_not_survive(self):
        _, body = self._fresh_session()
        sid = int(decode_access_token(body["access_token"])["sid"])
        payload = NotifierDeviceRegisterPayload(installation_id="inst-0001-aaaa", os_user="heriq", device_name="PC-01")
        (_, registration), blocked, _, devices = self._overlap(
            lambda session, user: auth_service.logout_all(session, user),
            lambda session, user: device_service.register_device(session, user, payload, session_id=sid),
        )
        self.assertEqual(devices, [])
        self.assertTrue(blocked)
        self.assertEqual(getattr(registration, "code", None), "TOKEN_REVOKED")

    def test_device_registration_over_http(self):
        headers, _ = self._session()
        response = self.client.post("/api/v1/notifications/devices", json={"installation_id": "inst-0001-aaaa", "os_user": "heriq"}, headers=headers)
        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.json()["device_token"])

    async def _clean_and_reseed(self):
        await dispose_engine()
        await self._clean_and_seed_admin()
        await dispose_engine()

    def test_websocket_rejects_revoked_token(self):
        headers, body = self._session()
        self._logout(headers, {"refresh_token": body["refresh_token"]})
        for path in ("/api/v1/chat/ws", "/api/v1/sync/ws"):
            with self.subTest(path=path):
                with self.assertRaises(WebSocketDisconnect) as ctx:
                    with self.client.websocket_connect(path, headers=headers) as socket:
                        socket.receive_text()
                self.assertEqual(ctx.exception.code, 4401)

    def test_system_and_updates_ignore_revoked_token(self):
        headers, body = self._session()
        creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials=body["access_token"])

        async def check():
            await dispose_engine()  # o pool pertence ao laco anterior
            try:
                return await system_service.is_authenticated_bearer(creds)
            finally:
                await dispose_engine()

        # a funcao engole excecoes: sem o caso positivo o assertFalse passaria com ela quebrada
        self.assertTrue(asyncio.run(check()))
        self._logout(headers, {"refresh_token": body["refresh_token"]})
        self.assertFalse(asyncio.run(check()))
        self._assert_revoked(self.client.get("/api/v1/updates/desktop/2.10.2/manifest", headers=headers))

    def _flag_password_change(self, **extra):
        async def mark():
            await dispose_engine()  # o pool pertence ao laco anterior
            async with get_sessionmaker()() as session:
                user = (await session.execute(select(User).where(User.username == "admin"))).scalar_one()
                user.password_must_change = True
                for key, value in extra.items():
                    setattr(user, key, value)
                await session.commit()
            await dispose_engine()

        asyncio.run(mark())

    def test_must_change_password_blocks_business_routes(self):
        self._flag_password_change()
        login = self._login()
        self.assertTrue(login.json()["user"]["password_must_change"])
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        for path in ("/api/v1/proposals", "/api/v1/users", "/api/v1/users/me/avatar"):
            with self.subTest(path=path):
                response = self.client.get(path, headers=headers)
                self.assertEqual(response.status_code, 403)
                self.assertEqual(response.json()["error"]["code"], "PASSWORD_CHANGE_REQUIRED")

    def test_must_change_password_keeps_free_routes(self):
        self._flag_password_change()
        headers, body = self._session()
        self.assertEqual(self._me(headers).status_code, 200)
        self.assertEqual(self.client.get("/api/v1/users/me", headers=headers).status_code, 200)
        patched = self.client.patch("/api/v1/users/me", json={"display_name": "Admin"}, headers=headers)
        self.assertEqual(patched.status_code, 200)
        self.assertEqual(self._refresh(body).status_code, 200)
        self._logout(headers, {})

    def test_change_password_unblocks_same_token(self):
        self._flag_password_change()
        headers, _ = self._session()
        new = "Outra senha de teste 456"
        changed = self.client.post(
            "/api/v1/users/me/change-password",
            json={"current_password": "Senha forte de teste 123", "new_password": new, "confirm_password": new},
            headers=headers,
        )
        self.assertEqual(changed.status_code, 200)
        self.assertFalse(changed.json()["password_must_change"])
        self.assertEqual(self.client.get("/api/v1/proposals", headers=headers).status_code, 200)

    def test_must_change_password_rejects_websocket(self):
        self._flag_password_change()
        headers, _ = self._session()
        for path in ("/api/v1/chat/ws", "/api/v1/sync/ws"):
            with self.subTest(path=path):
                with self.assertRaises(WebSocketDisconnect) as ctx:
                    with self.client.websocket_connect(path, headers=headers) as socket:
                        socket.receive_text()
                self.assertEqual(ctx.exception.code, 4401)

    def test_inactive_flagged_user_still_gets_account_inactive(self):
        headers, _ = self._session()
        self._flag_password_change(active=False)
        response = self.client.get("/api/v1/proposals", headers=headers)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["error"]["code"], "ACCOUNT_INACTIVE")

    def test_failed_login_locks_account(self):
        first = self._login(password="errada")
        second = self._login(password="errada")
        third = self._login()
        self.assertEqual(first.status_code, 401)
        self.assertEqual(second.status_code, 401)
        self.assertEqual(third.status_code, 401)
        self.assertEqual(third.json()["error"]["code"], "ACCOUNT_LOCKED")

    def test_admin_can_create_user_and_rbac_blocks_plain_user(self):
        admin_token = self._login().json()["access_token"]
        headers = {"Authorization": f"Bearer {admin_token}"}
        created = self.client.post(
            "/api/v1/users",
            json={
                "username": "operador",
                "display_name": "Operador",
                "password": "Senha do operador 123",
                "permission_codes": ["proposals.view"],
            },
            headers=headers,
        )
        self.assertEqual(created.status_code, 201)

        user_token = self.client.post("/api/v1/auth/login", json={"username": "operador", "password": "Senha do operador 123"}).json()["access_token"]
        denied = self.client.get("/api/v1/users", headers={"Authorization": f"Bearer {user_token}"})
        self.assertEqual(denied.status_code, 403)

    def test_roles_permissions_and_security_events_are_protected(self):
        no_token = self.client.get("/api/v1/roles")
        self.assertEqual(no_token.status_code, 401)

        admin_token = self._login().json()["access_token"]
        headers = {"Authorization": f"Bearer {admin_token}"}
        roles = self.client.get("/api/v1/roles", headers=headers)
        permissions = self.client.get("/api/v1/permissions", headers=headers)
        events = self.client.get("/api/v1/security-events", headers=headers)
        self.assertEqual(roles.status_code, 200)
        self.assertEqual(permissions.status_code, 200)
        self.assertEqual(events.status_code, 200)
        self.assertGreaterEqual(events.json()["total"], 1)

    def test_last_admin_cannot_be_deactivated(self):
        token = self._login().json()["access_token"]
        response = self.client.post("/api/v1/users/1/deactivate", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["code"], "LAST_ADMIN_PROTECTION")


if __name__ == "__main__":
    unittest.main()

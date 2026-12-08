"""Avisos pelo navegador (F4d-T19): canal no catch-up e silencio no horario de Brasilia.

Mesmas exigencias de banco e mesma massa de usuarios de test_chat_integration."""

from __future__ import annotations

import asyncio
import unittest
from datetime import datetime, time, timezone
from unittest import mock

from sqlalchemy import select

from api.app.database.session import get_sessionmaker
from api.app.modules.auth.models import Permission, Role, User
from api.app.modules.auth.permissions import NOTIFICATIONS_VIEW
from api.app.modules.notifications import service
from api.app.modules.notifications.models import NotificationDelivery, NotificationUserSettings
from api.tests import test_chat_integration as base


def _clock_utc(hour: int):
    """Relogio de um conteiner em UTC (a imagem da API nao define fuso)."""
    instant = datetime(2026, 1, 15, hour, 0, tzinfo=timezone.utc)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)

    return mock.patch.object(service, "datetime", Clock)


@unittest.skipUnless(base._integration_enabled(), "PostgreSQL integration tests require APP_ENV=test and POSTGRES_TEST_DATABASE_URL.")
class NotificationsWebTests(unittest.TestCase):
    # Reaproveita o preparo sem herdar (herdar rodaria de novo toda a suite de integracao).
    setUpClass = base.ChatIntegrationTests.__dict__["setUpClass"]
    tearDownClass = base.ChatIntegrationTests.__dict__["tearDownClass"]
    _seed_users = base.ChatIntegrationTests._seed_users
    _headers = base.ChatIntegrationTests._headers
    _user_id = base.ChatIntegrationTests._user_id

    def setUp(self):
        base.ChatIntegrationTests.setUp(self)
        self._db(self._grant_view)

    async def _grant_view(self, session):
        permission = (await session.execute(select(Permission).where(Permission.code == NOTIFICATIONS_VIEW))).scalar_one()
        role = Role(code="avisos", name="Avisos", active=True, system_role=False)
        role.permissions.append(permission)
        joao = (await session.execute(select(User).where(User.username == "joao"))).scalar_one()
        joao.roles.append(role)

    def _db(self, work):
        async def _run():
            async with get_sessionmaker()() as session:
                result = await work(session)
                await session.commit()
                return result

        return asyncio.run(_run())

    def _emit(self, title: str, severity: str | None = None) -> None:
        user_id = self._user_id("joao")
        self._db(
            lambda s: service.emit(s, user_ids=[user_id], category="PROPOSTA_STATUS", title=title, severity=severity, dedup_key=title)
        )

    def _quiet(self, start: time, end: time) -> None:
        user_id = self._user_id("joao")

        async def _save(session):
            await session.merge(NotificationUserSettings(user_id=user_id, quiet_start=start, quiet_end=end, quiet_channels=["tray"]))

        self._db(_save)

    def _tray_status(self) -> str:
        query = select(NotificationDelivery.status).where(NotificationDelivery.channel == "tray").order_by(NotificationDelivery.id.desc())
        return self._db(lambda s: s.scalar(query.limit(1)))

    def _titles(self, query: str = "") -> list[str]:
        response = self.client.get(f"/api/v1/notifications/catch-up?since_id=0{query}", headers=self._headers("joao"))
        self.assertEqual(response.status_code, 200, response.text)
        return [item["title"] for item in response.json()["items"]]

    def _mute_browser(self) -> None:
        self._emit("visivel")
        response = self.client.put(
            "/api/v1/notifications/preferences",
            json={"items": [{"category": "PROPOSTA_STATUS", "channel_in_app": True, "channel_tray": False,
                             "channel_email": False, "min_severity_email": "alta"}]},
            headers=self._headers("joao"),
        )
        self.assertEqual(response.status_code, 200, response.text)
        self._emit("suprimido")

    def test_catch_up_tray_omite_suprimidos(self):
        self._mute_browser()
        self.assertEqual(self._titles("&channel=tray"), ["visivel"])

    def test_catch_up_sem_channel_igual_hoje(self):
        self._mute_browser()
        self.assertEqual(self._titles(), ["visivel", "suprimido"])

    def test_catch_up_recusa_canal_desconhecido(self):
        response = self.client.get("/api/v1/notifications/catch-up?channel=email", headers=self._headers("joao"))
        self.assertEqual(response.status_code, 422, response.text)

    def test_silencio_usa_horario_de_brasilia(self):
        self._quiet(time(21, 0), time(23, 0))
        with _clock_utc(1):  # 22:00 em Brasilia
            self._emit("a noite")
        self.assertEqual(self._tray_status(), "agrupado_digest")

    def test_silencio_cruzando_a_meia_noite(self):
        self._quiet(time(22, 0), time(6, 0))
        # hora UTC -> hora de Brasilia: 2->23, 8->05, 9->06 (fim), 0->21
        for hour, expected in ((2, "agrupado_digest"), (8, "agrupado_digest"), (9, "enviado"), (0, "enviado")):
            with self.subTest(utc=hour), _clock_utc(hour):
                self._emit(f"h{hour}")
                self.assertEqual(self._tray_status(), expected)

    def test_critica_fura_o_silencio(self):
        self._quiet(time(22, 0), time(6, 0))
        with _clock_utc(2):
            self._emit("urgente", severity="critica")
        self.assertEqual(self._tray_status(), "enviado")

    def test_sem_notifications_view_403(self):
        headers = self._headers("patricia")
        for method, path, body in (
            ("GET", "", None),
            ("GET", "/unread-summary", None),
            ("GET", "/catch-up?channel=tray", None),
            ("GET", "/preferences", None),
            ("GET", "/settings", None),
            ("PUT", "/preferences", {"items": []}),
            ("PUT", "/settings", {}),
            ("POST", "/mark-all-read", None),
            ("POST", "/1/read", None),
        ):
            with self.subTest(method=method, path=path):
                response = self.client.request(method, f"/api/v1/notifications{path}", json=body, headers=headers)
                self.assertEqual(response.status_code, 403, response.text)


if __name__ == "__main__":
    unittest.main()

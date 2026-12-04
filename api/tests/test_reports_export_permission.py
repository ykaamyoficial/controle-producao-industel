"""Permissao reports.export: catalogo e concessao pela migration (F4a-T1)."""

from __future__ import annotations

import asyncio
import os
import unittest

from alembic import command
from sqlalchemy import select, text

from api.app.core.config import get_settings
from api.app.database.session import dispose_engine, get_engine, get_sessionmaker
from api.app.modules.auth.acoes import ACTIONS
from api.app.modules.auth.bootstrap import sync_official_permissions
from api.app.modules.auth.models import Permission, Role
from api.app.modules.auth.permissions import OFFICIAL_PERMISSIONS
from api.tests._warehouse_support import WarehouseApiTestCase
from api.tests.test_permission_catalog_sync import TEST_DATABASE_URL, _alembic_config, _integration_enabled

REVISAO_ANTERIOR = "20261123_0048"
VEEM = ("proposals.view", "proposal_items.view", "production.view", "galvanization.view", "expedition.view", "fiscal.view", "logistics.view")


class ReportsExportCatalogTests(unittest.TestCase):
    def test_catalogo_tem_reports_export(self):
        self.assertIn(("reports.export", "Exportar listas e relatorios", "reports"), OFFICIAL_PERMISSIONS)
        self.assertEqual([a.key for a in ACTIONS if "reports.export" in a.codes], ["reports.exportar"])


@unittest.skipUnless(_integration_enabled(), "PostgreSQL integration tests require APP_ENV=test and POSTGRES_TEST_DATABASE_URL.")
class ReportsExportMigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.previous = {key: os.environ.get(key) for key in ("DATABASE_URL", "APP_ENV", "SECRET_KEY")}
        os.environ["APP_ENV"] = "test"
        os.environ["DATABASE_URL"] = TEST_DATABASE_URL
        os.environ["SECRET_KEY"] = os.environ.get("SECRET_KEY") or "reports-export-secret-key-more-than-32-chars"
        get_settings.cache_clear()
        get_engine.cache_clear()
        command.downgrade(_alembic_config(), "base")
        command.upgrade(_alembic_config(), "head")

    @classmethod
    def tearDownClass(cls):
        asyncio.run(cls._limpar())
        command.upgrade(_alembic_config(), "head")
        asyncio.run(dispose_engine())
        for key, value in cls.previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        get_settings.cache_clear()
        get_engine.cache_clear()

    @staticmethod
    async def _limpar():
        async with get_engine().begin() as conn:
            await conn.execute(text("TRUNCATE TABLE role_permissions, user_roles, users, roles, permissions RESTART IDENTITY CASCADE"))

    async def _perfis(self, perfis):
        async with get_sessionmaker()() as session:
            for code, permission_code in perfis.items():
                permission = (await session.execute(select(Permission).where(Permission.code == permission_code))).scalar_one()
                role = Role(code=code, name=code, active=True, system_role=False)
                role.permissions.append(permission)
                session.add(role)
            await session.commit()

    def _codigos_do_perfil(self, role_code):
        async def go():
            async with get_sessionmaker()() as session:
                role = (await session.execute(select(Role).where(Role.code == role_code))).scalar_one()
                return {permission.code for permission in role.permissions}

        return asyncio.run(go())

    def test_migration_concede_so_a_quem_ja_via(self):
        command.downgrade(_alembic_config(), REVISAO_ANTERIOR)
        asyncio.run(self._limpar())
        asyncio.run(sync_official_permissions())
        perfis = {f"ve_{code}": code for code in VEEM}
        perfis |= {"desktop_user_7": "fiscal.view", "nao_ve": "chat.view"}
        asyncio.run(self._perfis(perfis))
        # o sync acima ja cria reports.export; a migration precisa funcionar com e sem a linha.
        command.upgrade(_alembic_config(), "head")
        for role_code in perfis:
            if role_code != "nao_ve":
                self.assertIn("reports.export", self._codigos_do_perfil(role_code), role_code)
        self.assertNotIn("reports.export", self._codigos_do_perfil("nao_ve"))


@unittest.skipUnless(_integration_enabled(), "PostgreSQL integration tests require APP_ENV=test and POSTGRES_TEST_DATABASE_URL.")
class ReportsExportManagedRoleTests(WarehouseApiTestCase):
    """O desktop nao conhece reports.export: a API concede nas permissoes individuais."""

    def _codigos(self, response):
        self.assertLess(response.status_code, 300, response.text)
        return set(response.json()["permissions"])

    def _criar(self, username, codes):
        return self._request("POST", "/api/v1/users", json={"username": username, "display_name": username, "password": "Senha forte proposta 123", "permission_codes": codes})

    def test_cada_codigo_de_visualizacao_leva_a_exportacao(self):
        for indice, code in enumerate(VEEM):
            with self.subTest(code=code):
                self.assertEqual(self._codigos(self._criar(f"ve{indice}", [code])), {code, "reports.export"})

    def test_sem_visualizacao_nao_ganha_e_lista_vazia_continua_removendo(self):
        criado = self._criar("chat", ["chat.view"])
        self.assertEqual(self._codigos(criado), {"chat.view"})
        url = f"/api/v1/users/{criado.json()['id']}"
        self.assertEqual(self._codigos(self._request("PATCH", url, json={"permission_codes": ["fiscal.view"]})), {"fiscal.view", "reports.export"})
        # o desktop regrava sem reports.export ao editar a pessoa.
        self.assertIn("reports.export", self._codigos(self._request("PATCH", url, json={"display_name": "Outro", "permission_codes": ["fiscal.view"]})))
        self.assertEqual(self._codigos(self._request("PATCH", url, json={"permission_codes": ["chat.view"]})), {"chat.view"})
        self._request("PATCH", url, json={"permission_codes": ["fiscal.view"]})
        self._seed_user("molde", ["chat.view"])
        usuarios = self._request("GET", "/api/v1/users").json()["items"]
        molde = next(user for user in usuarios if user["username"] == "molde")["roles"][0]["id"]
        self.assertEqual(self._codigos(self._request("PATCH", url, json={"role_ids": [molde], "permission_codes": []})), {"chat.view"})


if __name__ == "__main__":
    unittest.main()

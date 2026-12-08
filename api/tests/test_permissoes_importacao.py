"""Permissoes nomus.read e proposals.import: rotas, migration e permissoes individuais (F4d-T7)."""

from __future__ import annotations

import asyncio
import unittest

from alembic import command
from sqlalchemy import select, text

from api.app.database.session import get_engine, get_sessionmaker
from api.app.modules.auth.acoes import ACTIONS
from api.app.modules.auth.bootstrap import sync_official_permissions
from api.app.modules.auth.models import Permission, Role
from api.app.modules.auth.permissions import OFFICIAL_PERMISSIONS
from api.tests._warehouse_support import WarehouseApiTestCase, _integration_enabled
from api.tests.test_proposals_integration import _alembic_config

CREATE, IMPORT, NOMUS = "proposals.create", "proposals.import", "nomus.read"
NOVAS = {IMPORT, NOMUS}
REVISAO_ANTERIOR = "20261204_0049"
ROTAS = {
    "pdf": ("POST", "/api/v1/proposals/import/pdf", {"files": {"file": ("a.txt", b"x")}}, (CREATE, IMPORT)),
    "status": ("GET", "/api/v1/proposals/import/status", {}, (IMPORT,)),
    "nomus": ("POST", "/api/v1/proposals/import/nomus", {"json": {"identifier": "CP05252"}}, (CREATE, IMPORT, NOMUS)),
    "lote": ("POST", "/api/v1/proposals/import/nomus/batch", {"json": {"identifiers": ["CP05252"]}}, (CREATE, IMPORT, NOMUS)),
}


class AcoesImportacaoTests(unittest.TestCase):
    def test_importar_pdf_exige_cadastrar_e_editar(self):
        acao = next(a for a in ACTIONS if a.key == "proposals.importar_pdf")
        self.assertEqual(acao.requires, ("proposals.editar",))


@unittest.skipUnless(_integration_enabled(), "PostgreSQL integration tests require APP_ENV=test and POSTGRES_TEST_DATABASE_URL.")
class PermissoesImportacaoTests(WarehouseApiTestCase):
    def _sem(self, code):
        todos = [c for c, _name, _module in OFFICIAL_PERMISSIONS if c != code]
        headers = self._seed_user(f"sem-{code}", todos)
        for nome, (method, url, kwargs, exigidos) in ROTAS.items():
            if code in exigidos:
                with self.subTest(rota=nome):
                    self.assertEqual(self._request(method, url, headers=headers, **kwargs).status_code, 403)

    def test_sem_proposals_create_403(self):
        self._sem(CREATE)

    def test_sem_proposals_import_403(self):
        self._sem(IMPORT)

    def test_sem_nomus_read_403(self):
        self._sem(NOMUS)

    def test_so_com_os_codigos_da_rota_passa(self):
        for nome, (method, url, kwargs, exigidos) in ROTAS.items():
            with self.subTest(rota=nome):
                headers = self._seed_user(f"com-{nome}", list(exigidos))
                self.assertNotEqual(self._request(method, url, headers=headers, **kwargs).status_code, 403)

    def test_permissoes_individuais_de_quem_cria_levam_a_importacao(self):
        # o desktop (e o sync legado) regravam a lista inteira sem conhecer os dois codigos.
        criado = self._request("POST", "/api/v1/users", json={"username": "cria", "display_name": "cria", "password": "Senha forte proposta 123", "permission_codes": [CREATE]})
        self.assertEqual(criado.status_code, 201, criado.text)
        self.assertEqual(set(criado.json()["permissions"]), {CREATE} | NOVAS)
        url = f"/api/v1/users/{criado.json()['id']}"
        editado = self._request("PATCH", url, json={"permission_codes": [CREATE]})
        self.assertEqual(set(editado.json()["permissions"]), {CREATE} | NOVAS)
        sem = self._request("PATCH", url, json={"permission_codes": ["chat.view"]})
        self.assertEqual(set(sem.json()["permissions"]), {"chat.view"})

    def test_lista_com_um_dos_dois_nao_recoloca_o_outro(self):
        criado = self._request("POST", "/api/v1/users", json={"username": "um", "display_name": "um", "password": "Senha forte proposta 123", "permission_codes": [CREATE]})
        url = f"/api/v1/users/{criado.json()['id']}"
        for code in sorted(NOVAS):
            with self.subTest(code=code):
                resposta = self._request("PATCH", url, json={"permission_codes": [CREATE, code]})
                self.assertEqual(set(resposta.json()["permissions"]), {CREATE, code})

    def test_migration_concede_a_quem_cria_proposta(self):
        command.downgrade(_alembic_config(), REVISAO_ANTERIOR)
        try:
            asyncio.run(self._preparar())
        finally:
            command.upgrade(_alembic_config(), "head")
        self.assertEqual(self._codigos("cria"), {CREATE} | NOVAS)
        self.assertEqual(self._codigos("desktop_user_7"), {CREATE} | NOVAS)
        self.assertEqual(self._codigos("nao_cria"), {"proposals.view"})
        command.downgrade(_alembic_config(), REVISAO_ANTERIOR)
        try:
            self.assertEqual(self._codigos("cria"), {CREATE})
        finally:
            command.upgrade(_alembic_config(), "head")

    async def _preparar(self):
        async with get_engine().begin() as conn:
            await conn.execute(text("TRUNCATE TABLE role_permissions, user_roles, users, roles, permissions RESTART IDENTITY CASCADE"))
        # o sync cria as duas linhas novas: a migration precisa funcionar com e sem elas.
        await sync_official_permissions()
        async with get_sessionmaker()() as session:
            for role_code, code in {"cria": CREATE, "desktop_user_7": CREATE, "nao_cria": "proposals.view"}.items():
                role = Role(code=role_code, name=role_code, active=True, system_role=False)
                role.permissions.append((await session.execute(select(Permission).where(Permission.code == code))).scalar_one())
                session.add(role)
            await session.commit()

    def _codigos(self, role_code):
        async def go():
            async with get_sessionmaker()() as session:
                role = (await session.execute(select(Role).where(Role.code == role_code))).scalar_one()
                return {permission.code for permission in role.permissions}

        return asyncio.run(go())


if __name__ == "__main__":
    unittest.main()

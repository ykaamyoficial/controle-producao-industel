"""Substituir permissoes de perfil e aceitar lista individual vazia (fusao, F3-T3). Exige o PostgreSQL de teste."""

from __future__ import annotations

import asyncio
import unittest

from sqlalchemy import select

from api.app.database.session import get_sessionmaker
from api.app.modules.auth.models import Permission, Role, SecurityEvent
from api.tests import test_auth_integration as auth_base

SENHA = "Senha forte de teste 123"

# Mesmo banco, limpeza e atalhos de test_auth_integration, sem rodar os testes dela de novo.
_AuthHarness = type(
    "_AuthHarness",
    (unittest.TestCase,),
    {k: v for k, v in vars(auth_base.AuthIntegrationTests).items() if not k.startswith(("test_", "__d", "__w"))},
)


class RolePermissionsReplaceTests(_AuthHarness):
    @classmethod
    def setUpClass(cls):
        auth_base.AuthIntegrationTests.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        auth_base.AuthIntegrationTests.tearDownClass.__func__(cls)

    def setUp(self):
        super().setUp()
        self.admin, _ = self._session()

    def _call(self, method: str, path: str, status: int, headers=None, **kwargs):
        response = self.client.request(method, f"/api/v1{path}", headers=headers or self.admin, **kwargs)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def _perfil(self, code: str, *codes: str) -> int:
        role = self._call("POST", "/roles", 201, json={"code": code, "name": code})
        if codes:
            self._put(role["id"], list(codes), 200)
        return role["id"]

    def _put(self, role_id: int, codes: list[str], status: int, headers=None):
        return self._call("PUT", f"/roles/{role_id}/permissions", status, headers, json={"permission_codes": codes})

    def _codes(self, role_id: int) -> list[str]:
        return [p["code"] for p in self._call("GET", f"/roles/{role_id}", 200)["permissions"]]

    def _usuario(self, status: int = 201, username: str = "pessoa", **extra):
        return self._call("POST", "/users", status, json={"username": username, "display_name": "Pessoa", "password": SENHA, **extra})

    def _ver_usuario(self, user_id: int):
        body = self._call("GET", f"/users/{user_id}", 200)
        return sorted(body["permissions"]), sorted(role["code"] for role in body["roles"])

    def _rows(self, statement):
        async def run():
            async with get_sessionmaker()() as session:
                return (await session.execute(statement)).scalars().all()

        return asyncio.run(run())

    def test_substitui_o_conjunto(self):
        role_id = self._perfil("campo", "production.view")
        body = self._put(role_id, ["logistics.view", "logistics.view"], 200)
        self.assertEqual([p["code"] for p in body["permissions"]], ["logistics.view"])
        self.assertEqual(self._codes(role_id), ["logistics.view"])
        events = self._rows(select(SecurityEvent).where(SecurityEvent.event_type == "ROLE_PERMISSIONS_REPLACED").order_by(SecurityEvent.id))
        self.assertEqual(events[-1].details, {"role_id": role_id, "permission_codes": ["logistics.view"]})

    def test_lista_vazia_limpa_o_perfil(self):
        role_id = self._perfil("campo", "production.view")
        self.assertEqual(self._put(role_id, [], 200)["permissions"], [])
        self.assertEqual(self._codes(role_id), [])
        # o campo e obrigatorio: corpo sem ele nao pode limpar o perfil
        self._call("PUT", f"/roles/{role_id}/permissions", 422, json={})

    def test_codigo_inexistente_404_e_nada_muda(self):
        role_id = self._perfil("campo", "production.view")
        for codes in (["logistics.view", "isso.nao.existe"], [""]):
            self.assertEqual(self._put(role_id, codes, 404)["error"]["code"], "PERMISSION_NOT_FOUND")
        self.assertEqual(self._codes(role_id), ["production.view"])
        self.assertEqual(self._put(999999, [], 404)["error"]["code"], "ROLE_NOT_FOUND")

    def test_perfil_de_sistema_e_gerenciado_409(self):
        user = self._usuario(permission_codes=["production.view"])
        managed = self._rows(select(Role.id).where(Role.code == f"desktop_user_{user['id']}"))[0]
        admin_role = self._rows(select(Role.id).where(Role.code == "admin"))[0]
        admin_codes = self._codes(admin_role)
        for role_id in (admin_role, managed):
            self.assertEqual(self._put(role_id, [], 409)["error"]["code"], "PERMISSION_DENIED")
        self.assertEqual(self._codes(managed), ["production.view", "reports.export"])
        self.assertTrue(admin_codes)
        self.assertEqual(self._codes(admin_role), admin_codes)

    def test_sem_roles_manage_permissions_403(self):
        role_id = self._perfil("campo", "production.view")
        # as migracoes nao semeiam o catalogo inteiro: vale o que o banco tem
        quase = self._perfil("quase", *[c for c in self._rows(select(Permission.code)) if c != "roles.manage_permissions"])
        self._usuario(role_ids=[quase])
        token = self._login("pessoa", SENHA).json()["access_token"]
        self._put(role_id, [], 403, headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(self._codes(role_id), ["production.view"])

    def test_lista_individual_vazia_remove_o_perfil_gerenciado(self):
        comum = self._perfil("comum", "logistics.view")
        user = self._usuario(role_ids=[comum], permission_codes=["production.view"])
        managed = f"desktop_user_{user['id']}"
        self.assertEqual(self._ver_usuario(user["id"]), (["logistics.view", "production.view", "reports.export"], ["comum", managed]))
        body = self._call("PATCH", f"/users/{user['id']}", 200, json={"permission_codes": []})
        self.assertEqual(body["permissions"], ["logistics.view"])
        self.assertEqual(self._ver_usuario(user["id"]), (["logistics.view"], ["comum"]))
        # o registro do perfil fica, sem permissoes
        role_id = self._rows(select(Role.id).where(Role.code == managed))[0]
        self.assertEqual(self._codes(role_id), [])

    def test_trocar_perfis_e_zerar_individuais_no_mesmo_pedido(self):
        comum = self._perfil("comum", "logistics.view")
        outro = self._perfil("outro", "fiscal.view")
        user = self._usuario(role_ids=[comum], permission_codes=["production.view"])
        self._call("PATCH", f"/users/{user['id']}", 200, json={"role_ids": [comum, outro], "permission_codes": []})
        self.assertEqual(self._ver_usuario(user["id"]), (["fiscal.view", "logistics.view"], ["comum", "outro"]))

    def test_ficar_sem_nenhum_perfil_continua_422_e_nao_altera(self):
        user = self._usuario(permission_codes=["production.view"])
        antes = self._ver_usuario(user["id"])
        self._call("PATCH", f"/users/{user['id']}", 422, json={"permission_codes": []})
        self.assertEqual(self._ver_usuario(user["id"]), antes)

    def test_criar_sem_perfil_e_sem_codigo_422(self):
        for extra in ({"permission_codes": [], "role_ids": []}, {"permission_codes": [" "]}, {}):
            self.assertEqual(self._usuario(422, **extra)["error"]["code"], "PERMISSION_DENIED")
        # com perfil, a lista individual vazia vale
        user = self._usuario(role_ids=[self._perfil("comum", "logistics.view")], permission_codes=[])
        self.assertEqual(self._ver_usuario(user["id"]), (["logistics.view"], ["comum"]))

    def test_permissoes_voltam_a_valer(self):
        comum = self._perfil("comum", "logistics.view")
        user = self._usuario(role_ids=[comum], permission_codes=["fiscal.view"])
        managed = select(Role.id).where(Role.code == f"desktop_user_{user['id']}")
        role_id = self._rows(managed)[0]
        self._call("PATCH", f"/users/{user['id']}", 200, json={"permission_codes": []})
        self._call("PATCH", f"/users/{user['id']}", 200, json={"permission_codes": ["production.view"]})
        self.assertEqual(self._rows(managed), [role_id])
        self.assertEqual(self._ver_usuario(user["id"])[0], ["logistics.view", "production.view", "reports.export"])

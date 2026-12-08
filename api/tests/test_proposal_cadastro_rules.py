"""F4d-T8: regras de cadastro cobradas na API, nao so na tela do desktop."""

from __future__ import annotations

import asyncio
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import text

from api.app.database.session import get_sessionmaker
from api.app.modules.auth.models import User
from api.app.modules.auth.security import hash_password
from api.app.modules.auth.tokens import utcnow
from api.tests import test_proposals_integration as base


# Modulo, nao a classe, importado: senao o pytest recoleta a suite inteira de propostas aqui.
@unittest.skipUnless(base._integration_enabled(), "PostgreSQL integration tests require APP_ENV=test and POSTGRES_TEST_DATABASE_URL.")
class ProposalCadastroRulesTests(unittest.TestCase):
    setUpClass = classmethod(base.ProposalsIntegrationTests.setUpClass.__func__)
    tearDownClass = classmethod(base.ProposalsIntegrationTests.tearDownClass.__func__)
    setUp = base.ProposalsIntegrationTests.setUp
    _seed_admin = base.ProposalsIntegrationTests._seed_admin
    _headers = base.ProposalsIntegrationTests._headers

    def _payload(self, number="CP 8800", *item_numbers):
        return {
            "proposal_number": number,
            "customer_name": "Cliente",
            "items": [{"item_number": n, "description": f"Peca {n}", "quantity": "2", "unit_weight": "1"} for n in item_numbers or ("1", "2")],
        }

    def _create(self, headers, number="CP 8800"):
        response = self.client.post("/api/v1/proposals", json=self._payload(number), headers=headers)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def _sql(self, statement: str, **params):
        async def run():
            async with get_sessionmaker()() as session:
                await session.execute(text(statement), params)
                await session.commit()

        asyncio.run(run())

    def _item_calls(self, headers, proposal):
        item = proposal["items"][0]
        return {
            "criar": lambda: self.client.post(f"/api/v1/proposals/{proposal['id']}/items", json={"item_number": "9", "description": "Nova", "quantity": "1", "unit_weight": "1"}, headers=headers),
            "alterar": lambda: self.client.patch(f"/api/v1/proposal-items/{item['id']}", json={"version": item["version"], "description": "Outra"}, headers=headers),
            "remover": lambda: self.client.delete(f"/api/v1/proposal-items/{item['id']}", headers=headers),
        }

    def test_item_repetido_422_e_nao_diz_proposta_duplicada(self):
        headers = self._headers()
        response = self.client.post("/api/v1/proposals", json=self._payload("CP 8801", "1", " 1 "), headers=headers)
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(response.json()["error"]["code"], "PROPOSAL_ITEM_INVALID")
        self.assertEqual(response.json()["error"]["message"], "Numero de item duplicado: 1.")
        # nada ficou gravado: o mesmo numero de proposta entra depois
        self._create(headers, "CP 8801")

    def test_numero_de_item_usado_ou_removido_409(self):
        headers = self._headers()
        proposal = self._create(headers)
        first, second = proposal["items"]
        self.assertEqual(self.client.delete(f"/api/v1/proposal-items/{first['id']}", headers=headers).status_code, 204)
        calls = {
            "criar com numero removido": self.client.post(f"/api/v1/proposals/{proposal['id']}/items", json={"item_number": " 1 ", "description": "Nova", "quantity": "1"}, headers=headers),
            "renomear para removido": self.client.patch(f"/api/v1/proposal-items/{second['id']}", json={"version": second["version"], "item_number": " 1 "}, headers=headers),
        }
        for name, response in calls.items():
            with self.subTest(name):
                self.assertEqual(response.status_code, 409, response.text)
                self.assertEqual(response.json()["error"]["code"], "PROPOSAL_ITEM_INVALID")
                self.assertEqual(response.json()["error"]["message"], "Ja existe (ou existiu) um item com este numero.")
        # regravar o item com o proprio numero (o desktop faz isso em toda edicao) continua valendo
        same = self.client.patch(f"/api/v1/proposal-items/{second['id']}", json={"version": second["version"], "item_number": "2"}, headers=headers)
        self.assertEqual(same.status_code, 200, same.text)

    def test_item_de_parcial_nao_muda(self):
        headers = self._headers()
        mother = self._create(headers, "CP 8802")
        for marker in ("parent_proposal_id = :mother", "is_partial = true"):
            child = self._create(headers, f"CP 8802-{marker[0]}")
            self._sql(f"UPDATE proposals SET {marker} WHERE id = :id", id=child["id"], **({"mother": mother["id"]} if ":mother" in marker else {}))
            for name, call in self._item_calls(headers, child).items():
                with self.subTest(marker=marker, call=name):
                    response = call()
                    self.assertEqual(response.status_code, 409, response.text)
                    self.assertEqual(response.json()["error"]["code"], "PROPOSAL_CANNOT_BE_EDITED")
                    self.assertEqual(response.json()["error"]["message"], "Os itens de uma parcial nao podem ser alterados.")

    def test_editar_apos_liberacao_409(self):
        headers = self._headers()
        proposal = self._create(headers)
        released = self.client.post(f"/api/v1/proposals/{proposal['id']}/status", json={"version": proposal["version"], "to_area": "PRODUCAO", "to_status": "LIBERADO_PRODUCAO"}, headers=headers)
        self.assertEqual(released.status_code, 200, released.text)
        calls = self._item_calls(headers, proposal)
        calls["proposta"] = lambda: self.client.patch(f"/api/v1/proposals/{proposal['id']}", json={"version": released.json()["version"], "notes": "x"}, headers=headers)
        for name, call in calls.items():
            with self.subTest(name):
                response = call()
                self.assertEqual(response.status_code, 409, response.text)
                self.assertEqual(response.json()["error"]["code"], "PROPOSAL_CANNOT_BE_EDITED")

    def test_liberacao_em_andamento_segura_a_edicao(self):
        headers = self._headers()
        for index, name in enumerate(("criar", "alterar", "remover", "proposta")):
            with self.subTest(name):
                proposal = self._create(headers, f"CP 881{index}")
                calls = self._item_calls(headers, proposal)
                calls["proposta"] = lambda: self.client.patch(f"/api/v1/proposals/{proposal['id']}", json={"version": proposal["version"], "notes": "x"}, headers=headers)
                response = self._during_release(proposal["id"], calls[name])
                self.assertEqual(response.status_code, 409, response.text)
                self.assertEqual(response.json()["error"]["code"], "PROPOSAL_CANNOT_BE_EDITED")

    def _during_release(self, proposal_id, call):
        """Roda `call` enquanto outra transacao esta liberando a proposta e ainda nao fez commit."""
        locked, release = threading.Event(), threading.Event()

        async def liberar():
            from sqlalchemy.ext.asyncio import create_async_engine
            from sqlalchemy.pool import NullPool

            engine = create_async_engine(base.TEST_DATABASE_URL, poolclass=NullPool)
            try:
                async with engine.begin() as conn:
                    await conn.execute(text("UPDATE proposals SET current_area = 'PRODUCAO', current_status = 'LIBERADO_PRODUCAO' WHERE id = :id"), {"id": proposal_id})
                    locked.set()
                    await asyncio.to_thread(release.wait, 30)
            finally:
                await engine.dispose()

        with ThreadPoolExecutor(max_workers=2) as pool:
            holder = pool.submit(asyncio.run, liberar())
            self.assertTrue(locked.wait(30))
            request = pool.submit(call)
            threading.Event().wait(1.5)  # tempo para a edicao chegar no bloqueio
            release.set()
            holder.result(30)
            return request.result(30)

    def _headers_sem(self, code: str):
        async def seed():
            async with get_sessionmaker()() as session:
                user = User(username="semacao", display_name="Sem acao", password_hash=hash_password("Senha forte proposta 123"), active=True, is_superuser=False, password_changed_at=utcnow())
                session.add(user)
                await session.flush()
                await session.execute(
                    text(
                        "WITH r AS (INSERT INTO roles (code, name, active, system_role) VALUES ('semacao', 'Sem acao', true, false) RETURNING id), "
                        "u AS (INSERT INTO user_roles (user_id, role_id) SELECT :user_id, id FROM r) "
                        "INSERT INTO role_permissions (role_id, permission_id) SELECT r.id, p.id FROM r, permissions p WHERE p.code <> :code"
                    ),
                    {"user_id": user.id, "code": code},
                )
                await session.commit()

        asyncio.run(seed())
        token = self.client.post("/api/v1/auth/login", json={"username": "semacao", "password": "Senha forte proposta 123"}).json()["access_token"]
        return {"Authorization": f"Bearer {token}"}

    def _assert_403(self, code: str, call):
        proposal = self._create(self._headers())
        headers = self._headers_sem(code)
        response = call(headers, proposal)
        self.assertEqual(response.status_code, 403, response.text)

    def test_sem_proposals_create_403(self):
        self._assert_403("proposals.create", lambda h, p: self.client.post("/api/v1/proposals", json=self._payload("CP 8899"), headers=h))

    def test_sem_proposals_update_403(self):
        self._assert_403("proposals.update", lambda h, p: self.client.patch(f"/api/v1/proposals/{p['id']}", json={"version": p["version"], "notes": "x"}, headers=h))

    def test_sem_proposal_items_create_403(self):
        self._assert_403("proposal_items.create", lambda h, p: self._item_calls(h, p)["criar"]())

    def test_sem_proposal_items_update_403(self):
        self._assert_403("proposal_items.update", lambda h, p: self._item_calls(h, p)["alterar"]())

    def test_sem_proposal_items_delete_403(self):
        self._assert_403("proposal_items.delete", lambda h, p: self._item_calls(h, p)["remover"]())


if __name__ == "__main__":
    unittest.main()

"""Desktop e web gravando na mesma proposta: a escrita trava a linha antes de conferir a versao.
Lista de itens vazia nunca significa "todos"."""

from __future__ import annotations

import asyncio
import threading
import unittest

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from api.app.database.session import get_sessionmaker
from api.app.modules.proposals.models import ExpeditionItem, ProposalItem
from api.tests._warehouse_support import WarehouseApiTestCase, _integration_enabled, _item_payload
from api.tests.test_proposals_integration import TEST_DATABASE_URL, _proposal_payload

API = "/api/v1"


@unittest.skipUnless(_integration_enabled(), "PostgreSQL integration tests require APP_ENV=test and POSTGRES_TEST_DATABASE_URL.")
class ProposalWriteLockTests(WarehouseApiTestCase):
    # ---- cenario ------------------------------------------------------------
    def _post(self, url, body):
        response = self.client.post(f"{API}{url}", json=body, headers=self.headers)
        self.assertLess(response.status_code, 300, response.text)
        return response.json()

    def _version(self, proposal_id):
        return self._row(proposal_id).version

    def _in_production(self, number) -> int:
        """Proposta liberada e com a producao iniciada; item sem galvanizacao (vai direto para a Expedicao)."""
        created = self._post("/proposals", _proposal_payload(number, [_item_payload("1", requires_galvanization=False)]))
        proposal_id = int(created["id"])
        self._post(f"/proposals/{proposal_id}/status", {"version": 1, "to_area": "PRODUCAO", "to_status": "LIBERADO_PRODUCAO", "reason": "Liberacao"})
        self._post(f"/production/proposals/{proposal_id}/start", {"version": self._version(proposal_id)})
        return proposal_id

    def _in_expedition(self, number, *, separate=False) -> int:
        proposal_id = self._in_production(number)
        self._post(f"/production/proposals/{proposal_id}/complete-items", {"version": self._version(proposal_id)})
        self._post(f"/shipping/proposals/{proposal_id}/start-separation", {"version": self._version(proposal_id)})
        if separate:
            self._post(f"/shipping/proposals/{proposal_id}/separate-items", {"version": self._version(proposal_id)})
        return proposal_id

    def _quantities(self, proposal_id):
        async def go():
            async with get_sessionmaker()() as session:
                produced = (await session.execute(select(ProposalItem.produced).where(ProposalItem.proposal_id == proposal_id))).scalars().all()
                shipped = (await session.execute(select(ExpeditionItem.separated_quantity, ExpeditionItem.delivered_quantity).where(ExpeditionItem.proposal_id == proposal_id))).all()
                return produced, [tuple(row) for row in shipped]

        return asyncio.run(go())

    def _assert_waits_for_lock(self, proposal_id, method, url, body):
        """Outra conexao segura a linha, o pedido tem de esperar e, solta a trava com versao nova, receber 409."""
        loop = asyncio.new_event_loop()  # a conexao do asyncpg nao pode trocar de laco
        engine = create_async_engine(TEST_DATABASE_URL, poolclass=NullPool)
        connection = loop.run_until_complete(engine.connect())
        result = {}
        thread = threading.Thread(target=lambda: result.update(response=self.client.request(method, f"{API}{url}", json=body, headers=self.headers)))
        try:
            loop.run_until_complete(connection.execute(text("SELECT id FROM proposals WHERE id = :id FOR NO KEY UPDATE"), {"id": proposal_id}))
            thread.start()
            thread.join(0.7)
            self.assertTrue(thread.is_alive(), result.get("response") and result["response"].text)
            loop.run_until_complete(connection.execute(text("UPDATE proposals SET version = version + 1 WHERE id = :id"), {"id": proposal_id}))
            loop.run_until_complete(connection.commit())
        finally:
            loop.run_until_complete(connection.close())
            loop.run_until_complete(engine.dispose())
            loop.close()
            if thread.ident is not None:
                thread.join(15)
        response = result["response"]
        self.assertEqual((response.status_code, response.json().get("error", {}).get("code")), (409, "PROPOSAL_VERSION_CONFLICT"), response.text)

    # ---- trava ---------------------------------------------------------------
    def test_status_do_almoxarifado_espera_a_trava_e_recusa_versao_velha(self):
        proposal_id = self._make("T-ALM", warehouse_status="EM_SEPARACAO")
        self._assert_waits_for_lock(proposal_id, "POST", f"/warehouse/proposals/{proposal_id}/status", {"version": self._version(proposal_id), "status": "SEPARADO"})
        self.assertEqual(self._row(proposal_id).warehouse_status, "EM_SEPARACAO")

    def test_cancelamento_espera_a_trava(self):
        proposal_id = self._make("T-CAN")
        self._assert_waits_for_lock(proposal_id, "POST", f"/proposals/{proposal_id}/cancel", {"version": self._version(proposal_id), "reason": "Teste"})
        self.assertFalse(self._row(proposal_id).is_cancelled)

    def test_liberacao_espera_a_trava(self):
        proposal_id = self._make("T-LIB")
        body = {"version": self._version(proposal_id), "to_area": "PRODUCAO", "to_status": "LIBERADO_PRODUCAO", "reason": "Liberacao"}
        self._assert_waits_for_lock(proposal_id, "POST", f"/proposals/{proposal_id}/status", body)
        self.assertEqual(self._row(proposal_id).current_area, "CONTROLE_GERAL")

    def test_fluxo_espera_a_trava(self):
        proposal_id = self._in_production("T-FLX")
        item = self.client.get(f"{API}/production/proposals/{proposal_id}", headers=self.headers).json()["items"][0]
        body = {"version": self._version(proposal_id), "items": [{"item_id": item["id"], "requires_galvanization": True}]}
        self._assert_waits_for_lock(proposal_id, "PATCH", f"/production/proposals/{proposal_id}/item-flow", body)

    def test_pesos_esperam_a_trava(self):
        proposal_id = self._in_production("T-PES")
        item = self.client.get(f"{API}/production/proposals/{proposal_id}", headers=self.headers).json()["items"][0]
        body = {"version": self._version(proposal_id), "items": [{"item_id": item["id"], "unit_weight": "9.0000"}]}
        self._assert_waits_for_lock(proposal_id, "PATCH", f"/production/proposals/{proposal_id}/item-weights", body)

    def test_inicio_da_separacao_espera_a_trava(self):
        proposal_id = self._in_production("T-INI")
        self._post(f"/production/proposals/{proposal_id}/complete-items", {"version": self._version(proposal_id)})
        self._assert_waits_for_lock(proposal_id, "POST", f"/shipping/proposals/{proposal_id}/start-separation", {"version": self._version(proposal_id)})

    def test_separacao_espera_a_trava(self):
        proposal_id = self._in_expedition("T-SEP")
        before = self._quantities(proposal_id)
        self._assert_waits_for_lock(proposal_id, "POST", f"/shipping/proposals/{proposal_id}/separate-items", {"version": self._version(proposal_id)})
        self.assertEqual(self._quantities(proposal_id), before)

    def test_entrega_espera_a_trava(self):
        proposal_id = self._in_expedition("T-ENT", separate=True)
        before = self._quantities(proposal_id)
        self._assert_waits_for_lock(proposal_id, "POST", f"/shipping/proposals/{proposal_id}/deliver-items", {"version": self._version(proposal_id)})
        self.assertEqual(self._quantities(proposal_id), before)

    # ---- lista vazia ----------------------------------------------------------
    def test_lista_vazia_de_itens_e_recusada(self):
        for url, field, proposal_id in (
            ("/production/proposals/{}/complete-items", "item_ids", self._in_production("V-PRD")),
            ("/shipping/proposals/{}/separate-items", "items", self._in_expedition("V-SEP")),
            ("/shipping/proposals/{}/deliver-items", "items", self._in_expedition("V-ENT", separate=True)),
        ):
            with self.subTest(url=url):
                before = (self._quantities(proposal_id), self._version(proposal_id))
                response = self.client.post(f"{API}{url.format(proposal_id)}", json={"version": before[1], field: []}, headers=self.headers)
                self.assertEqual(response.status_code, 422, response.text)
                self.assertEqual((self._quantities(proposal_id), self._version(proposal_id)), before)


if __name__ == "__main__":
    unittest.main()

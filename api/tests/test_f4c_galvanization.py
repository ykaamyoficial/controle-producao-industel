"""Carga de galvanizacao com dois usuarios: ordem unica de travas (propostas antes da carga e dos itens)
e recusa de carga vazia ou sem motorista."""

from __future__ import annotations

import asyncio
import threading
import unittest

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from api.app.database.session import get_sessionmaker
from api.app.modules.proposals.models import ProposalItem
from api.tests._warehouse_support import WarehouseApiTestCase, _integration_enabled, _item_payload
from api.tests.test_proposals_integration import TEST_DATABASE_URL, _proposal_payload

API = "/api/v1"


@unittest.skipUnless(_integration_enabled(), "PostgreSQL integration tests require APP_ENV=test and POSTGRES_TEST_DATABASE_URL.")
class F4cGalvanizationTests(WarehouseApiTestCase):
    def _post(self, url, body):
        response = self.client.post(f"{API}{url}", json=body, headers=self.headers)
        self.assertLess(response.status_code, 300, response.text)
        return response.json()

    def _produced(self, number) -> tuple[int, int]:
        """(proposta, item) produzidos e aguardando carga; quantidade 2."""
        proposal_id = int(self._post("/proposals", _proposal_payload(number, [_item_payload("1")]))["id"])
        self._post(f"/proposals/{proposal_id}/status", {"version": 1, "to_area": "PRODUCAO", "to_status": "LIBERADO_PRODUCAO", "reason": "Liberacao"})
        self._post(f"/production/proposals/{proposal_id}/start", {"version": self._row(proposal_id).version})
        self._post(f"/production/proposals/{proposal_id}/complete-items", {"version": self._row(proposal_id).version})

        async def go():
            async with get_sessionmaker()() as session:
                return int((await session.execute(select(ProposalItem.id).where(ProposalItem.proposal_id == proposal_id))).scalar_one())

        return proposal_id, asyncio.run(go())

    def _load(self, item_id, quantity="2") -> dict:
        return self._post("/galvanization/loads", {"driver_name": "Motorista", "items": [{"proposal_item_id": item_id, "sent_quantity": quantity}]})

    def _released(self, number) -> tuple[int, int, dict]:
        proposal_id, item_id = self._produced(number)
        load = self._load(item_id)
        return proposal_id, item_id, self._post(f"/galvanization/loads/{load['id']}/release", {"version": load["version"]})

    def _detail(self, load_id) -> dict:
        response = self.client.get(f"{API}/galvanization/loads/{load_id}", headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def _assert_waits_for_proposal(self, proposal_id, method, url, body, *, probe):
        """Outra conexao segura a proposta: o pedido espera SEM segurar `probe` (carga ou item), que a
        outra conexao ainda consegue travar (ordem do remanejamento). Solta a trava, o pedido passa."""
        loop = asyncio.new_event_loop()
        engine = create_async_engine(TEST_DATABASE_URL, poolclass=NullPool)
        connection = loop.run_until_complete(engine.connect())
        result = {}
        thread = threading.Thread(target=lambda: result.update(response=self.client.request(method, f"{API}{url}", json=body, headers=self.headers)))
        try:
            loop.run_until_complete(connection.execute(text("SELECT id FROM proposals WHERE id = :id FOR NO KEY UPDATE"), {"id": proposal_id}))
            thread.start()
            thread.join(0.7)
            self.assertTrue(thread.is_alive(), result.get("response") and result["response"].text)
            loop.run_until_complete(connection.execute(text(f"{probe[0]} FOR UPDATE NOWAIT"), {"id": probe[1]}))
            loop.run_until_complete(connection.execute(text("UPDATE proposals SET version = version + 1, notes = 'escrita concorrente' WHERE id = :id"), {"id": proposal_id}))
            loop.run_until_complete(connection.commit())
        finally:
            loop.run_until_complete(connection.close())
            loop.run_until_complete(engine.dispose())
            loop.close()
            if thread.ident is not None:
                thread.join(15)
        response = result["response"]
        self.assertLess(response.status_code, 300, response.text)

    @staticmethod
    def _load_probe(load_id):
        return "SELECT id FROM galvanization_loads WHERE id = :id", load_id

    def _assert_proposal_kept_both_writes(self, proposal_id, version_before):
        row = self._row(proposal_id)
        self.assertEqual((row.version, row.notes), (version_before + 2, "escrita concorrente"))

    def test_liberar_espera_a_trava_da_proposta(self):
        proposal_id, item_id = self._produced("G-LIB")
        load = self._load(item_id)
        before = self._row(proposal_id).version
        self._assert_waits_for_proposal(proposal_id, "POST", f"/galvanization/loads/{load['id']}/release", {"version": load["version"]}, probe=self._load_probe(load["id"]))
        self._assert_proposal_kept_both_writes(proposal_id, before)

    def test_retorno_espera_a_trava_da_proposta(self):
        proposal_id, item_id, load = self._released("G-RET")
        before = self._row(proposal_id).version
        body = {"version": load["version"], "proposal_ids": [proposal_id]}
        self._assert_waits_for_proposal(proposal_id, "POST", f"/galvanization/loads/{load['id']}/returns", body, probe=self._load_probe(load["id"]))
        self._assert_proposal_kept_both_writes(proposal_id, before)

    def test_editar_composicao_espera_a_proposta_antes_da_carga(self):
        proposal_id, item_id = self._produced("G-EDIT")
        load = self._load(item_id)
        body = {"version": load["version"], "items": [{"proposal_item_id": item_id, "sent_quantity": "1"}]}
        self._assert_waits_for_proposal(proposal_id, "PATCH", f"/galvanization/loads/{load['id']}", body, probe=self._load_probe(load["id"]))
        self.assertEqual(self._row(proposal_id).notes, "escrita concorrente")

    def test_montar_carga_espera_a_proposta_antes_do_item(self):
        proposal_id, item_id = self._produced("G-NOVA")
        body = {"driver_name": "Motorista", "items": [{"proposal_item_id": item_id, "sent_quantity": "1"}]}
        self._assert_waits_for_proposal(proposal_id, "POST", "/galvanization/loads", body, probe=("SELECT id FROM proposal_items WHERE id = :id", item_id))
        self.assertEqual(self._row(proposal_id).notes, "escrita concorrente")

    def test_editar_com_lista_vazia_e_recusado(self):
        _, item_id = self._produced("G-VAZ")
        load = self._load(item_id)
        response = self._request("PATCH", f"{API}/galvanization/loads/{load['id']}", json={"version": load["version"], "items": []})
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(len(self._detail(load["id"])["items"]), 1)

    def test_editar_com_motorista_em_branco_e_recusado(self):
        _, item_id = self._produced("G-MOT")
        load = self._load(item_id)
        response = self._request("PATCH", f"{API}/galvanization/loads/{load['id']}", json={"version": load["version"], "driver_name": "   "})
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(self._detail(load["id"])["driver_name"], "Motorista")

    def test_envio_acima_do_saldo_e_recusado(self):
        _, item_id = self._produced("G-SALDO")
        response = self._request("POST", f"{API}/galvanization/loads", json={"driver_name": "Motorista", "items": [{"proposal_item_id": item_id, "sent_quantity": "3"}]})
        self.assertEqual(response.status_code, 409, response.text)

    def test_retorno_acima_do_pendente_e_recusado(self):
        proposal_id, _, load = self._released("G-PEND")
        before = self._row(proposal_id).version
        item = self._detail(load["id"])["items"][0]
        body = {"version": load["version"], "items": [{"load_item_id": item["id"], "quantity_returned": "3"}]}
        response = self._request("POST", f"{API}/galvanization/loads/{load['id']}/returns", json=body)
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual((self._detail(load["id"])["version"], self._row(proposal_id).version), (load["version"], before))

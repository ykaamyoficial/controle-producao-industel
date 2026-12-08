"""Destino do remanejamento: so proposta em Producao ou Galvanizacao e nao concluida (antes so a tela barrava)."""

from __future__ import annotations

import asyncio
import unittest

from sqlalchemy import func, select

from api.app.database.session import get_sessionmaker
from api.app.modules.proposals.models import ProposalRemanagement
from api.tests._warehouse_support import WarehouseApiTestCase, _integration_enabled, _item_payload
from api.tests.test_proposals_integration import _proposal_payload

API = "/api/v1"
MESSAGE = "O destino precisa estar em Producao ou Galvanizacao e nao pode estar concluido."


@unittest.skipUnless(_integration_enabled(), "PostgreSQL integration tests require APP_ENV=test and POSTGRES_TEST_DATABASE_URL.")
class F4cRemanagementTests(WarehouseApiTestCase):
    def _send(self, url, body):
        response = self.client.post(f"{API}{url}", json=body, headers=self.headers)
        self.assertLess(response.status_code, 300, response.text)
        return response.json()

    def _proposal(self, number, *, produce=False, release=True) -> dict:
        """Proposta liberada (10 un, sem galvanizacao); com `produce`, tudo pronto na Expedicao."""
        item = _item_payload("1", product_code="450.400", quantity="10.0000", requires_galvanization=False)
        proposal = self._send("/proposals", _proposal_payload(number, [item]))
        if not release:
            return proposal
        released = self._send(f"/proposals/{proposal['id']}/status", {"version": proposal["version"], "to_area": "PRODUCAO", "to_status": "LIBERADO_PRODUCAO", "reason": "Liberacao"})
        if not produce:
            return released
        started = self._send(f"/production/proposals/{proposal['id']}/start", {"version": released["version"]})
        return self._send(f"/production/proposals/{proposal['id']}/complete-items", {"version": started["version"]})

    def _plan(self, destination, source, *, requested="10", allocated="4", operation_id="f4c-op-0001", reason="Entrega antecipada") -> dict:
        destination_item_id = destination["items"][0]["id"]
        return {
            "destination_proposal_id": destination["id"],
            "items": [{"destination_item_id": destination_item_id, "requested_quantity": requested}],
            "allocations": [{"destination_item_id": destination_item_id, "source_proposal_id": source["id"], "source_item_id": source["items"][0]["id"], "allocated_quantity": allocated}],
            "reason": reason,
            "operation_id": operation_id,
        }

    def _call(self, step, plan):
        body = dict(plan)
        if step == "review":
            body.pop("operation_id")
        return self.client.post(f"{API}/shipping/remanagements/{step}", json=body, headers=self.headers)

    def _rows(self) -> int:
        async def go():
            async with get_sessionmaker()() as session:
                return (await session.execute(select(func.count(ProposalRemanagement.id)))).scalar_one()

        return asyncio.run(go())

    def _assert_destination_refused(self, plan):
        for step in ("review", "confirm"):
            response = self._call(step, plan)
            error = response.json().get("error", {})
            self.assertEqual((response.status_code, error.get("code"), error.get("message")), (409, "EXPEDITION_REMANAGEMENT_INVALID", MESSAGE), response.text)
        self.assertEqual(self._rows(), 0)

    def test_destino_na_expedicao_e_recusado(self):
        source = self._proposal("R-ORI", produce=True)
        destination = self._proposal("R-EXP", produce=True)
        self._assert_destination_refused(self._plan(destination, source))

    def test_destino_concluido_e_recusado(self):
        source = self._proposal("R-ORI", produce=True)
        destination = self._proposal("R-FIM")
        self._set(destination["id"], is_completed=True)
        self._assert_destination_refused(self._plan(destination, source))

    def test_cobertura_parcial_confirma(self):
        source = self._proposal("R-ORI", produce=True)
        response = self._call("confirm", self._plan(self._proposal("R-DES"), source))
        self.assertEqual(response.status_code, 201, response.text)

    def test_alocacao_acima_do_pedido_e_recusada(self):
        source = self._proposal("R-ORI", produce=True)
        response = self._call("confirm", self._plan(self._proposal("R-DES"), source, requested="4", allocated="6"))
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(self._rows(), 0)

    def test_sem_motivo_422(self):
        source = self._proposal("R-ORI", produce=True)
        response = self._call("confirm", self._plan(self._proposal("R-DES"), source, reason="  "))
        self.assertEqual(response.status_code, 422, response.text)

    def test_mesmo_operation_id_nao_duplica(self):
        source = self._proposal("R-ORI", produce=True)
        plan = self._plan(self._proposal("R-DES"), source)
        first, again = self._call("confirm", plan), self._call("confirm", plan)
        self.assertEqual((first.status_code, again.status_code), (201, 201), again.text)
        self.assertEqual(first.json()["remanagements"], again.json()["remanagements"])
        self.assertEqual(self._rows(), 1)

    def _old_engine(self, destination, source) -> dict:
        return {
            "source_proposal_id": source["id"],
            "destination_proposal_id": destination["id"],
            "source_version": self._row(source["id"]).version,
            "destination_version": self._row(destination["id"]).version,
            "idempotency_key": "f4c-motor-antigo-0001",
            "reason": "Entrega antecipada",
            "items": [{"source_item_id": source["items"][0]["id"], "destination_item_id": destination["items"][0]["id"], "quantity": "4"}],
        }

    def test_motor_antigo_recusa_destino_nao_liberado(self):
        source = self._proposal("R-ORI", produce=True)
        destination = self._proposal("R-SEM", release=False)
        body = self._old_engine(destination, source)
        for url in ("/shipping/remanagements/preview", "/shipping/remanagements", f"/shipping/proposals/{destination['id']}/deliver-by-remanagement"):
            with self.subTest(url=url):
                response = self.client.post(f"{API}{url}", json=body, headers=self.headers)
                error = response.json().get("error", {})
                self.assertEqual((response.status_code, error.get("code"), error.get("message")), (409, "EXPEDITION_REMANAGEMENT_INVALID", MESSAGE), response.text)
        self.assertEqual(self._rows(), 0)

    def test_motor_antigo_repete_o_que_ja_gravou_mesmo_com_o_destino_fora(self):
        source = self._proposal("R-ORI", produce=True)
        destination = self._proposal("R-DES")
        body = self._old_engine(destination, source)
        first = self._send("/shipping/remanagements", body)
        self._set(destination["id"], current_area="EXPEDICAO")
        self.assertEqual(self._send("/shipping/remanagements", body)["id"], first["id"])
        self.assertEqual(self._rows(), 1)

    def test_mesmo_saldo_de_origem_para_dois_itens_e_recusado_na_revisao(self):
        source = self._proposal("R-ORI", produce=True)
        items = [_item_payload(number, product_code="450.400", quantity="10.0000", requires_galvanization=False) for number in ("1", "2")]
        created = self._send("/proposals", _proposal_payload("R-DOIS", items))
        destination = self._send(f"/proposals/{created['id']}/status", {"version": created["version"], "to_area": "PRODUCAO", "to_status": "LIBERADO_PRODUCAO", "reason": "Liberacao"})
        plan = self._plan(destination, source, allocated="6")
        second_id = destination["items"][1]["id"]
        plan["items"].append({"destination_item_id": second_id, "requested_quantity": "10"})
        plan["allocations"].append(plan["allocations"][0] | {"destination_item_id": second_id})
        review = self._call("review", plan)
        self.assertEqual(review.status_code, 200, review.text)
        self.assertFalse(review.json()["valid"], review.text)
        self.assertIn("ALLOCATION_EXCEEDS_SOURCE_SNAPSHOT", [error["code"] for error in review.json()["errors"]])
        self.assertEqual(self._call("confirm", plan).status_code, 409)
        self.assertEqual(self._rows(), 0)

"""Emissao fiscal: peso proporcional quando omitido, lista vazia nao significa "todos" e NF repetida e 409."""

from __future__ import annotations

import asyncio
import unittest
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from unittest import mock

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from api.app.database.session import get_sessionmaker
from api.app.main import create_app
from api.app.modules.proposals import service
from api.app.modules.proposals.models import FiscalInvoice, FiscalRecord
from api.tests._warehouse_support import WarehouseApiTestCase, _integration_enabled, _item_payload
from api.tests.test_proposals_integration import _proposal_payload

API = "/api/v1"


@unittest.skipUnless(_integration_enabled(), "PostgreSQL integration tests require APP_ENV=test and POSTGRES_TEST_DATABASE_URL.")
class F4cFiscalTests(WarehouseApiTestCase):
    def _record(self, number) -> dict:
        """Controle fiscal com um item de 10 un e 100 kg pendentes."""
        item = _item_payload("1", quantity="10.0000") | {"unit_weight": "10.0000", "total_weight": "100.0000"}
        proposal_id = self._send("/proposals", _proposal_payload(number, [item]))["id"]
        self._send(f"/proposals/{proposal_id}/status", {"version": 1, "to_area": "PRODUCAO", "to_status": "LIBERADO_PRODUCAO", "reason": "Liberacao"})

        async def go():
            async with get_sessionmaker()() as session:
                return int((await session.execute(select(FiscalRecord.id).where(FiscalRecord.proposal_id == int(proposal_id)))).scalar_one())

        return self._detail(asyncio.run(go()))

    def _send(self, url, body):
        response = self.client.post(f"{API}{url}", json=body, headers=self.headers)
        self.assertLess(response.status_code, 300, response.text)
        return response.json()

    def _detail(self, record_id) -> dict:
        response = self.client.get(f"{API}/fiscal/records/{record_id}", headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def _emit(self, record, number, **fields):
        body = {"version": record["version"], "invoice_number": number, "series": "1", **fields}
        return self.client.post(f"{API}/fiscal/records/{record['id']}/invoices", json=body, headers=self.headers)

    def _invoice_count(self) -> int:
        async def go():
            async with get_sessionmaker()() as session:
                return (await session.execute(select(func.count(FiscalInvoice.id)))).scalar_one()

        return asyncio.run(go())

    def _partial(self, number, **item_fields):
        record = self._record(number)
        response = self._emit(record, f"NF-{number}", items=[{"fiscal_item_id": record["items"][0]["id"], "quantity": "4", **item_fields}])
        self.assertEqual(response.status_code, 201, response.text)
        detail = response.json()
        return Decimal(detail["invoices"][0]["items"][0]["weight"]), Decimal(detail["items"][0]["pending_weight"])

    def test_peso_proporcional_quando_omitido(self):
        self.assertEqual(self._partial("F-PROP"), (Decimal("40"), Decimal("60")))

    def test_peso_informado_e_respeitado(self):
        self.assertEqual(self._partial("F-INF", weight="33"), (Decimal("33"), Decimal("67")))

    def test_lista_vazia_e_recusada(self):
        record = self._record("F-VAZ")
        self.assertEqual(self._emit(record, "NF-VAZ", items=[]).status_code, 422)
        batch = {"proposals": [{"fiscal_record_id": record["id"], "version": record["version"], "invoice_number": "NF-VAZ-2", "items": []}]}
        response = self.client.post(f"{API}/fiscal/emissions/batch", json=batch, headers=self.headers)
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(self._invoice_count(), 0)

    def test_nf_repetida_em_corrida_responde_409(self):
        first, second = self._record("F-DUP-1"), self._record("F-DUP-2")
        with mock.patch.object(service, "_ensure_invoice_number_free", mock.AsyncMock()):
            self.assertEqual(self._emit(first, "NF-DUP").status_code, 201)
            response = self._emit(second, "NF-DUP")
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (409, "FISCAL_INVOICE_DUPLICATED"), response.text)
        self.assertEqual(self._invoice_count(), 1)

    def test_lote_repetido_nao_emite_duas_vezes(self):
        record = self._record("F-LOTE")
        batch = {"operation_id": "lote-f4c", "proposals": [{"fiscal_record_id": record["id"], "version": record["version"], "invoice_number": "NF-LOTE"}]}
        first = self._send("/fiscal/emissions/batch", batch)
        again = self._send("/fiscal/emissions/batch", batch)
        self.assertEqual([row["emission_id"] for row in first["proposals"]], [row["emission_id"] for row in again["proposals"]])
        self.assertEqual(self._invoice_count(), 1)

    def _simultaneous(self, url_bodies) -> list[int]:
        """Dispara os pedidos juntos; a conferencia do numero demora, para os dois passarem por ela antes de gravar."""
        original = service._ensure_invoice_number_free

        async def slow(*args, **kwargs):
            await original(*args, **kwargs)
            await asyncio.sleep(1.5)

        clients = [TestClient(create_app(), raise_server_exceptions=False) for _ in url_bodies]
        for client in clients:
            client.__enter__()
        try:
            with mock.patch.object(service, "_ensure_invoice_number_free", slow), ThreadPoolExecutor(max_workers=len(clients)) as executor:
                responses = list(executor.map(lambda args: args[0].post(f"{API}{args[1][0]}", json=args[1][1], headers=self.headers), zip(clients, url_bodies)))
        finally:
            for client in clients:
                client.__exit__(None, None, None)
        return sorted(response.status_code for response in responses)

    def test_nf_sem_serie_em_emissoes_simultaneas_so_grava_uma(self):
        requests = [
            (f"/fiscal/records/{record['id']}/invoices", {"version": record["version"], "invoice_number": "NF-RACE"})
            for record in (self._record("F-SIM-1"), self._record("F-SIM-2"))
        ]
        self.assertEqual(self._simultaneous(requests), [201, 409])
        self.assertEqual(self._invoice_count(), 1)

    def test_lotes_simultaneos_com_numeros_em_ordem_inversa_nao_travam(self):
        records = [self._record(f"F-INV-{i}") for i in range(4)]

        def batch(operation_id, pairs):
            return "/fiscal/emissions/batch", {"operation_id": operation_id, "proposals": [{"fiscal_record_id": r["id"], "version": r["version"], "invoice_number": n} for r, n in pairs]}

        statuses = self._simultaneous([
            batch("lote-ab", [(records[0], "NF-A"), (records[1], "NF-B")]),
            batch("lote-ba", [(records[2], "NF-B"), (records[3], "NF-A")]),
        ])
        self.assertLess(statuses[0], 300, statuses)
        self.assertEqual(statuses[1], 409, statuses)
        self.assertEqual(self._invoice_count(), 2)

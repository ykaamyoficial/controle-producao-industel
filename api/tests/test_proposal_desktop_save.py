"""Salvar "Editar proposta" do desktop instalado (dialogo e _sync_items reais) contra a API real."""

from __future__ import annotations

import asyncio
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import text

from api.app.database.session import get_sessionmaker
from api.tests import test_proposals_integration as base

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class _DesktopClient:
    """O transporte do ProposalsApiClient apontado para o TestClient."""

    def __init__(self, test_client):
        self.http = test_client

    def request(self, method, path, *, json_payload=None, access_token=None, retries=0):
        response = self.http.request(method, path, json=json_payload, headers={"Authorization": f"Bearer {access_token}"})
        if response.status_code >= 400:
            raise AssertionError(f"{method} {path}: {response.status_code} {response.text}")
        return SimpleNamespace(data=response.json() if response.content else None)

    def get(self, path, **kwargs):
        return self.request("GET", path, **kwargs)

    def post(self, path, **kwargs):
        return self.request("POST", path, **kwargs)

    def patch(self, path, **kwargs):
        return self.request("PATCH", path, **kwargs)

    def delete(self, path, **kwargs):
        return self.request("DELETE", path, **kwargs)

    def close(self):
        pass


@unittest.skipUnless(base._integration_enabled(), "PostgreSQL integration tests require APP_ENV=test and POSTGRES_TEST_DATABASE_URL.")
class DesktopSaveProposalTests(unittest.TestCase):
    setUpClass = classmethod(base.ProposalsIntegrationTests.setUpClass.__func__)

    @classmethod
    def tearDownClass(cls):
        # Item sem peso deixado no banco impede o downgrade da proxima classe: esvazia antes de sair.
        asyncio.run(base.ProposalsIntegrationTests._seed_admin(None))
        base.ProposalsIntegrationTests.tearDownClass.__func__(cls)

    setUp = base.ProposalsIntegrationTests.setUp
    _seed_admin = base.ProposalsIntegrationTests._seed_admin
    _headers = base.ProposalsIntegrationTests._headers

    def _sql(self, statement: str, **params):
        async def run():
            async with get_sessionmaker()() as session:
                result = await session.execute(text(statement), params)
                rows = [dict(row) for row in result.mappings()] if result.returns_rows else []
                await session.commit()
                return rows

        return asyncio.run(run())

    def _rows(self, proposal_id):
        return self._sql("SELECT * FROM proposal_items WHERE proposal_id = :id ORDER BY id", id=proposal_id)

    def _proposal(self, number):
        """Itens nos formatos que existem no banco e que o formulario do desktop nao devolve iguais."""
        headers = self._headers()
        items = [
            {"item_number": "1", "product_code": "ABC-1", "description": "Catalogo", "quantity": "2", "unit": "UN", "unit_weight": "1.25", "produce_internally": True, "requires_galvanization": True, "notes": "obs"},
            {"item_number": "2", "product_code": "ABC-2", "description": "So peso total", "quantity": "3", "unit": "KG", "produce_internally": True},
            {"item_number": "3", "description": "Sem codigo", "quantity": "1.5", "unit": None},
            {"item_number": "4", "product_code": "ABC-4", "description": "Terceirizado", "quantity": "4", "unit": "PC", "unit_weight": "2", "produce_internally": True, "requires_galvanization": False},
            {"item_number": "5", "product_code": "ABC-5", "description": "Motivo livre", "quantity": "1"},
        ]
        response = self.client.post("/api/v1/proposals", json={"proposal_number": number, "customer_name": "Cliente", "items": items}, headers=headers)
        self.assertEqual(response.status_code, 201, response.text)
        proposal = response.json()
        update = "UPDATE proposal_items SET {} WHERE proposal_id = :id AND item_number = :n"
        for item_number, assignment in (
            ("1", "weight_source = 'CATALOGO', weight_status = 'SYNCED', weight_synced_at = now()"),
            ("2", "total_weight = 7.5, weight_source = 'LEGACY', weight_status = 'LEGACY'"),
            ("3", "description = E'Sem codigo \\n segunda linha ', notes = E'linha 1\\nlinha 2', non_production_reason = ''"),
            # NAO definido depois do cadastro: nao fica como produzido.
            ("4", "produce_internally = 'NAO', non_production_reason = 'terceirizado'"),
            ("5", "non_production_reason = 'Estoque do cliente', unit_weight = 0, total_weight = 0"),
        ):
            self._sql(update.format(assignment), id=proposal["id"], n=item_number)
        return headers, proposal["id"]

    def _edit_in_desktop(self, headers, proposal_id, edit):
        from PySide6.QtWidgets import QApplication

        from app.integrations.api.proposals_client import ProposalsApiClient
        from app.services.api_proposal_storage import OfficialProposalApiStorage
        from app.ui.process_form_dialog import ProcessFormDialog

        QApplication.instance() or QApplication([])
        client = _DesktopClient(self.client)
        token = headers["Authorization"].removeprefix("Bearer ")
        storage = OfficialProposalApiStorage(config_store=SimpleNamespace(), token_store=SimpleNamespace())
        storage._client = lambda: (client, ProposalsApiClient(client), token)
        service = SimpleNamespace(get_process_dict=storage.get_process, proposal_items=storage.proposal_items, save_process=storage.save_process)
        with patch("app.ui.process_form_dialog.QMessageBox") as box:
            dialog = ProcessFormDialog(service, proposal_id)
            self.assertTrue(dialog.items_table.isEnabled(), "tabela de itens travada")
            edit(dialog)
            dialog.save()
        self.assertEqual(box.warning.call_args_list, [])

    def test_lista_de_itens_informa_a_proposta(self):
        headers, proposal_id = self._proposal("CP 9700")
        response = self.client.get(f"/api/v1/proposals/{proposal_id}/items", headers=headers)
        self.assertEqual({item["proposal_id"] for item in response.json()}, {proposal_id})

    def test_mudar_so_o_cliente_nao_toca_nos_itens(self):
        headers, proposal_id = self._proposal("CP 9701")
        before = self._rows(proposal_id)
        self._edit_in_desktop(headers, proposal_id, lambda dialog: dialog.fields["cliente"].setText("Cliente novo"))
        self.assertEqual(self.client.get(f"/api/v1/proposals/{proposal_id}", headers=headers).json()["customer_name"], "Cliente novo")
        self.maxDiff = None
        self.assertEqual(self._rows(proposal_id), before)

    def test_edicao_de_verdade_nos_itens_continua_valendo(self):
        headers, proposal_id = self._proposal("CP 9702")

        def edit(dialog):
            table = dialog.items_table
            table.item(0, 3).setText("4")  # quantidade com peso de catalogo
            table.item(1, 3).setText("5")  # quantidade sem peso unitario
            table.item(2, 4).setText("3")  # peso digitado
            table.item(3, 1).setText("NOVO-4")  # codigo novo mantendo o peso
            table.cellWidget(3, 6).setCurrentIndex(0)  # limpa um motivo que a tela mostrava
            table.removeRow(4)

        self._edit_in_desktop(headers, proposal_id, edit)
        first, second, third, fourth, fifth = self._rows(proposal_id)
        self.assertEqual((first["total_weight"], first["weight_source"], first["unit"]), (5, "CATALOGO", "UN"))
        self.assertEqual((second["quantity"], second["total_weight"], second["unit"]), (5, None, "KG"))
        self.assertEqual((third["unit_weight"], third["total_weight"], third["weight_source"], third["product_code"]), (3, 4.5, "MANUAL", None))
        self.assertEqual((fourth["product_code"], fourth["unit_weight"], fourth["weight_source"], fourth["non_production_reason"]), ("NOVO-4", 2, "MANUAL", None))
        self.assertFalse(fifth["active"])


if __name__ == "__main__":
    unittest.main()

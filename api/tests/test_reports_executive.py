"""Dashboard Executivo calculado no servidor (F4a-T9)."""

from __future__ import annotations

import unittest
from datetime import timedelta
from decimal import Decimal
from unittest.mock import AsyncMock, patch

from api.app.modules.logistics.calendar_rules import local_today
from api.app.modules.proposals.schemas import FiscalIndicators
from api.tests._reports_support import clone_proposal
from api.tests._warehouse_support import WarehouseApiTestCase, _integration_enabled

URL = "/api/v1/reports/executive"


@unittest.skipUnless(_integration_enabled(), "PostgreSQL integration tests require APP_ENV=test and POSTGRES_TEST_DATABASE_URL.")
class ReportsExecutiveTests(WarehouseApiTestCase):
    def _painel(self, headers=None, **params):
        response = self._request("GET", URL, headers, params=params)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def _ok(self, url, body):
        response = self._request("POST", url, json=body)
        self.assertLess(response.status_code, 300, response.text)
        return response.json()

    def _valores(self, corpo, grupo="operational_cards"):
        return {k["key"]: k["value"] for k in corpo[grupo]}

    def test_alerta_preenchido_e_filtro(self):
        hoje = local_today()
        pid = self._make("X-1", customer_name="Alfa", deadline_date=hoje - timedelta(days=2), current_status="EM_PRODUCAO")
        self._make("X-2", customer_name="Beta", deadline_date=hoje + timedelta(days=7), current_status="EM_PRODUCAO", items=2)
        self._make("X-3", customer_name="Gama", deadline_date=hoje - timedelta(days=2), current_status="ENTREGUE")
        corpo = self._painel(cliente="alfa")
        self.assertEqual(corpo["alerts_total"], 1)
        self.assertEqual(
            (corpo["alerts"][0]["proposal_id"], corpo["alerts"][0]["proposal_number"], corpo["alerts"][0]["customer_name"], corpo["alerts"][0]["deadline"]),
            (pid, "X-1", "Alfa", (hoje - timedelta(days=2)).isoformat()),
        )
        self.assertEqual([r["customer_name"] for r in corpo["ranking"]], ["Alfa"])

        todos = self._painel()
        self.assertEqual([(r["customer_name"], r["weight_kg"]) for r in todos["ranking"]], [("Beta", "14"), ("Alfa", "7"), ("Gama", "7")])
        self.assertEqual((self._valores(todos)["atrasadas"], self._valores(todos)["vencendo_7_dias"]), ("1", "1"))
        self.assertEqual(self._painel(status="entregue")["alerts_total"], 0)
        self.assertEqual([r["customer_name"] for r in self._painel(area="controle geral", proposta="x-2")["ranking"]], ["Beta"])
        self.assertEqual(self._painel(area="expedicao")["ranking"], [])

    def test_cartoes_e_areas_com_producao_carga_e_expedicao(self):
        pid = self._make("E-1")
        liberada = self._ok(f"/api/v1/proposals/{pid}/status", {"version": 1, "to_area": "PRODUCAO", "to_status": "LIBERADO_PRODUCAO", "reason": "Liberacao"})
        self._make("E-2")
        outra = self._ok(f"/api/v1/proposals/{self._make('E-3')}/status", {"version": 1, "to_area": "PRODUCAO", "to_status": "LIBERADO_PRODUCAO", "reason": "Liberacao"})
        iniciada = self._ok(f"/api/v1/production/proposals/{outra['id']}/start", {"version": outra["version"]})
        pronta = self._ok(f"/api/v1/production/proposals/{outra['id']}/complete-items", {"version": iniciada["version"]})
        carga = self._ok("/api/v1/galvanization/loads", {"driver_name": "Ze", "items": [{"proposal_item_id": pronta["items"][0]["id"], "sent_quantity": "2.0000"}]})
        self.assertEqual(liberada["id"], pid)
        corpo = self._painel()
        cartoes = self._valores(corpo)
        self.assertEqual(len(cartoes), 8)
        self.assertEqual((cartoes["peso_produzido"], cartoes["peso_enviado_galvanizacao"], cartoes["peso_retornado_galvanizacao"], cartoes["peso_expedido"]), ("0", "7", "0", "0"))
        areas = {a["area"]: (a["count"], a["weight_kg"]) for a in corpo["areas"]}
        self.assertEqual(list(areas), ["producao", "galvanizacao_enviada", "galvanizacao_retornada", "expedicao", "pendencia_remanejamento"])
        self.assertEqual((areas["producao"], areas["galvanizacao_enviada"], areas["expedicao"]), ((1, "0"), (1, "7"), (0, "0")))
        self.assertEqual(carga["proposal_count"], 1)

    def test_entregue_sem_nf_usa_o_indicador(self):
        indicadores = FiscalIndicators(
            falta_emitir=5, nf_parcial=1, nf_emitida=2, pendencia_critica=3, entregues_sem_nf=3,
            peso_pendente=Decimal("10.5000"), peso_faturado=Decimal("2.0000"), mais_7_dias_sem_emissao=4,
        )
        with patch("api.app.modules.proposals.service.fiscal_indicators", AsyncMock(return_value=indicadores)):
            corpo = self._painel()
        self.assertEqual([k["value"] for k in corpo["fiscal_cards"]], ["5", "1", "2", "3", "10.5", "2", "4"])
        self.assertEqual(next(k for k in corpo["fiscal_cards"] if k["title"] == "Entregue sem NF")["value"], "3")
        self.assertEqual(self._valores(corpo)["pendencias_criticas"], "3")

    def test_sem_fiscal_view_cartoes_vazios(self):
        u = self._seed_user("geral2", ["proposals.view"])
        corpo = self._painel(u)
        self.assertEqual({k["value"] for k in corpo["fiscal_cards"]}, {None})
        cartoes = self._valores(corpo)
        self.assertEqual({k for k, v in cartoes.items() if v is not None}, {"atrasadas", "vencendo_7_dias"})
        self.assertTrue(all(a["count"] is None and a["weight_kg"] is None for a in corpo["areas"]))

    def test_sem_proposals_view_403(self):
        u = self._seed_user("fis", ["fiscal.view"])
        self.assertEqual(self.client.get(URL, headers=u).status_code, 403)

    def test_mais_de_200_e_vinte_alertas(self):
        primeira = self._make("A-000", deadline_date=local_today() - timedelta(days=1))
        clone_proposal(primeira, [f"A-{i:03d}" for i in range(1, 205)])
        corpo = self._painel()
        self.assertEqual((corpo["alerts_total"], len(corpo["alerts"]), corpo["ranking"][0]["proposals"]), (205, 20, 205))


if __name__ == "__main__":
    unittest.main()

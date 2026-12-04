"""Relatorios operacionais no servidor (F4a-T6)."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from sqlalchemy import event

from api.app.database.session import get_engine
from api.tests import test_remanagement_rows as remanagement_rows
from api.tests._reports_support import clone_proposal
from api.tests._warehouse_support import WarehouseApiTestCase, _integration_enabled

BASE = "/api/v1/reports/operational"
SKIP = "PostgreSQL integration tests require APP_ENV=test and POSTGRES_TEST_DATABASE_URL."


@unittest.skipUnless(_integration_enabled(), SKIP)
class ReportsOperationalTests(WarehouseApiTestCase):
    def _relatorio(self, area, **params):
        response = self._request("GET", f"{BASE}/{area}", params=params)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def _liberar_para_producao(self, number):
        proposal_id = self._make(number)
        response = self._request("POST", f"/api/v1/proposals/{proposal_id}/status", json={"version": 1, "to_area": "PRODUCAO", "to_status": "LIBERADO_PRODUCAO", "reason": "Liberacao"})
        self.assertEqual(response.status_code, 200, response.text)
        return proposal_id

    def test_producao_nao_corta_em_200_e_cartao_aponta_as_linhas(self):
        primeira = self._liberar_para_producao("REL-000")  # POST /proposals/{id}/status
        clone_proposal(primeira, [f"REL-{i:03d}" for i in range(1, 205)])
        corpo = self._relatorio("production")
        self.assertEqual(corpo["total"], 205)
        self.assertEqual(len(corpo["rows"]), 205)
        self.assertFalse(corpo["truncated"])
        cartao = next(c for c in corpo["cards"] if c["title"] == "Propostas em producao")
        self.assertEqual(len(cartao["row_indexes"]), int(cartao["value"]))
        self.assertEqual(int(cartao["value"]), 205)

    def test_teto_avisa_na_tela_e_no_arquivo(self):
        for i in range(3):
            self._make(f"TETO-{i}", warehouse_status="SEPARADO")
        with patch("api.app.modules.reports.operational.LIMITE_RELATORIO", 2):
            corpo = self._relatorio("warehouse")
            arquivo = self._request("GET", f"{BASE}/warehouse/export").content.decode("utf-8-sig")
        self.assertEqual((corpo["total"], corpo["truncated"]), (2, True))
        self.assertIn("Relatorio limitado a 2 linhas. Use os filtros.", corpo["warnings"])
        self.assertIn("Relatorio limitado a 2 linhas. Use os filtros.", arquivo)

    def test_almoxarifado_traz_status(self):
        self._make("ALM-1", warehouse_status="SEPARADO")
        self._make("ALM-SEM")
        self._make("ALM-CANC", warehouse_status="SEPARADO", is_cancelled=True)
        corpo = self._relatorio("warehouse")
        self.assertEqual([r["proposta"] for r in corpo["rows"]], ["ALM-1"])
        self.assertEqual(corpo["rows"][0]["status_almoxarifado"], "Separado")
        self.assertEqual(corpo["rows"][0]["necessita_almoxarifado"], "Sim")
        separadas = next(c for c in corpo["cards"] if c["title"] == "Separadas")
        self.assertEqual((separadas["value"], separadas["row_indexes"]), ("1", [0]))

    def test_filtros_separados(self):
        self._make("ALM-2", warehouse_status="SEPARADO", customer_name="Beta", lot="L9")
        self._make("CP 05252", warehouse_status="EM_SEPARACAO", customer_name="Alfa", lot="L1")
        self.assertEqual(self._relatorio("warehouse", cliente="bet", lote="l9")["total"], 1)
        self.assertEqual(self._relatorio("warehouse", cliente="bet", lote="l1")["total"], 0)
        self.assertEqual([r["proposta"] for r in self._relatorio("warehouse", proposta="cp5252")["rows"]], ["CP 05252"])
        self.assertEqual([r["proposta"] for r in self._relatorio("warehouse", status="em_sep")["rows"]], ["CP 05252"])
        self.assertEqual(self._request("GET", f"{BASE}/warehouse", params={"cliente": "x" * 181}).status_code, 422)

    def test_permissao_por_area(self):
        u = self._seed_user("exp", ["expedition.view"])
        self.assertEqual(self.client.get(f"{BASE}/production", headers=u).status_code, 403)
        self.assertEqual(self.client.get(f"{BASE}/expedition", headers=u).status_code, 200)
        self.assertEqual(self.client.get(f"{BASE}/expedition/export", headers=u).status_code, 403)

    def test_exportacao_csv_sem_chaves_ocultas(self):
        self._make("ALM-3", warehouse_status="SEPARADO")
        response = self._request("GET", f"{BASE}/warehouse/export?format=csv")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("relatorio_operacional_almoxarifado.csv", response.headers["content-disposition"])
        linhas = response.content.decode("utf-8-sig").splitlines()
        self.assertEqual(linhas[0], "Proposta;Cliente;Status almox.;Obra/Site;Lote;Necessita")
        self.assertEqual(linhas[1], "ALM-3;Cliente;Separado;Site;L1;Sim")
        self.assertEqual(self._request("GET", f"{BASE}/warehouse/export?format=pdf").status_code, 422)

    def test_expedicao_e_galvanizacao(self):
        self._post = lambda url, body: self._ok(self._request("POST", url, json=body))
        proposta = self._liberar_para_producao("GAL-1")
        atual = self._ok(self._request("GET", f"/api/v1/proposals/{proposta}"))
        iniciada = self._post(f"/api/v1/production/proposals/{proposta}/start", {"version": atual["version"]})
        pronta = self._post(f"/api/v1/production/proposals/{proposta}/complete-items", {"version": iniciada["version"]})
        carga = self._post("/api/v1/galvanization/loads", {"driver_name": "Ze", "items": [{"proposal_item_id": pronta["items"][0]["id"], "sent_quantity": "2.0000"}]})
        self._set(proposta, lot="L7")

        corpo = self._relatorio("galvanization", lote="l7")
        (linha,) = corpo["rows"]
        self.assertEqual((linha["proposta"], linha["lote"], linha["load_id"], linha["carga_id"], linha["proposal_id"]), ("GAL-1", "L7", carga["id"], carga["id"], proposta))
        self.assertEqual((linha["peso_enviado"], linha["peso_pendente"]), ("7", "7"))
        self.assertEqual(linha["status_carga"], "Aguardando liberação")
        cartoes = {c["title"]: (c["value"], c["row_indexes"]) for c in corpo["cards"]}
        self.assertEqual(len(cartoes), 6)
        self.assertEqual(cartoes["Cargas abertas"], ("1", [0]))
        self.assertEqual(cartoes["Kg enviados"], ("7", [0]))
        self.assertEqual(cartoes["Kg retornados"], ("0", []))

        carga = self._post(f"/api/v1/galvanization/loads/{carga['id']}/release", {"version": carga["version"]})
        atual = self._ok(self._request("GET", f"/api/v1/galvanization/loads/{carga['id']}"))
        self._post(f"/api/v1/galvanization/loads/{carga['id']}/returns", {"version": atual["version"], "proposal_ids": [proposta], "observation": "Retorno"})
        expedicao = self._relatorio("expedition")
        (linha,) = expedicao["rows"]
        self.assertEqual((linha["proposta"], linha["total_itens"], linha["itens_pendentes"]), ("GAL-1", 1, "2"))
        self.assertEqual([c["title"] for c in expedicao["cards"]], ["Entregues completas", "Entregues parciais", "Pendentes entrega", "Itens pendentes", "Kg entregue atual"])

    def _consultas(self, url):
        executed = []

        def count(*_args):
            executed.append(1)

        engine = get_engine().sync_engine
        event.listen(engine, "before_cursor_execute", count)
        try:
            corpo = self._ok(self._request("GET", url))
        finally:
            event.remove(engine, "before_cursor_execute", count)
        return len(executed), corpo

    def test_galvanizacao_agrupa_por_carga_e_consultas_nao_crescem(self):
        proposta = self._make("GQ-1", items=4)
        liberada = self._ok(self._request("POST", f"/api/v1/proposals/{proposta}/status", json={"version": 1, "to_area": "PRODUCAO", "to_status": "LIBERADO_PRODUCAO", "reason": "Liberacao"}))
        iniciada = self._ok(self._request("POST", f"/api/v1/production/proposals/{proposta}/start", json={"version": liberada["version"]}))
        pronta = self._ok(self._request("POST", f"/api/v1/production/proposals/{proposta}/complete-items", json={"version": iniciada["version"]}))
        itens = [item["id"] for item in pronta["items"]]

        def carga(*ids):
            body = {"driver_name": "Ze", "items": [{"proposal_item_id": i, "sent_quantity": "2.0000"} for i in ids]}
            return self._ok(self._request("POST", "/api/v1/galvanization/loads", json=body))["id"]

        primeira = carga(itens[0], itens[1])
        com_uma, corpo = self._consultas(f"{BASE}/galvanization")
        self.assertEqual([(r["load_id"], r["peso_enviado"], r["status_galvanizacao"]) for r in corpo["rows"]], [(primeira, "14", "Aguardando retorno")])
        segunda, terceira = carga(itens[2]), carga(itens[3])
        com_tres, corpo = self._consultas(f"{BASE}/galvanization")
        self.assertEqual([r["load_id"] for r in corpo["rows"]], [terceira, segunda, primeira])
        self.assertEqual(com_tres, com_uma)

    def _ok(self, response):
        self.assertLess(response.status_code, 300, response.text)
        return response.json()


@unittest.skipUnless(_integration_enabled(), SKIP)
class ReportsRemanagementTests(WarehouseApiTestCase):
    # cenario de remanejamento confirmado reaproveitado de test_remanagement_rows
    _get = remanagement_rows.RemanagementByRowsTests._get
    _proposal = remanagement_rows.RemanagementByRowsTests._proposal
    _release = remanagement_rows.RemanagementByRowsTests._release
    _produce = remanagement_rows.RemanagementByRowsTests._produce
    _send = remanagement_rows.RemanagementByRowsTests._send
    _return = remanagement_rows.RemanagementByRowsTests._return
    _ready_source = remanagement_rows.RemanagementByRowsTests._ready_source
    _destination = remanagement_rows.RemanagementByRowsTests._destination
    _item_ids = remanagement_rows.RemanagementByRowsTests._item_ids
    _payload = remanagement_rows.RemanagementByRowsTests._payload

    def _post(self, url, body):
        response = self.client.post(url, json=body, headers=self.headers)
        self.assertLess(response.status_code, 300, response.text)
        return response.json()

    def _criar_remanejamento(self):
        items = [("1", "450.400", "2.0000"), ("2", "450.398", "1.0000")]
        source = self._ready_source("REM-A1", items)
        destination = self._destination("REM-B1", items)
        source_items, destination_items = self._item_ids(source), self._item_ids(destination)
        payload = self._payload(destination, [(destination_items["2"], source_items["2"], source["id"], "1.0000")], "rep-op-0001")
        with patch(remanagement_rows.SWITCH, True):
            self._post("/api/v1/shipping/remanagements/confirm", payload)
        return source, destination

    def test_remanejamento_traz_numeros(self):
        source, destination = self._criar_remanejamento()
        corpo = self._get("/api/v1/reports/operational/remanagements")
        linha = corpo["rows"][0]
        self.assertEqual((linha["proposta_origem"], linha["proposta_destino"], linha["numero_item"]), ("REM-A1", "REM-B1", "2"))
        self.assertEqual((linha["source_proposal_id"], linha["destination_proposal_id"]), (source["id"], destination["id"]))
        self.assertEqual((linha["quantidade"], linha["peso_remanejado"], linha["observacao"]), ("1", "3.5", "Entrega antecipada"))
        self.assertEqual((linha["usuario"], linha["codigo_produto"], linha["cliente_destino"]), ("Administrador", "450.398", "Cliente"))
        self.assertEqual([c["value"] for c in corpo["cards"]], ["1", "1", "1", "1", "3.5"])
        self.assertEqual(self._get("/api/v1/reports/operational/remanagements", proposal_id=destination["id"])["total"], 1)
        self.assertEqual(self._get("/api/v1/reports/operational/remanagements", proposal_id=999999)["total"], 0)
        self.assertEqual(self._get("/api/v1/reports/operational/remanagements", proposta="rem-b1")["total"], 1)


if __name__ == "__main__":
    unittest.main()

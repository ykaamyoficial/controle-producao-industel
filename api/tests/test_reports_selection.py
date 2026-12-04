"""Exportacao da selecao das listas: permissoes e recorte por area (F4a-T5)."""

from __future__ import annotations

import unittest

import fitz

from api.tests._warehouse_support import WarehouseApiTestCase, _integration_enabled

CABECALHO = "Proposta;Cliente;Obra/Site;Etapa/Status;Prazo;Peso/Saldo;ID;Tipo;PD / Pedido;Lote"


@unittest.skipUnless(_integration_enabled(), "PostgreSQL integration tests require APP_ENV=test and POSTGRES_TEST_DATABASE_URL.")
class ReportsSelectionTests(WarehouseApiTestCase):
    def _linhas(self, url, headers=None):
        response = self._request("GET", url, headers)
        self.assertEqual(response.status_code, 200, response.text)
        return response.content.decode("utf-8-sig").splitlines()

    def test_exportacao_exige_as_duas_permissoes(self):
        pid = self._make("EXP-1")
        url = f"/api/v1/reports/export/general?ids={pid}&format=csv"
        so_ver = self._seed_user("ver", ["proposals.view"])
        so_exportar = self._seed_user("exp", ["reports.export"])
        ambos = self._seed_user("ambos", ["proposals.view", "reports.export"])
        self.assertEqual(self.client.get(url, headers=so_ver).status_code, 403)
        self.assertEqual(self.client.get(url, headers=so_exportar).status_code, 403)
        linhas = self._linhas(url, ambos)
        self.assertEqual(linhas[0], CABECALHO)
        self.assertTrue(linhas[1].startswith("EXP-1;"))

    def test_area_nao_exporta_o_que_a_lista_nao_mostra(self):
        pid = self._make("EXP-2")  # ainda no Controle Geral
        u = self._seed_user("prod", ["production.view", "reports.export"])
        self.assertEqual(len(self._linhas(f"/api/v1/reports/export/production?ids={pid}", u)), 1)

    def test_toda_area_responde_e_segue_a_ordem_dos_ids(self):
        primeira = self._make("ORD-1", warehouse_status="EM_SEPARACAO")
        segunda = self._make("ORD-2", warehouse_status="EM_SEPARACAO", current_area="PRODUCAO", production_status="INICIADO", has_production_pending=True)
        ids = f"{segunda},{primeira},999999"
        for area in ("general", "partials", "warehouse", "production", "shipping", "galvanization"):
            with self.subTest(area=area):
                linhas = self._linhas(f"/api/v1/reports/export/{area}?ids={ids}")
                self.assertEqual(linhas[0], CABECALHO)
        self.assertEqual([linha.split(";")[0] for linha in self._linhas(f"/api/v1/reports/export/warehouse?ids={ids}")[1:]], ["ORD-2", "ORD-1"])
        producao = self._linhas(f"/api/v1/reports/export/production?ids={ids}")
        self.assertEqual([linha.split(";")[0] for linha in producao[1:]], ["ORD-2"])
        self.assertTrue(producao[1].split(";")[5].endswith(" kg"), producao[1])

    def test_pdf_e_ids_invalidos(self):
        pid = self._make("PDF-1")
        response = self._request("GET", f"/api/v1/reports/export/general?ids={pid}&format=pdf")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("processos_selecionados.pdf", response.headers["content-disposition"])
        texto = "".join(p.get_text() for p in fitz.open(stream=response.content, filetype="pdf"))
        self.assertIn("Processos selecionados", texto)
        self.assertIn("PDF-1", texto)
        for ids in ("", "0", "1,a", "-1", ",".join(["1"] * 501), "9" * 30):
            with self.subTest(ids=ids[:10]):
                self.assertEqual(self._request("GET", f"/api/v1/reports/export/general?ids={ids}").status_code, 422)


if __name__ == "__main__":
    unittest.main()

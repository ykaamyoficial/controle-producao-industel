"""CSV, PDF e rotulos do modulo de relatorios (F4a-T5). Roda sem banco."""

from __future__ import annotations

import unittest

import fitz

from api.app.core.exceptions import ApiError
from api.app.modules.reports.export import csv_bytes, pdf_bytes
from api.app.modules.reports.labels import area_status_label, current_location, status_label


class ReportsExportTests(unittest.TestCase):
    def test_csv_ponto_e_virgula_bom_e_sem_formula(self):
        dados = csv_bytes([("cliente", "Cliente"), ("peso", "Peso")], [{"cliente": "=1+1", "peso": "-2.5"}])
        self.assertTrue(dados.startswith(b"\xef\xbb\xbf"))
        self.assertEqual(dados.decode("utf-8-sig").splitlines(), ["Cliente;Peso", "'=1+1;-2.5"])

    def test_csv_neutraliza_os_outros_inicios_de_formula(self):
        for valor in ("+1", "-1+1", "@a", "\ta", "\ra", "-cmd"):
            with self.subTest(valor=valor):
                texto = csv_bytes([("c", "C")], [{"c": valor}]).decode("utf-8-sig")
                self.assertIn("'" + valor, texto)

    def test_pdf_escapa_html_e_pagina(self):
        linhas = [{"cliente": "<b>A & B"}] + [{"cliente": f"linha-{i}"} for i in range(200)]
        doc = fitz.open(stream=pdf_bytes("Titulo", [("cliente", "Cliente")], linhas), filetype="pdf")
        texto = "".join(p.get_text() for p in doc)
        self.assertIn("<b>A & B", texto)
        self.assertIn("linha-199", texto)
        self.assertGreater(doc.page_count, 1)

    def test_pdf_corta_celula_maior_que_a_pagina(self):
        colunas = [(f"c{i}", f"Coluna {i}") for i in range(10)]
        linhas = [{"c0": "texto longo " * 2000, "c1": "depois"}, {"c0": "ultima"}]
        doc = fitz.open(stream=pdf_bytes("Titulo", colunas, iter(linhas)), filetype="pdf")
        texto = "".join(p.get_text() for p in doc)
        self.assertIn("...", texto)
        self.assertIn("ultima", texto)
        self.assertLessEqual(doc.page_count, 3)

    def test_pdf_para_quando_a_linha_nao_cabe_nem_cortada(self):
        colunas = [(f"c{i}", f"C{i}") for i in range(40)]
        linha = {chave: "texto longo " * 100 for chave, _rotulo in colunas}
        with self.assertRaises(ApiError) as erro:
            pdf_bytes("Titulo", colunas, [linha])
        self.assertEqual(erro.exception.status_code, 422)

    def test_rotulos_e_etapa(self):
        self.assertEqual(current_location({"tipo_processo": "PRINCIPAL", "status_producao": "FINALIZADO_PARCIAL", "status_geral": "EM_PRODUCAO"}), ("PRODUCAO", "Producao", "FINALIZADO_PARCIAL"))
        self.assertEqual(area_status_label("ALMOXARIFADO", "FINALIZADO"), "Entregue")
        self.assertEqual(status_label("PARADO"), "Produção pausada")


if __name__ == "__main__":
    unittest.main()

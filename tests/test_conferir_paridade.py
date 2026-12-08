"""Script de paridade com amostras reais: aqui so com apoio substituido, sem Nomus nem PDF de verdade."""
from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from scripts import conferir_paridade_importacao as script

CLIENTE = "CLIENTE SINTETICO LTDA"


def corpo(quantidade="1800"):
    return {"customer_name": CLIENTE, "items": [{"quantity": quantidade}]}


class ConferirParidadeTests(unittest.TestCase):
    def setUp(self):
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.pasta = Path(pasta.name)
        (self.pasta / "proposta.pdf").write_bytes(b"%PDF-falso")
        self.numeros = self.pasta / "numeros.txt"
        self.numeros.write_text("", encoding="utf-8")
        self.saida = self.pasta / "relatorio.txt"

    def rodar(self, *, desktop=corpo(), api=corpo(), saida=None):
        tela = io.StringIO()
        with patch.object(script, "cadastro_do_desktop", return_value=desktop), \
                patch.object(script, "preparar_pdf", return_value={"cadastro": api}), \
                redirect_stdout(tela), redirect_stderr(tela):
            codigo = script.main(
                ["--pdfs", str(self.pasta), "--numeros", str(self.numeros), "--saida", str(saida or self.saida)]
            )
        return codigo, tela.getvalue()

    def test_recusa_saida_dentro_do_repositorio(self):
        dentro = Path(script.__file__).resolve().parent / "relatorio_paridade_teste.txt"
        codigo, _tela = self.rodar(saida=dentro)
        self.assertEqual(codigo, 2)
        self.assertFalse(dentro.exists())

    def test_saida_0_sem_diferenca(self):
        codigo, tela = self.rodar()
        self.assertEqual(codigo, 0, tela)
        self.assertIn("iguais: 1", tela)

    def test_saida_1_com_diferenca(self):
        codigo, tela = self.rodar(api=corpo("1.8"))
        self.assertEqual(codigo, 1)
        self.assertIn("diferentes: 1", tela)
        self.assertIn("items[0].quantity", self.saida.read_text(encoding="utf-8"))

    def test_tela_so_mostra_totais(self):
        api = {**corpo(), "customer_name": "OUTRO CLIENTE SINTETICO"}
        _codigo, tela = self.rodar(api=api)
        self.assertNotIn("SINTETICO", tela)
        self.assertNotIn("proposta.pdf", tela)
        self.assertIn(CLIENTE, self.saida.read_text(encoding="utf-8"))

    def test_nada_comparado_nao_e_aprovacao(self):
        (self.pasta / "proposta.pdf").unlink()
        codigo, _tela = self.rodar()
        self.assertEqual(codigo, 1)

    def test_falha_de_consulta_nao_vira_recusa_dos_dois(self):
        class Quebrado:
            def get(self, endpoint, params=None):
                raise OSError(f"sem rede para {CLIENTE}")

        def desktop_nomus(cliente, _numero):
            try:
                cliente.get("propostas")
            except OSError:
                return None

        self.numeros.write_text("# lista\nCP 00001\n\n", encoding="utf-8")
        with patch.object(script, "cliente_do_desktop", return_value=Quebrado()), \
                patch.object(script, "abrir_api", return_value=lambda _numero: (None, "nao encontrada")), \
                patch.object(script, "cadastro_nomus_do_desktop", side_effect=desktop_nomus):
            codigo, tela = self.rodar()
        self.assertEqual(codigo, 1)
        self.assertIn("erros: 1", tela)
        self.assertIn("recusados pelos dois: 0", tela)
        self.assertNotIn("SINTETICO", tela)

    def test_api_fora_deste_computador_e_recusada(self):
        with self.assertRaises(ValueError):
            script.abrir_api("https://producao.exemplo.com")


if __name__ == "__main__":
    unittest.main()

"""Script de paridade com amostras reais: aqui so com apoio substituido, sem Nomus nem PDF de verdade."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError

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
        self.numeros.write_text("CP 00001\n", encoding="utf-8")
        self.saida = self.pasta / "relatorio.txt"

    def rodar(self, *, desktop=corpo(), api=corpo(), saida=None, nomus=corpo()):
        tela = io.StringIO()
        with patch.object(script, "cadastro_do_desktop", return_value=desktop), \
                patch.object(script, "preparar_pdf", return_value={"cadastro": api}), \
                patch.object(script, "cliente_do_desktop", return_value=None),                 patch.object(script, "abrir_api", return_value=lambda _numero: (nomus, "")),                 patch.object(script, "cadastro_nomus_do_desktop", return_value=nomus),                 redirect_stdout(tela), redirect_stderr(tela):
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
        self.assertIn("iguais: 2", tela)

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

    def test_cada_fonte_precisa_de_um_igual(self):
        self.numeros.write_text("", encoding="utf-8")
        self.assertEqual(self.rodar()[0], 1)  # so PDF
        self.numeros.write_text("CP 00001\n", encoding="utf-8")
        self.assertEqual(self.rodar(nomus=None)[0], 1)  # numeros todos recusados
        (self.pasta / "proposta.pdf").unlink()
        self.assertEqual(self.rodar()[0], 1)  # so numeros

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
        tela = io.StringIO()
        with patch.object(script, "cliente_do_desktop", return_value=Quebrado()),                 patch.object(script, "abrir_api", return_value=lambda _numero: (None, "nao encontrada")),                 patch.object(script, "cadastro_nomus_do_desktop", side_effect=desktop_nomus),                 patch.object(script, "cadastro_do_desktop", return_value=corpo()),                 patch.object(script, "preparar_pdf", return_value={"cadastro": corpo()}),                 redirect_stdout(tela), redirect_stderr(tela):
            codigo = script.main(["--pdfs", str(self.pasta), "--numeros", str(self.numeros), "--saida", str(self.saida)])
        self.assertEqual(codigo, 1)
        self.assertIn("erros: 1", tela.getvalue())
        self.assertIn("recusados pelos dois: 0", tela.getvalue())
        self.assertNotIn("SINTETICO", tela.getvalue())

    def test_so_proposta_recusada_conta_como_recusa_da_api(self):
        mensagem = ""

        def urlopen(pedido, timeout):
            if pedido.full_url.endswith("/auth/login"):
                resposta = io.BytesIO(b'{"access_token": "t"}')
                resposta.status = 200
                return resposta
            erro = {"error": {"code": "PROPOSAL_IMPORT_NOMUS_FAILED", "message": mensagem}}
            raise HTTPError(pedido.full_url, 422, "x", {}, io.BytesIO(json.dumps(erro).encode()))

        with patch.object(script, "urlopen", urlopen), patch.object(script.getpass, "getpass", return_value="s"),                 patch.dict(script.os.environ, {"PARIDADE_USUARIO": "u"}):
            consultar = script.abrir_api("http://127.0.0.1:8001")
            for mensagem in (
                "A chave da API Nomus foi recusada.",
                "O Nomus limitou temporariamente as consultas.",
                "O Nomus demorou mais que o esperado para responder.",
                "Nao foi possivel consultar o Nomus agora.",
            ):
                with self.subTest(mensagem), self.assertRaises(RuntimeError):
                    consultar("CP 00001")
            for mensagem in (
                "Nenhuma proposta Nomus encontrada para ID 1.",
                "Mais de um pedido Nomus foi encontrado para CP 1.",
                "O pedido retornado nao corresponde a CP 1.",
                "O pedido Nomus nao retornou itens operacionais.",
            ):
                with self.subTest(mensagem):
                    self.assertEqual(consultar("CP 00001"), (None, mensagem))

    def test_diz_de_onde_vem_a_chave_do_desktop(self):
        store = SimpleNamespace(config_path="C:/x/config.json", secret_path="C:/x/segredo.bin")
        tela = io.StringIO()
        with patch.object(script, "NomusApiConfigStore", return_value=store),                 patch.object(script, "NomusApiClient"), redirect_stdout(tela):
            script.cliente_do_desktop()
        self.assertIn("C:/x/config.json", tela.getvalue())
        self.assertIn("C:/x/segredo.bin", tela.getvalue())

    def test_api_fora_deste_computador_e_recusada(self):
        with self.assertRaises(ValueError):
            script.abrir_api("https://producao.exemplo.com")


if __name__ == "__main__":
    unittest.main()

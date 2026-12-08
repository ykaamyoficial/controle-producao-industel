"""Guardas dos anexos do chat usados pela web (F4d-T17).

Mesmas exigencias de banco e mesma massa de usuarios de test_chat_integration."""

from __future__ import annotations

import unittest

from api.tests import test_chat_acoes_permissao as acoes
from api.tests import test_chat_integration as base


@unittest.skipUnless(base._integration_enabled(), "PostgreSQL integration tests require APP_ENV=test and POSTGRES_TEST_DATABASE_URL.")
class ChatAnexoSegurancaTests(unittest.TestCase):
    # Reaproveita o preparo sem herdar (herdar rodaria de novo os testes de origem).
    setUpClass = base.ChatIntegrationTests.__dict__["setUpClass"]
    tearDownClass = base.ChatIntegrationTests.__dict__["tearDownClass"]
    setUp = acoes.ChatAcoesPermissaoTests.setUp
    _seed_users = base.ChatIntegrationTests._seed_users
    _headers = base.ChatIntegrationTests._headers
    _db = acoes.ChatAcoesPermissaoTests._db
    _general_id = acoes.ChatAcoesPermissaoTests._general_id
    _post = acoes.ChatAcoesPermissaoTests._post
    _finalize = acoes.ChatAcoesPermissaoTests._finalize
    _attach = acoes.ChatAcoesPermissaoTests._attach

    def _anexo_do_joao(self) -> tuple[int, int]:
        joao = self._headers("joao")
        message = self._post(joao, self._general_id(joao), body="Segue", message_type="MENSAGEM")
        response = self._attach(joao, message["id"])
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["id"], message["conversation_id"]

    def _baixar(self, username: str, attachment_id: int):
        return self.client.get(f"/api/v1/chat/attachments/{attachment_id}/content", headers=self._headers(username))

    def test_html_svg_e_exe_recusados(self):
        joao = self._headers("joao")
        message = self._post(joao, self._general_id(joao), body="Segue", message_type="MENSAGEM")
        for name, content, mime in (
            ("pagina.html", b"<script>alert(1)</script>", "text/html"),
            ("desenho.svg", b"<svg onload='alert(1)'/>", "image/svg+xml"),
            ("programa.exe", b"MZ\x90\x00", "application/octet-stream"),
            ("relatorio.pdf.exe", b"MZ\x90\x00", "application/pdf"),
        ):
            with self.subTest(name=name):
                response = self.client.post(
                    f"/api/v1/chat/messages/{message['id']}/attachments", files={"file": (name, content, mime)}, headers=joao
                )
                self.assertEqual(response.status_code, 415, response.text)

    def test_conteudo_sai_como_attachment(self):
        attachment_id, _ = self._anexo_do_joao()
        response = self._baixar("joao", attachment_id)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.content, b"conteudo")
        self.assertTrue(response.headers["content-disposition"].startswith("attachment"), response.headers["content-disposition"])

    def test_sem_chat_view_nao_baixa(self):
        attachment_id, _ = self._anexo_do_joao()

        async def _tirar_perfis(session):
            patricia = (await session.execute(acoes.select(acoes.User).where(acoes.User.username == "patricia"))).scalar_one()
            patricia.roles.clear()

        self._db(_tirar_perfis)
        response = self._baixar("patricia", attachment_id)
        self.assertEqual(response.status_code, 403, response.text)

    def test_remover_de_outro_403(self):
        attachment_id, _ = self._anexo_do_joao()
        response = self.client.request(
            "DELETE", f"/api/v1/chat/attachments/{attachment_id}", json={"reason": "nao e meu"}, headers=self._headers("patricia")
        )
        self.assertEqual(response.status_code, 403, response.text)
        self.assertEqual(self._baixar("joao", attachment_id).status_code, 200)

    def test_conteudo_de_finalizada_sem_permissao_403(self):
        attachment_id, conversation_id = self._anexo_do_joao()
        self._finalize(conversation_id)
        response = self._baixar("joao", attachment_id)
        self.assertEqual(response.status_code, 403, response.text)


if __name__ == "__main__":
    unittest.main()

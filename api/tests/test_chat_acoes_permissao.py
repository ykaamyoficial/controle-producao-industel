"""Autoria e visibilidade nas acoes de chat acessadas por ID de mensagem.

Mesmas exigencias de banco e mesma massa de usuarios de test_chat_integration."""

from __future__ import annotations

import asyncio
import os
import tempfile
import unittest

from sqlalchemy import select, update

from api.app.core.config import get_settings
from api.app.database.session import get_sessionmaker
from api.app.modules.auth.models import Permission, Role, User
from api.app.modules.auth.permissions import CHAT_ADMIN
from api.app.modules.chat.models import ChatConversation, ChatMessage
from api.tests import test_chat_integration as base


@unittest.skipUnless(base._integration_enabled(), "PostgreSQL integration tests require APP_ENV=test and POSTGRES_TEST_DATABASE_URL.")
class ChatAcoesPermissaoTests(unittest.TestCase):
    # Reaproveita o preparo sem herdar (herdar rodaria de novo toda a suite de integracao).
    setUpClass = base.ChatIntegrationTests.__dict__["setUpClass"]
    tearDownClass = base.ChatIntegrationTests.__dict__["tearDownClass"]
    _seed_users = base.ChatIntegrationTests._seed_users
    _headers = base.ChatIntegrationTests._headers
    _user_id = base.ChatIntegrationTests._user_id
    _create_proposal = base.ChatIntegrationTests._create_proposal

    def setUp(self):
        storage = tempfile.TemporaryDirectory()
        self.addCleanup(storage.cleanup)
        previous = os.environ.get("CHAT_STORAGE_ROOT")
        os.environ["CHAT_STORAGE_ROOT"] = storage.name
        self.addCleanup(get_settings.cache_clear)
        self.addCleanup(
            lambda: os.environ.pop("CHAT_STORAGE_ROOT", None) if previous is None else os.environ.update(CHAT_STORAGE_ROOT=previous)
        )
        get_settings.cache_clear()
        base.ChatIntegrationTests.setUp(self)

    def _db(self, work):
        async def _run():
            async with get_sessionmaker()() as session:
                result = await work(session)
                await session.commit()
                return result

        return asyncio.run(_run())

    def _general_id(self, headers: dict) -> int:
        items = self.client.get("/api/v1/chat/conversations", headers=headers).json()["items"]
        return next(item["id"] for item in items if item["kind"] == "GERAL")

    def _post(self, headers: dict, conversation_id: int, **payload) -> dict:
        response = self.client.post(f"/api/v1/chat/conversations/{conversation_id}/messages", json=payload, headers=headers)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def _question(self, headers: dict, mentioned: str) -> dict:
        return self._post(
            headers, self._general_id(headers), body="Pode conferir?", message_type="PERGUNTA", mentioned_user_id=self._user_id(mentioned)
        )

    def _finalize(self, conversation_id: int) -> None:
        self._db(lambda s: s.execute(update(ChatConversation).where(ChatConversation.id == conversation_id).values(status="FINALIZADA")))

    def _viewed(self, headers: dict, message_id: int):
        return self.client.post(f"/api/v1/chat/messages/{message_id}/viewed", headers=headers)

    def _attach(self, headers: dict, message_id: int):
        return self.client.post(
            f"/api/v1/chat/messages/{message_id}/attachments", files={"file": ("nota.txt", b"conteudo", "text/plain")}, headers=headers
        )

    def test_so_o_mencionado_marca_vista_e_recebe_a_pergunta(self):
        question = self._question(self._headers("admin"), "joao")

        other = self._viewed(self._headers("patricia"), question["id"])
        self.assertEqual(other.status_code, 403, other.text)
        self.assertNotIn("Pode conferir?", other.text)
        stored = self._db(lambda s: s.get(ChatMessage, question["id"]))
        self.assertIsNone(stored.viewed_at)

        owner = self._viewed(self._headers("joao"), question["id"])
        self.assertEqual(owner.status_code, 200, owner.text)
        self.assertIsNotNone(owner.json()["viewed_at"])

    def test_vista_em_conversa_finalizada_exige_permissao_de_ver(self):
        question = self._question(self._headers("admin"), "joao")
        self._finalize(question["conversation_id"])

        response = self._viewed(self._headers("joao"), question["id"])
        self.assertEqual(response.status_code, 403, response.text)
        self.assertNotIn("Pode conferir?", response.text)

    def test_anexar_exige_autoria_ou_admin_do_chat(self):
        joao = self._headers("joao")
        message = self._post(joao, self._general_id(joao), body="Segue", message_type="MENSAGEM")

        other = self._attach(self._headers("patricia"), message["id"])
        self.assertEqual(other.status_code, 403, other.text)
        author = self._attach(joao, message["id"])
        self.assertEqual(author.status_code, 201, author.text)
        admin = self._attach(self._headers("admin"), message["id"])
        self.assertEqual(admin.status_code, 201, admin.text)

    def test_cancelar_e_reatribuir_em_conversa_finalizada_exigem_permissao_de_ver(self):
        question = self._question(self._headers("joao"), "joao")

        async def _grant_chat_admin(session):
            permission = (await session.execute(select(Permission).where(Permission.code == CHAT_ADMIN))).scalar_one()
            role = Role(code="chat_admin_sem_finalizadas", name="Admin de chat", active=True, system_role=False)
            role.permissions.append(permission)
            patricia = (await session.execute(select(User).where(User.username == "patricia"))).scalar_one()
            patricia.roles.append(role)

        self._db(_grant_chat_admin)
        self._finalize(question["conversation_id"])

        cancel = self.client.post(
            f"/api/v1/chat/messages/{question['id']}/cancel", json={"reason": "nao precisa"}, headers=self._headers("joao")
        )
        self.assertEqual(cancel.status_code, 403, cancel.text)
        reassign = self.client.patch(
            f"/api/v1/chat/messages/{question['id']}/assignee",
            json={"assignee_user_id": self._user_id("patricia"), "reason": "troca de turno"},
            headers=self._headers("patricia"),
        )
        self.assertEqual(reassign.status_code, 403, reassign.text)

    def test_mensagem_repetida_nao_duplica(self):
        joao = self._headers("joao")
        general = self._general_id(joao)
        payload = {"body": "Uma vez", "message_type": "MENSAGEM", "client_message_id": "chave-repetida"}

        first = self._post(joao, general, **payload)
        second = self._post(joao, general, **payload)

        self.assertEqual(first["id"], second["id"])
        listed = self.client.get(f"/api/v1/chat/conversations/{general}/messages", headers=joao).json()
        self.assertEqual(listed["total"], 1)

    def test_linha_do_tempo_informa_avatar_e_chave_do_cliente(self):
        admin = self._headers("admin")
        proposal = self._create_proposal(admin, "CHAT-AVATAR-1")
        self._db(lambda s: s.execute(update(User).where(User.username == "admin").values(avatar_bytes=b"x")))
        url = f"/api/v1/chat/proposals/{proposal['id']}/timeline"
        conversation_id = self.client.get(url, headers=admin).json()["conversation_id"]
        self._post(admin, conversation_id, body="Oi", message_type="MENSAGEM", client_message_id="chave-timeline")

        entry = self.client.get(url, headers=admin).json()["items"][0]
        self.assertTrue(entry["author_avatar_available"])
        self.assertEqual(entry["client_message_id"], "chave-timeline")


if __name__ == "__main__":
    unittest.main()

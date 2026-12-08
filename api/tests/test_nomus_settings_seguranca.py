"""Configuracao do Nomus: a chave entra e nunca mais sai (resposta, erro, log, banco em claro). Sem rede."""
from __future__ import annotations

import asyncio
import logging
import os
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from sqlalchemy import text

from api.app.core.config import get_settings
from api.app.database.session import get_engine
from api.app.modules.nomus_integration import service as nomus_service
from api.tests._warehouse_support import WarehouseApiTestCase, _integration_enabled

CHAVE = "segredo-nomus-de-teste-XPTO-9876"
BASE = "/api/v1/nomus/settings"
ROTAS = (
    ("GET", BASE, None),
    ("PUT", BASE, {"enabled": False, "base_url": "https://nomus.falso/rest"}),
    ("PUT", f"{BASE}/api-key", {"api_key": CHAVE}),
    ("DELETE", f"{BASE}/api-key", None),
    ("POST", f"{BASE}/test-connection", None),
)


@contextmanager
def logs():
    linhas: list[str] = []
    guardar = logging.Handler(logging.DEBUG)
    guardar.emit = lambda registro: linhas.append(registro.getMessage())
    raiz = logging.getLogger()
    nivel = raiz.level
    raiz.addHandler(guardar)
    raiz.setLevel(logging.DEBUG)
    try:
        yield linhas
    finally:
        raiz.removeHandler(guardar)
        raiz.setLevel(nivel)


@unittest.skipUnless(_integration_enabled(), "PostgreSQL de teste nao configurado")
class NomusSettingsSegurancaTests(WarehouseApiTestCase):
    @classmethod
    def setUpClass(cls):
        cls.chave_anterior = os.environ.get("NOMUS_ENCRYPTION_KEY")
        os.environ["NOMUS_ENCRYPTION_KEY"] = "cifra-so-de-teste-com-mais-de-32-caracteres"
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        if cls.chave_anterior is None:
            os.environ.pop("NOMUS_ENCRYPTION_KEY", None)
        else:
            os.environ["NOMUS_ENCRYPTION_KEY"] = cls.chave_anterior
        get_settings.cache_clear()

    def _gravado(self) -> str:
        async def go():
            async with get_engine().connect() as conn:
                result = await conn.execute(text("select cast(value as text) from system_metadata where key = 'nomus_api'"))
                return result.scalar_one()

        return asyncio.run(go())

    def test_get_nunca_devolve_a_chave(self):
        with logs() as linhas, patch.object(nomus_service, "_fetch_url_status_code", return_value=200):
            salvo = self._request("PUT", f"{BASE}/api-key", json={"api_key": CHAVE})
            self.assertEqual(salvo.status_code, 200, salvo.text)
            self.assertNotIn(CHAVE, self._gravado())
            respostas = [salvo] + [self._request(m, url, json=corpo) for m, url, corpo in ROTAS if url != f"{BASE}/api-key"]
        self.assertEqual({r.status_code for r in respostas}, {200})
        self.assertEqual(salvo.json()["masked_api_key"], "************9876")
        for resposta in respostas:
            self.assertNotIn(CHAVE, resposta.text)
        self.assertNotIn(CHAVE, "\n".join(linhas))

    def test_422_nao_ecoa_a_chave(self):
        longa = (CHAVE * 100)[:2001]
        with logs() as linhas:
            resposta = self._request("PUT", f"{BASE}/api-key", json={"api_key": longa})
        self.assertEqual(resposta.status_code, 422, resposta.text)
        self.assertNotIn(CHAVE, resposta.text)
        self.assertNotIn(CHAVE, "\n".join(linhas))

    def test_sem_system_admin_403(self):
        comum = self._seed_user("sem-admin", ["proposals.view", "proposals.create"])
        for metodo, url, corpo in ROTAS:
            with self.subTest(metodo=metodo, url=url):
                resposta = self._request(metodo, url, headers=comum, json=corpo)
                self.assertEqual(resposta.status_code, 403, resposta.text)
                self.assertNotIn(CHAVE, resposta.text)


if __name__ == "__main__":
    unittest.main()

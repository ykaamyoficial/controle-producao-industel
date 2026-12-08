"""Lote Nomus preparado no servidor. So Nomus falso."""
from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from api.app.modules.nomus_integration import lote
from api.app.modules.nomus_integration.pipeline.nomus_api_client import NomusApiClientError
from api.tests._warehouse_support import WarehouseApiTestCase, _integration_enabled
from api.tests.test_nomus_import_api import CHAVE, PEDIDO, ClienteFalso, nomus_configurado

ROTA = "/api/v1/proposals/import/nomus/batch"


class ClienteComFalha(ClienteFalso):
    """As `falhas` primeiras consultas levantam `erro`; as seguintes respondem normalmente."""

    def __init__(self, erro, falhas=999):
        super().__init__()
        self.erro, self.falhas = erro, falhas

    def get(self, endpoint, params=None):
        resposta = super().get(endpoint, params)
        if len(self.calls) <= self.falhas:
            raise self.erro
        return resposta


class ClientePorPagina(ClienteFalso):
    """Por pagina: um Event trava a consulta, uma excecao e levantada, uma lista e devolvida."""

    def __init__(self, paginas):
        super().__init__()
        self.paginas = paginas

    def get(self, endpoint, params=None):
        efeito = self.paginas.get((params or {}).get("pagina"))
        if isinstance(efeito, threading.Event):
            efeito.wait(30)
        if isinstance(efeito, Exception):
            raise efeito
        if isinstance(efeito, list):
            return efeito
        return super().get(endpoint, params)


@contextmanager
def lote_falso(cliente, cadastradas=()):
    async def em_uso(_session, numero):
        return numero in cadastradas

    with nomus_configurado(), patch.object(lote, "number_in_use", em_uso), \
            patch.object(lote, "NomusApiClient", lambda **_: cliente):
        yield


def preparar(entradas, cliente, cadastradas=()):
    with lote_falso(cliente, cadastradas):
        return asyncio.run(lote.preparar_lote(None, entradas, batch_id="lote-teste"))


class LoteTests(unittest.TestCase):
    def test_lote_classifica_estados(self):
        saida = preparar(["CP05252", "cp 5252", "4934", "abc", "CP05000"], ClienteFalso(), cadastradas={"4934"})

        self.assertEqual(
            [alvo["state"] for alvo in saida["targets"]],
            ["READY", "DUPLICATE_INPUT", "ALREADY_EXISTS", "INVALID", "NOT_FOUND"],
        )
        self.assertEqual(saida["batch_id"], "lote-teste")
        self.assertIsNone(saida["global_error"])
        pronto = saida["targets"][0]
        self.assertEqual(pronto["raw_input"], "CP05252")
        self.assertEqual(pronto["identifier"], "CP05252")
        self.assertEqual(pronto["cadastro"]["import_metadata"]["batch_id"], "lote-teste")
        self.assertTrue(all(alvo["message"] for alvo in saida["targets"]))
        self.assertTrue(all(alvo["cadastro"] is None for alvo in saida["targets"][1:]))

    def test_ja_cadastrada_nao_consulta_nomus(self):
        cliente = ClienteFalso()
        saida = preparar(["CP05252"], cliente, cadastradas={"CP05252"})
        self.assertEqual(saida["targets"][0]["state"], "ALREADY_EXISTS")
        self.assertEqual(cliente.calls, [])

    def test_erro_de_chave_para_o_lote(self):
        erro = NomusApiClientError("invalid_key", "A chave da API Nomus foi recusada.", status_code=401)
        cliente = ClienteComFalha(erro)
        saida = preparar(["CP05252", "CP05000"], cliente)

        self.assertEqual(saida["global_error"], "A chave da API Nomus foi recusada.")
        self.assertEqual([alvo["state"] for alvo in saida["targets"]], ["FAILED", "FAILED"])
        self.assertEqual({alvo["message"] for alvo in saida["targets"]}, {"A chave da API Nomus foi recusada."})
        self.assertEqual(len(cliente.calls), 1)

    def test_falha_transitoria_repete_3_vezes(self):
        erro = NomusApiClientError("server_error", "Falha temporaria.", status_code=500)
        cliente = ClienteComFalha(erro, falhas=2)
        self.assertEqual(preparar(["CP05252"], cliente)["targets"][0]["state"], "READY")
        self.assertEqual(len(cliente.calls), 3)

        sempre = ClienteComFalha(erro)
        self.assertEqual(preparar(["CP05252"], sempre)["targets"][0]["state"], "FAILED")
        self.assertEqual(len(sempre.calls), 3)

    def test_tempo_esgotado_nao_consulta_e_marca_falha(self):
        cliente = ClienteFalso()
        with patch.object(lote, "TEMPO_MAXIMO_SEGUNDOS", -1):
            saida = preparar(["CP05252"], cliente)
        self.assertEqual(saida["targets"][0]["state"], "FAILED")
        self.assertIn("Tempo", saida["targets"][0]["message"])
        self.assertEqual(cliente.calls, [])

    def test_tempo_esgotado_devolve_o_que_ja_achou_mesmo_com_pagina_travada(self):
        solta = threading.Event()
        try:
            inicio = time.monotonic()
            with patch.object(lote, "TEMPO_MAXIMO_SEGUNDOS", 0.5):
                saida = preparar(["CP05252", "CP05000"], ClientePorPagina({6: solta}))
            self.assertLess(time.monotonic() - inicio, 5)
        finally:
            solta.set()
        achado, resto = saida["targets"]
        self.assertEqual((achado["state"], resto["state"]), ("READY", "FAILED"))
        self.assertIsNotNone(achado["cadastro"])
        self.assertIn("Tempo", resto["message"])

    def test_pagina_inicial_travada_responde_no_prazo(self):
        solta = threading.Event()
        try:
            inicio = time.monotonic()
            with patch.object(lote, "TEMPO_MAXIMO_SEGUNDOS", 0.5):
                saida = preparar(["CP05252"], ClientePorPagina({1: solta}))
            self.assertLess(time.monotonic() - inicio, 5)
        finally:
            solta.set()
        self.assertEqual(saida["targets"][0]["state"], "FAILED")
        self.assertIn("Tempo", saida["targets"][0]["message"])

    def test_falha_em_pagina_vizinha_nao_vira_nao_encontrada(self):
        erro = NomusApiClientError("rate_limited", "O Nomus limitou as requisicoes.", status_code=429)
        # CP05200: pagina estimada 2; a vizinha 3 falha
        alvo = preparar(["CP05200"], ClientePorPagina({3: erro}))["targets"][0]
        self.assertEqual((alvo["state"], alvo["message"]), ("FAILED", "O Nomus limitou as requisicoes."))

        achada = {**PEDIDO, "id": 124, "proposta": "CP 05200"}
        alvo = preparar(["CP05200"], ClientePorPagina({3: erro, 4: [achada]}))["targets"][0]
        self.assertEqual((alvo["state"], alvo["message"]), ("READY", "Dados prontos para conferencia."))

    def test_erro_inesperado_nao_mostra_chave(self):
        with patch.object(logging.getLogger("nomus_batch_import"), "disabled", False), self.assertLogs(level="DEBUG") as logs:
            saida = preparar(["CP05252"], ClienteComFalha(ValueError(f"Invalid header value {CHAVE}")))
        self.assertEqual(saida["targets"][0]["state"], "FAILED")
        self.assertNotIn(CHAVE, json.dumps(saida))
        self.assertNotIn(CHAVE, "\n".join(logs.output))

    def test_resposta_sem_campo_financeiro(self):
        self.assertIn("valorTotal", PEDIDO)
        texto = json.dumps(preparar(["CP05252"], ClienteFalso())).lower()
        for proibido in ("99999", "valortotal", "valorunitario", "desconto", "parcela"):
            self.assertNotIn(proibido, texto)


@unittest.skipUnless(_integration_enabled(), "PostgreSQL de teste nao configurado")
class LoteRotaTests(WarehouseApiTestCase):
    def _lote(self, identificadores, headers=None):
        return self._request("POST", ROTA, headers=headers, json={"identifiers": identificadores})

    def test_prepara_e_reconhece_a_ja_cadastrada(self):
        self._make("CP 05000")
        with nomus_configurado(), patch.object(lote, "NomusApiClient", ClienteFalso):
            resposta = self._lote(["CP05252", "CP05000"])
        self.assertEqual(resposta.status_code, 200, resposta.text)
        self.assertEqual([alvo["state"] for alvo in resposta.json()["targets"]], ["READY", "ALREADY_EXISTS"])
        self.assertTrue(resposta.json()["batch_id"])

    def test_limites_422(self):
        for identificadores in ([], [f"CP{n}" for n in range(21)], ["x" * 81], ["CP1\nCP2"], ["   "]):
            with self.subTest(identificadores=identificadores[:2]):
                self.assertEqual(self._lote(identificadores).status_code, 422)

    def test_sem_nomus_409(self):
        resposta = self._lote(["CP05252"])
        self.assertEqual(resposta.status_code, 409, resposta.text)
        self.assertEqual(resposta.json()["error"]["code"], "PROPOSAL_IMPORT_NOMUS_NOT_CONFIGURED")

    def test_exige_permissao(self):
        headers = self._seed_user("sem-lote", [])
        self.assertEqual(self._lote(["CP05252"], headers=headers).status_code, 403)

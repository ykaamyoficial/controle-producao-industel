"""Consulta Nomus pela API: uma busca por proposta, previa sem produtos, status e segredo. So Nomus falso."""
from __future__ import annotations

import asyncio
import logging
import unittest
from contextlib import contextmanager
from decimal import Decimal
from unittest.mock import AsyncMock, patch
from urllib.request import Request

from api.app.modules.nomus_integration import service as nomus_service
from api.app.modules.nomus_integration.pipeline import nomus_api_client
from api.app.modules.nomus_integration.pipeline.nomus_api_importer import NomusApiImporter
from api.app.modules.nomus_integration.schemas import NomusSettingsOut
from api.app.modules.product_catalog import service as product_catalog_service
from api.app.modules.proposal_import.pipeline.schemas import ImportedProposalData, ImportedProposalItem, StandardProposalImportResult
from api.tests._warehouse_support import WarehouseApiTestCase, _integration_enabled, _item_payload
from api.tests.test_proposals_integration import _proposal_payload

CHAVE = "segredo-nomus-de-teste-123"
URL = "https://nomus.falso/rest"
PEDIDO = {
    "id": 123,
    "proposta": "CP 05252",
    "nomeCliente": "CLIENTE SINTETICO",
    "dataProposta": "19/06/2026",
    "valorTotal": "99999.99",
    "itensProposta": [{"item": "1", "idProduto": 17517, "codigoProduto": "1323", "descricaoProduto": "VIGA", "qtde": "220"}],
}


class ClienteFalso:
    def __init__(self, **_kwargs):
        self.calls: list[str] = []

    def get(self, endpoint, params=None):
        self.calls.append(endpoint)
        if endpoint == "produtos/17517":
            return {"pesoLiquidoUnitario": "2.5"}
        return [PEDIDO] if endpoint == "propostas" and params == {"pagina": 1} else []


class TransporteQueVaza:
    """Erro de rede ou de biblioteca com a chave dentro da mensagem."""

    def __init__(self, erro):
        self.erro = erro

    def get(self, url, *, headers, timeout_seconds):
        raise self.erro(f"Invalid header value {CHAVE} {headers['Authorization']}")


def configuracao(**campos) -> NomusSettingsOut:
    return NomusSettingsOut(
        **{
            "enabled": True, "base_url": URL, "api_key_configured": True, "masked_api_key": None,
            "last_tested_at": None, "last_test_status": None, "last_test_message": None, **campos,
        }
    )


@contextmanager
def nomus_configurado(**campos):
    with patch.object(nomus_service, "load_settings", new=AsyncMock(return_value=configuracao(**campos))), \
            patch.object(nomus_service, "get_decrypted_api_key", new=AsyncMock(return_value=CHAVE)):
        yield


class ImportadorSemBancoTests(unittest.TestCase):
    def test_previa_nao_consulta_produtos(self):
        cliente = ClienteFalso()
        resultado = NomusApiImporter(cliente).fetch_proposal("CP05252")
        self.assertEqual([e for e in cliente.calls if e.startswith("produtos")], [])
        self.assertIsNone(resultado.items[0].unit_weight)

    def test_catalogo_continua_consultando_produtos(self):
        cliente = ClienteFalso()
        with nomus_configurado(), \
                patch.object(product_catalog_service, "NomusApiClient", lambda **_: cliente), \
                patch.object(product_catalog_service, "_upsert_catalog_entry", new=AsyncMock()):
            resolvido = asyncio.run(
                product_catalog_service.resolve_via_nomus_proposal(None, proposal_number="CP05252", codes=["1323"])
            )
        self.assertIn("produtos/17517", cliente.calls)
        self.assertEqual(resolvido["1323"].net_unit_weight, Decimal("2.5000"))

    def test_falha_do_peso_nao_registra_a_chave(self):
        transporte = TransporteQueVaza(ValueError)
        real = nomus_api_client.NomusApiClient
        with nomus_configurado(), \
                patch.object(product_catalog_service, "NomusApiClient", lambda **k: real(transport=transporte, **k)), \
                patch.object(logging.getLogger("product_catalog"), "disabled", False), \
                self.assertLogs(level="DEBUG") as logs:
            resolvido = asyncio.run(
                product_catalog_service.resolve_via_nomus_proposal(None, proposal_number="CP05252", codes=["1323"])
            )
        self.assertEqual(resolvido, {})
        self.assertIn("tipo=ValueError", "\n".join(logs.output))
        self.assertNotIn(CHAVE, "\n".join(logs.output))

    def test_redirecionamento_para_outro_host_nao_leva_a_chave(self):
        handler = nomus_api_client._SameHostRedirect()
        pedido = Request(f"{URL}/propostas", headers={"Authorization": "Basic x"})

        def redirecionar(destino):
            return handler.redirect_request(pedido, None, 302, "Found", {}, destino)

        self.assertIsNone(redirecionar("https://outro.falso/rest/propostas"))
        self.assertIsNone(redirecionar("http://nomus.falso/rest/propostas"))
        self.assertIsNotNone(redirecionar("https://nomus.falso/rest/propostas/"))


@unittest.skipUnless(_integration_enabled(), "PostgreSQL de teste nao configurado")
class NomusImportApiTests(WarehouseApiTestCase):
    def test_criar_proposta_consulta_nomus_uma_vez(self):
        chamadas = []

        def contador(_self, identifier, **_kwargs):
            chamadas.append(identifier)
            itens = [
                ImportedProposalItem(item_number=n, product_code=f"P{n}", description="x", quantity=Decimal("2"), unit_weight=Decimal("1.5"))
                for n in range(1, 21)
            ]
            return StandardProposalImportResult(
                proposal=ImportedProposalData(proposal_number=identifier), items=itens,
                field_confidences={}, overall_confidence=Decimal("1"), warnings=[], errors=[], metadata=None,
            )

        itens = [{**_item_payload(str(n), product_code=f"P{n}"), "unit_weight": None, "total_weight": None} for n in range(1, 21)]
        with nomus_configurado(), patch.object(NomusApiImporter, "fetch_proposal", contador):
            resposta = self._request("POST", "/api/v1/proposals", json=_proposal_payload("CP09001", itens))

        self.assertEqual(resposta.status_code, 201, resposta.text)
        self.assertEqual(len(chamadas), 1)
        self.assertEqual({Decimal(str(i["unit_weight"])) for i in resposta.json()["items"]}, {Decimal("1.5")})
        self.assertEqual({Decimal(str(i["total_weight"])) for i in resposta.json()["items"]}, {Decimal("3")})

    def test_consulta_devolve_cadastro_pronto_sem_dado_financeiro(self):
        with nomus_configurado(), patch.object(nomus_service, "NomusApiClient", ClienteFalso):
            resposta = self._request("POST", "/api/v1/proposals/import/nomus", json={"identifier": "CP05252"})

        self.assertEqual(resposta.status_code, 200, resposta.text)
        corpo = resposta.json()
        self.assertEqual(corpo["cadastro"]["source"], "NOMUS_API")
        self.assertEqual(corpo["cadastro"]["items"][0]["quantity"], "220.0000")
        self.assertEqual(corpo["pendencias"], [])
        self.assertIn("avisos", corpo)
        self.assertIsNone(corpo["prazo_pendente"])
        self.assertNotIn("99999", resposta.text)

    def test_status_nomus(self):
        casos = [
            ({"enabled": False}, "A integracao Nomus esta desativada nas Configuracoes."),
            ({"base_url": ""}, "Configure a URL da API Nomus antes de importar."),
            ({"api_key_configured": False}, "Configure a chave da API Nomus antes de importar."),
            ({}, None),
        ]
        for campos, motivo in casos:
            with self.subTest(motivo=motivo), nomus_configurado(**campos):
                resposta = self._request("GET", "/api/v1/proposals/import/status")
                self.assertEqual(resposta.status_code, 200, resposta.text)
                self.assertEqual(resposta.json(), {"nomus_disponivel": motivo is None, "motivo": motivo})

    def test_status_exige_permissao(self):
        headers = self._seed_user("sem-importar", [])
        self.assertEqual(self._request("GET", "/api/v1/proposals/import/status", headers=headers).status_code, 403)

    def test_erro_nomus_nao_mostra_chave(self):
        real = nomus_api_client.NomusApiClient
        for erro in (OSError, ValueError, RuntimeError):
            transporte = TransporteQueVaza(erro)
            with self.subTest(erro=erro.__name__), nomus_configurado(), \
                    patch.object(nomus_service, "NomusApiClient", lambda **k: real(transport=transporte, **k)), \
                    patch.object(logging.getLogger("nomus_integration"), "disabled", False), \
                    self.assertLogs(level=logging.DEBUG) as logs:
                logging.getLogger("teste").debug("inicio")
                resposta = self._request("POST", "/api/v1/proposals/import/nomus", json={"identifier": "CP05252"})
            self.assertEqual(resposta.status_code, 422, resposta.text)
            self.assertEqual(resposta.json()["error"]["code"], "PROPOSAL_IMPORT_NOMUS_FAILED")
            self.assertNotIn(CHAVE, resposta.text)
            self.assertNotIn(CHAVE, "\n".join(logs.output))

"""Paridade da consulta Nomus (unitaria e em lote) entre desktop e API. So Nomus falso."""
from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest

from api.app.modules.nomus_integration.pipeline.nomus_api_importer import NomusApiImporter as ImportadorApi
from app.services.api_proposal_storage import _proposal_create_payload
from app.services.nomus_api_importer import NomusApiImporter as ImportadorDesktop
from app.services.nomus_batch_import import NomusBatchImportService
from app.services.nomus_batch_persistence import ProposalImportPersistenceService
from tests.paridade_importacao import NomusFalso, cadastro_nomus_do_desktop, diferencas, pagina


def _proposta(numero="CP 05252", raw_id=123, itens=None):
    return {
        "id": raw_id,
        "proposta": numero,
        "dataHoraAbertura": "19/06/2026 00:00:00",
        "nomeCliente": "CLIENTE SINTETICO",
        "obraSite": "OBRA TESTE",
        "pedidoCompraCliente": "OC-1",
        "valorTotal": "99999.99",
        "valorTotalNfe": "99999.99",
        "itensProposta": itens if itens is not None else [
            {
                "item": "1", "codigoProduto": "450.993", "descricaoProduto": "VIGA OPERACIONAL",
                "nomeUnidadeMedida": "UNIDADE", "qtde": "1", "pesoTotal": "63", "valorUnitario": "10.00",
                "valorTotalProdutos": "10.00",
            },
            {"item": "2", "codigoProduto": "450.994", "descricaoProduto": "TUBO", "qtde": "1.800"},
        ],
    }


_SEM_PESO = [{"item": "1", "idProduto": 17517, "codigoProduto": "1323", "descricaoProduto": "VIGA", "qtde": "220"}]


def _longe(endpoint):
    """Alvo na pagina 13: a referencia (pagina 1) esta 600 numeros acima do procurado."""
    respostas = {(endpoint, 1): pagina([_proposta("CP 05852", 700)])}
    respostas.update({(endpoint, numero): pagina([]) for numero in range(2, 13)})
    respostas[(endpoint, 13)] = pagina([_proposta()])
    return respostas


CASOS = {
    "a_por_id": ("123", {("propostas/123", None): _proposta()}),
    "b_pagina_1": ("CP05252", {("propostas", 1): [_proposta()]}),
    "c_longe": ("CP05252", _longe("propostas")),
    "d_so_em_pedidos": ("CP05252", _longe("pedidos")),
    "e_ambiguo": ("CP05252", {("propostas", 1): [_proposta(), _proposta(raw_id=124)]}),
    "f_nao_encontrado": ("CP05252", {("propostas", 1): [_proposta("CP 05000", 5)]}),
    "g_sem_itens": ("CP05252", {("propostas", 1): [_proposta(itens=[])]}),
    "h_financeiro": ("CP05252", {("propostas", 1): [_proposta()]}),
    "i_sem_peso": ("CP05252", {("propostas", 1): [_proposta(itens=_SEM_PESO)]}),
}


def _consultar(importador_cls, caso):
    identificador, respostas = CASOS[caso]
    cliente = NomusFalso(respostas)
    try:
        resultado = importador_cls(cliente).fetch_proposal(identificador).to_dict()
    except Exception as exc:  # a paridade compara tambem o nome da excecao
        return type(exc).__name__, cliente
    # contador da propria busca, nao dado da proposta
    resultado["metadata"]["technical_metadata"].pop("search_pages", None)
    return resultado, cliente


@pytest.mark.parametrize("caso", CASOS)
def test_mesmo_resultado_unitario(caso):
    assert _consultar(ImportadorApi, caso)[0] == _consultar(ImportadorDesktop, caso)[0]


@pytest.mark.parametrize("caso", ["c_longe", "d_so_em_pedidos"])
def test_api_nao_consulta_mais_paginas_que_o_desktop(caso):
    assert len(_consultar(ImportadorApi, caso)[1].calls) <= len(_consultar(ImportadorDesktop, caso)[1].calls)


def test_previa_nao_consulta_produtos():
    chamadas = _consultar(ImportadorApi, "i_sem_peso")[1].calls
    assert [endpoint for endpoint, _ in chamadas if endpoint.startswith("produtos")] == []


@pytest.mark.parametrize("caso", ["a_por_id", "b_pagina_1", "i_sem_peso"])
def test_cadastro_unitario_igual(caso):
    from api.app.modules.proposal_import.cadastro import preparar_cadastro

    identificador, respostas = CASOS[caso]
    desktop = cadastro_nomus_do_desktop(NomusFalso(respostas), identificador)
    resultado = ImportadorApi(NomusFalso(respostas)).fetch_proposal(identificador).to_dict()

    assert desktop is not None
    assert diferencas(desktop, preparar_cadastro(resultado, origem="NOMUS_API")["cadastro"]) == []


def test_lote_igual():
    # Contrato para a F4d-T5: `lote` usa `NomusApiClient` e `number_in_use` do proprio modulo
    # e le a configuracao por `nomus_integration.service`.
    from api.app.modules.nomus_integration import lote

    entradas = ["CP05252", "cp 5252", "4934", "abc"]
    respostas = {("propostas", 1): [_proposta()]}
    ja_cadastrada = lambda numero: "4934" in numero
    servico = NomusBatchImportService(ImportadorDesktop(NomusFalso(respostas)), exists_checker=ja_cadastrada)
    persistencia = ProposalImportPersistenceService(storage=None)
    desktop = []
    for alvo in servico.prepare_batch(entradas, batch_id="lote-teste").targets:
        corpo = None
        if alvo.ready:
            pronto = persistencia.validate_prepared_proposal(alvo.prepared_result, batch_id="lote-teste")
            corpo = _proposal_create_payload(pronto.data, pronto.import_metadata)
        desktop.append((alvo.state.value, corpo))

    async def em_uso(_session, numero):
        return ja_cadastrada(numero)

    async def configuracao(_session):
        from api.app.modules.nomus_integration.schemas import NomusSettingsOut

        return NomusSettingsOut(
            enabled=True, base_url="https://nomus.falso", api_key_configured=True,
            masked_api_key=None, last_tested_at=None, last_test_status=None, last_test_message=None,
        )

    async def chave(_session):
        return "chave-falsa"

    with patch.object(lote, "number_in_use", em_uso), \
            patch.object(lote, "NomusApiClient", lambda **_: NomusFalso(respostas)), \
            patch("api.app.modules.nomus_integration.service.load_settings", configuracao), \
            patch("api.app.modules.nomus_integration.service.get_decrypted_api_key", chave):
        api = asyncio.run(lote.preparar_lote(None, entradas, batch_id="lote-teste"))["targets"]

    assert [alvo["state"] for alvo in api] == [estado for estado, _ in desktop]
    for alvo, (_, corpo) in zip(api, desktop):
        assert diferencas(corpo or {}, alvo["cadastro"] or {}) == []


def test_peso_total_do_item_nao_vira_peso_unitario():
    from api.app.modules.proposal_import.cadastro import preparar_cadastro

    itens = [{"item": "1", "descricaoProduto": "VIGA", "qtde": "6", "pesoTotal": "60"}]
    respostas = {("propostas", 1): [_proposta(itens=itens)]}
    desktop = cadastro_nomus_do_desktop(NomusFalso(respostas), "CP05252")
    resultado = ImportadorApi(NomusFalso(respostas)).fetch_proposal("CP05252").to_dict()

    assert (desktop["items"][0]["unit_weight"], desktop["items"][0]["total_weight"]) == ("10.0000", "60.0000")
    assert diferencas(desktop, preparar_cadastro(resultado, origem="NOMUS_API")["cadastro"]) == []


def _nomus_com_quantidade(quantidade):
    itens = [{"item": "1", "descricaoProduto": "VIGA", "qtde": quantidade}]
    return NomusFalso({("propostas", 1): [_proposta(itens=itens)]})


@pytest.mark.parametrize(
    ("lida", "gravada"),
    [("2,5", "2.5000"), ("0.250", "0.2500"), ("1,125", "1.1250"), ("1.800", "1800.0000")],
)
def test_quantidade_do_nomus_e_mantida(lida, gravada):
    assert cadastro_nomus_do_desktop(_nomus_com_quantidade(lida), "CP05252")["items"][0]["quantity"] == gravada


@pytest.mark.parametrize("lida", ["0", "", "-2", None])
def test_quantidade_invalida_do_nomus_nao_e_gravada(lida):
    assert cadastro_nomus_do_desktop(_nomus_com_quantidade(lida), "CP05252") is None

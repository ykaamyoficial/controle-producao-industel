"""Cadastro pronto montado no servidor (F4d-T3). Sem banco; PDFs sinteticos."""
from __future__ import annotations

import asyncio
import io
import json
import tempfile
from unittest.mock import patch

import fitz
import pytest
from fastapi import UploadFile

from api.app.core.exceptions import ApiError
from api.app.modules.proposal_import import router
from api.app.modules.proposal_import.cadastro import preparar_cadastro
from api.app.modules.proposals.schemas import ProposalCreate


def _pdf(**mudancas):
    """Mesma forma de `ProposalImportResult.to_dict()` do leitor hibrido."""
    dados = {
        "proposal_number": {"value": "CP05228"},
        "client": {"value": "CLIENTE SINTETICO"},
        "site": {"value": "OBRA TESTE"},
        "proposal_date": {"value": "2026-03-01"},
        "delivery_deadline_raw": {"value": "45 DIAS"},
        "items": [{"item_number": 1, "product_code": None, "description": "SUPORTE", "quantity": 2, "weight_kg": 12.5}],
        "warnings": [],
    }
    dados.update(mudancas)
    return dados


def _preparar(resultado, origem="NOMUS_PDF", **kwargs):
    return preparar_cadastro(resultado, origem=origem, **kwargs)


def test_prazo_relativo_vira_data():
    assert _preparar(_pdf())["cadastro"]["deadline_date"] == "2026-04-15"


def test_prazo_nao_definitivo_nao_vai():
    pronto = _preparar(_pdf(delivery_deadline_raw={"value": "a combinar"}))

    assert pronto["cadastro"]["deadline_date"] is None
    assert pronto["prazo_pendente"] == "a combinar"
    assert pronto["cadastro"]["import_metadata"]["observacao"] == "Prazo relativo pendente: a combinar"


def test_prazo_absurdo_fica_pendente_sem_estourar():
    pronto = _preparar(_pdf(delivery_deadline_raw={"value": "99999999 DIAS"}))

    assert pronto["cadastro"]["deadline_date"] is None
    assert pronto["prazo_pendente"] == "99999999 DIAS"


def test_item_sem_peso_fica_nulo_e_avisa():
    item = {"item_number": 1, "description": "SUPORTE", "quantity": 2, "weight_kg": None}
    pronto = _preparar(_pdf(items=[item]))

    assert pronto["cadastro"]["items"][0]["unit_weight"] is None
    assert pronto["cadastro"]["items"][0]["total_weight"] is None
    assert any(aviso.startswith("1 item(ns) permanecem sem peso") for aviso in pronto["avisos"])


def test_pendencias_obrigatorios():
    pronto = _preparar(_pdf(client={"value": None}, items=[]))

    assert pronto["pendencias"] == ["Cliente não preenchido.", "Inclua pelo menos um item."]


def test_quantidade_invalida_nunca_vira_um():
    item = {"item_number": 3, "description": "SUPORTE", "quantity": 0, "weight_kg": 1}
    pronto = _preparar(_pdf(items=[item]))

    assert pronto["cadastro"]["items"][0]["quantity"] is None
    assert pronto["pendencias"] == ["Item 1: quantidade inválida."]


def test_campo_financeiro_recusado():
    item = {"item_number": 1, "description": "SUPORTE", "quantity": 1, "valorTotal": "10.00"}
    with pytest.raises(ValueError):
        _preparar(_pdf(items=[item]))


def test_aviso_com_conteudo_comercial_e_descartado():
    pronto = _preparar(_pdf(warnings=[{"message": "Desconto de R$ 10,00"}]))

    assert "R$" not in json.dumps(pronto, ensure_ascii=False)


def test_metadados_so_chaves_permitidas():
    cadastro = _preparar(_pdf(), nome_arquivo="proposta.pdf", sha256="a" * 64)["cadastro"]

    ProposalCreate.model_validate(cadastro)
    assert cadastro["import_metadata"] == {"origem": "NOMUS_PDF", "nome_arquivo": "proposta.pdf", "hash_sha256": "a" * 64}


def test_nomus_usa_peso_unitario_e_mantem_quantidade_fracionada():
    # O desktop manda o peso TOTAL como unitario e troca quantidade fracionada por 1; a API nao repete isso.
    resultado = {
        "proposal": {"proposal_number": "CP05252", "client": "CLIENTE", "proposal_date": "2026-06-19"},
        "items": [{"item_number": 1, "description": "TUBO", "quantity": "2.5", "unit_weight": "4", "total_weight": "10"}],
        "warnings": [],
    }
    item = _preparar(resultado, origem="NOMUS_API")["cadastro"]["items"][0]

    assert (item["quantity"], item["unit_weight"], item["total_weight"]) == ("2.5000", "4.0000", "10.0000")


def _bytes_pdf() -> bytes:
    documento = fitz.open()
    pagina = documento.new_page()
    linhas = [
        "ORCAMENTO: ETCP 05228", "DATA: 01/03/2026", "DADOS DO CLIENTE", "CLIENTE SINTETICO CNPJ: 00.000.000/0000-00",
        "ITEM COD PROD CLIENTE DESCRICAO DO PRODUTO NCM QTD IPI ICMS PRECO UNITARIO SUB-TOTAL",
        "450.993 - SUPORTE PESO: 12,5 KG", "001 N/A SUPORTE 73089010 2 0 0 R$ 1,00 R$ 2,00", "TOTAL R$ 2,00",
    ]
    for indice, texto in enumerate(linhas):
        pagina.insert_text((30, 50 + indice * 14), texto, fontsize=8)
    return documento.tobytes()


async def _sem_peso_oficial(_session, _cadastro):
    return {}


def _enviar(nome: str) -> dict:
    arquivo = UploadFile(io.BytesIO(_bytes_pdf()), filename=nome)
    with patch.object(router, "_weight_preview", _sem_peso_oficial):
        resposta = asyncio.run(router.import_proposal_pdf(file=arquivo, session=None, _actor=None))
    assert resposta.status_code == 200
    return json.loads(resposta.body)


@pytest.mark.parametrize("relativo", [True, False])
def test_nome_de_arquivo_malicioso_nao_escapa(relativo, tmp_path, monkeypatch):
    area = tmp_path / "temporarios"
    area.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(area))
    nome = "../../fora.pdf" if relativo else str(tmp_path / "fora.pdf")

    corpo = _enviar(nome)

    assert not (tmp_path / "fora.pdf").exists()
    assert list(area.iterdir()) == []
    assert corpo["cadastro"]["import_metadata"]["nome_arquivo"] == "fora.pdf"


def test_fallback_do_leitor_antigo():
    with patch.object(router, "import_nomus_pdf", side_effect=ValueError("recusa simulada")):
        corpo = _enviar("proposta.pdf")

    assert corpo["cadastro"]["proposal_number"] == "CP05228"
    assert any("leitor anterior como fallback" in aviso for aviso in corpo["avisos"])


def test_os_dois_leitores_falham_responde_422():
    arquivo = UploadFile(io.BytesIO(b"nao e um pdf"), filename="proposta.pdf")
    with pytest.raises(ApiError) as erro:
        asyncio.run(router.import_proposal_pdf(file=arquivo, session=None, _actor=None))

    assert erro.value.status_code == 422

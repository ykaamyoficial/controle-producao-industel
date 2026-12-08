"""Cadastro pronto montado no servidor (F4d-T3). Sem banco; PDFs sinteticos."""
from __future__ import annotations

import asyncio
import io
import json
import re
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


def _bytes_pdf(quantidade: str = "2", paginas: int = 1, obra: str = "OBRA TESTE") -> bytes:
    documento = fitz.open()
    pagina = documento.new_page()
    linhas = [
        "ORCAMENTO: ETCP 05228", "DATA: 01/03/2026", "DADOS DO CLIENTE", "CLIENTE SINTETICO CNPJ: 00.000.000/0000-00",
        f"DADOS DA OBRA: {obra}",
        "ITEM COD PROD CLIENTE DESCRICAO DO PRODUTO NCM QTD IPI ICMS PRECO UNITARIO SUB-TOTAL",
        "450.993 - SUPORTE PESO: 12,5 KG", f"001 N/A SUPORTE 73089010 {quantidade} 0 0 R$ 1,00 R$ 2,00", "TOTAL R$ 2,00",
    ]
    for indice, texto in enumerate(linhas):
        pagina.insert_text((30, 50 + indice * 14), texto, fontsize=8)
    for _ in range(paginas - 1):
        documento.new_page()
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


def test_nomus_so_com_peso_total_divide_pela_quantidade():
    resultado = {
        "proposal": {"proposal_number": "CP05252", "client": "CLIENTE", "proposal_date": "2026-06-19"},
        "items": [{"item_number": 1, "description": "TUBO", "quantity": "6", "unit_weight": None, "total_weight": "60"}],
        "warnings": [],
    }
    item = _preparar(resultado, origem="NOMUS_API")["cadastro"]["items"][0]

    assert (item["unit_weight"], item["total_weight"]) == ("10.0000", "60.0000")


def _preparar_arquivo(tmp_path, conteudo: bytes, *, leitor_antigo: bool = False) -> dict:
    caminho = tmp_path / "upload.pdf"
    caminho.write_bytes(conteudo)
    if not leitor_antigo:
        return router.preparar_pdf(caminho, "proposta.pdf")
    with patch.object(router, "import_nomus_pdf", side_effect=ValueError("recusa simulada")):
        return router.preparar_pdf(caminho, "proposta.pdf")


@pytest.mark.parametrize("leitor_antigo", [False, True])
@pytest.mark.parametrize(
    ("lida", "gravada"),
    [("2,5", "2.5000"), ("2.5", "2.5000"), ("0,5", "0.5000"), ("1.234,5", "1234.5000"), ("1.800", "1800.0000")],
)
def test_pdf_nao_corta_quantidade_fracionada(lida, gravada, leitor_antigo, tmp_path):
    pronto = _preparar_arquivo(tmp_path, _bytes_pdf(quantidade=lida), leitor_antigo=leitor_antigo)

    assert [item["quantity"] for item in pronto["cadastro"]["items"]] == [gravada]
    assert pronto["pendencias"] == []
    json.dumps(pronto)  # a resposta da rota precisa ser serializavel


def test_pdf_com_paginas_demais_e_recusado_antes_dos_leitores(tmp_path):
    with patch.object(router, "import_nomus_pdf", side_effect=AssertionError("leu")), \
            patch.object(router, "parse_nomus_pdf_antigo", side_effect=AssertionError("leu")), \
            pytest.raises(ValueError, match="31 páginas; o limite da importação é 30"):
        _preparar_arquivo(tmp_path, _bytes_pdf(paginas=31))


def test_pdf_ja_recusado_pela_contagem_declarada_nao_abre_o_pdfplumber(tmp_path):
    conteudo = _bytes_pdf(paginas=31)
    # contar com o pdfplumber um PDF enorme leva minutos com a trava dos PDFs presa
    with patch.object(router.pdfplumber, "open") as abrir, pytest.raises(ValueError, match="31 páginas"):
        _preparar_arquivo(tmp_path, conteudo)

    abrir.assert_not_called()


def test_pdf_que_declara_menos_paginas_tambem_e_recusado(tmp_path):
    forjado = _bytes_pdf(paginas=50).replace(b"/Count 50", b"/Count 1 ")
    with fitz.open(stream=forjado, filetype="pdf") as documento:
        assert documento.page_count == 1

    with patch.object(router, "import_nomus_pdf", side_effect=AssertionError("leu")), \
            patch.object(router, "parse_nomus_pdf_antigo", side_effect=AssertionError("leu")), \
            pytest.raises(ValueError, match="50 páginas; o limite da importação é 30"):
        _preparar_arquivo(tmp_path, forjado)


def test_pdf_no_limite_de_paginas_e_lido(tmp_path):
    assert _preparar_arquivo(tmp_path, _bytes_pdf(paginas=30))["cadastro"]["proposal_number"] == "CP05228"


def test_upload_grande_nao_e_lido_alem_do_limite():
    conteudo = io.BytesIO(b"x" * (router._MAX_UPLOAD_BYTES + 100))
    with pytest.raises(ApiError) as erro:
        asyncio.run(router.import_proposal_pdf(file=UploadFile(conteudo, filename="a.pdf"), session=None, _actor=None))

    assert erro.value.status_code == 422
    assert conteudo.tell() == router._MAX_UPLOAD_BYTES + 1


_VALOR_EM_DINHEIRO = re.compile(r"R\$\s*\d", re.IGNORECASE)


def test_valor_em_dinheiro_nao_entra_em_campo_livre_metadado_nem_aviso():
    resultado = {
        "proposal": {
            "proposal_number": "CP05252", "client": "CLIENTE R$ 10", "site": "OBRA X FRETE R$ 500,00",
            "proposal_date": "2026-06-19", "deadline_raw": "APOS PAGAMENTO DE R$ 5.000",
            "purchase_order": "OC r$1.234,56", "lot": "L R$\n7", "operational_notes": "SINAL DE R$ 1.000.000,00",
        },
        "items": [{"item_number": 1, "product_code": "R$ 3,00", "description": "TUBO R$ 99,90", "quantity": "1"}],
        "warnings": [{"message": "Prazo apos R$ 5.000"}],
    }
    pronto = _preparar(resultado, origem="NOMUS_API", batch_id="lote-1")
    pdf = _preparar(
        _pdf(delivery_deadline_raw={"value": "APOS PAGAMENTO DE R$ 5.000"}), nome_arquivo="pedido R$ 500,00.pdf"
    )

    for texto in (json.dumps(pronto, ensure_ascii=False), json.dumps(pdf, ensure_ascii=False)):
        assert _VALOR_EM_DINHEIRO.search(texto.replace("\\n", " ")) is None
    assert pronto["cadastro"]["project_name"] == "OBRA X FRETE [valor]"
    assert pdf["cadastro"]["import_metadata"]["observacao"] == "Prazo relativo pendente: APOS PAGAMENTO DE [valor]"


def test_numeros_comuns_ficam_como_vieram():
    descricao = "CHAPA 1.234,50 X 500,00 MM R$ - ASTM A-36 $ 12"
    item = {"item_number": 1, "product_code": "450.993", "description": descricao, "quantity": "1800"}
    cadastro = _preparar(_pdf(site={"value": "BR 101 KM 5,5"}, items=[item]))["cadastro"]

    assert cadastro["project_name"] == "BR 101 KM 5,5"
    assert cadastro["items"][0]["description"] == descricao
    assert (cadastro["items"][0]["product_code"], cadastro["items"][0]["quantity"]) == ("450.993", "1800.0000")


def test_resposta_da_rota_de_pdf_sem_valor_em_dinheiro(tmp_path):
    pronto = _preparar_arquivo(tmp_path, _bytes_pdf(obra="OBRA X FRETE R$ 500,00"))

    assert _VALOR_EM_DINHEIRO.search(json.dumps(pronto, ensure_ascii=False)) is None
    assert pronto["cadastro"]["project_name"] == "OBRA X FRETE [valor]"


def test_resposta_da_rota_nomus_sem_valor_em_dinheiro():
    class Resultado:
        def to_dict(self):
            return {
                "proposal": {"proposal_number": "CP05252", "client": "CLIENTE", "operational_notes": "R$ 800,00"},
                "items": [],
                "warnings": [],
            }

    async def buscar(_session, _identificador):
        return Resultado()

    pedido = router.NomusImportRequest(identifier="CP05252")
    with patch.object(router.nomus_integration_service, "fetch_proposal_from_nomus", buscar):
        resposta = asyncio.run(router.import_proposal_from_nomus(payload=pedido, session=None, _actor=None))

    assert _VALOR_EM_DINHEIRO.search(resposta.body.decode()) is None

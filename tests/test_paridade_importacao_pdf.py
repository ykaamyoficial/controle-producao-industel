"""Paridade da importacao por PDF: o desktop e a API tem de gravar o mesmo cadastro.

PDFs sinteticos gerados aqui; nenhum dado de cliente real.
"""
from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

import fitz
import pytest

from tests.paridade_importacao import cadastro_do_desktop, diferencas

CABECALHO_ITENS = "ITEM COD PROD CLIENTE DESCRICAO DO PRODUTO NCM QTD IPI ICMS PRECO UNITARIO SUB-TOTAL"


def _item(numero: str, nome: str, quantidade: str, peso: str | None = "12,5") -> list[str]:
    titulo = f"450.993 - {nome}" + (f" PESO: {peso} KG" if peso else "")
    return [titulo, f"{numero} N/A {nome} 73089010 {quantidade} 0 0 R$ 1,00 R$ 1,00"]


def _proposta(itens: list[str], *, data: str | None = "01/03/2026", prazo: str = "45 DIAS") -> list[str]:
    return [
        "ORCAMENTO: ETCP 05228",
        *([f"DATA: {data}"] if data else []),
        "DADOS DO CLIENTE",
        "CLIENTE SINTETICO CNPJ: 00.000.000/0000-00",
        "DADOS DA OBRA: OBRA TESTE",
        f"PRAZO DE ENTREGA: {prazo}",
        CABECALHO_ITENS,
        *itens,
        "TOTAL R$ 2,00",
    ]


CASOS = {
    "completa": _proposta(_item("001", "SUPORTE TESTE", "2") + _item("002", "VIGA TESTE", "3", "7")),
    "milhar": _proposta(_item("001", "SUPORTE TESTE", "1.800")),
    "prazo_dias": _proposta(_item("001", "SUPORTE TESTE", "1"), prazo="45 DIAS"),
    "prazo_textual": _proposta(_item("001", "SUPORTE TESTE", "1"), prazo="A COMBINAR"),
    "sem_peso": _proposta(_item("001", "SUPORTE TESTE", "4", None)),
    "sem_data": _proposta(_item("001", "SUPORTE TESTE", "1"), data=None, prazo="A COMBINAR"),
    "sem_texto": [],
    "leitor_antigo": _proposta(_item("001", "SUPORTE TESTE", "2")),
}
RECUSADOS = {"sem_data", "sem_texto"}


def criar_pdf(pasta: Path, linhas: list[str]) -> Path:
    caminho = pasta / "proposta.pdf"
    documento = fitz.open()
    pagina = documento.new_page()
    for indice, texto in enumerate(linhas):
        pagina.insert_text((30, 50 + indice * 14), texto, fontsize=8)
    documento.save(caminho)
    documento.close()
    return caminho


def _leitor_hibrido_recusa(caso: str, alvo: str):
    # Nenhum PDF sintetico faz o hibrido falhar e o antigo ler: a recusa e simulada nos dois lados.
    if caso != "leitor_antigo":
        return nullcontext()
    return patch(alvo, side_effect=ValueError("recusa simulada"))


@pytest.mark.parametrize("caso", CASOS)
def test_paridade_pdf(caso, tmp_path):
    from api.app.modules.proposal_import.router import preparar_pdf

    pdf = criar_pdf(tmp_path, CASOS[caso])
    with _leitor_hibrido_recusa(caso, "app.ui.proposal_import_dialog.import_nomus_pdf_hybrid"):
        desktop = cadastro_do_desktop(pdf)
    with _leitor_hibrido_recusa(caso, "api.app.modules.proposal_import.router.import_nomus_pdf"):
        try:
            api = preparar_pdf(pdf, pdf.name)
        except ValueError:
            api = None

    if caso in RECUSADOS:
        assert desktop is None
        assert api is None or api["pendencias"]
        return
    assert desktop is not None
    assert api["pendencias"] == []
    assert diferencas(desktop, api["cadastro"]) == []
    if caso == "milhar":
        assert api["cadastro"]["items"][0]["quantity"] == "1800.0000"


@pytest.mark.parametrize(
    ("lida", "gravada"),
    [("2,5", "2.5000"), ("2.5", "2.5000"), ("1.234,5", "1234.5000"), ("0,5", "0.5000"), ("1,125", "1.1250")],
)
def test_quantidade_fracionada_e_mantida(lida, gravada, tmp_path):
    from api.app.modules.proposal_import.router import preparar_pdf

    pdf = criar_pdf(tmp_path, _proposta(_item("001", "SUPORTE TESTE", lida)))
    desktop = cadastro_do_desktop(pdf)

    assert desktop["items"][0]["quantity"] == gravada
    assert diferencas(desktop, preparar_pdf(pdf, pdf.name)["cadastro"]) == []


def test_quantidade_zero_nao_e_gravada(tmp_path):
    from api.app.modules.proposal_import.router import preparar_pdf

    pdf = criar_pdf(tmp_path, _proposta(_item("001", "SUPORTE TESTE", "0")))

    assert cadastro_do_desktop(pdf) is None
    assert preparar_pdf(pdf, pdf.name)["pendencias"]


def test_apoio_detecta_diferenca():
    assert diferencas({"items": [{"quantity": "1800"}]}, {"items": [{"quantity": "1.8"}]}) == [
        "items[0].quantity: '1800' != '1.8'"
    ]
    assert diferencas({"items": [{"quantity": "63"}]}, {"items": [{"quantity": "63.0000"}]}) == []

"""Cadastro pronto: o corpo de `POST /proposals` montado a partir do resultado de uma importacao.

Regra unica para PDF, Nomus unitario e lote. Copia o que o desktop grava (`process_form_dialog.apply_import_data`,
`api_proposal_storage._proposal_create_payload` e `nomus_batch_persistence`), menos o que la altera dado em
silencio: quantidade invalida ou fracionada virando 1 e peso total do Nomus gravado como unitario.
Nada financeiro entra: o corpo e montado campo a campo.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

_CHAVES_FINANCEIRAS = {
    "amount", "condicaopagamento", "discount", "financial", "margin", "parcelas", "paymentcondition",
    "percentualdesconto", "price", "subtotal", "totalamount", "totalprice", "unitprice", "unitvalue",
    "valoracrescimo", "valordesconto", "valorparcela", "valortotal", "valortotalfrete", "valortotalprodutos",
    "valorunitario",
}
_TERMOS_COMERCIAIS = (
    "R$", "PRECO", "PREÇO", "VALOR UNITARIO", "VALOR UNITÁRIO", "SUBTOTAL", "ICMS", "IPI", "DIFAL", "FRETE",
    "PAGAMENTO", "DESCONTO",
)
_CASAS = Decimal("0.0001")
_DINHEIRO = re.compile(r"R\$\s*\d+(?:[.,]\d+)*", re.IGNORECASE)


def mascarar_valores(valor: Any) -> Any:
    """Ponto unico: troca "R$ 1.234,56" por "[valor]" em qualquer texto. Numero sem R$ fica como veio."""
    if isinstance(valor, str):
        return _DINHEIRO.sub("[valor]", valor)
    if isinstance(valor, dict):
        return {chave: mascarar_valores(item) for chave, item in valor.items()}
    if isinstance(valor, list):
        return [mascarar_valores(item) for item in valor]
    return valor


def preparar_cadastro(
    resultado: dict,
    *,
    origem: Literal["NOMUS_PDF", "NOMUS_API"],
    nome_arquivo: str | None = None,
    sha256: str | None = None,
    batch_id: str | None = None,
) -> dict:
    """`resultado` e o `to_dict()` do leitor de PDF (hibrido ou antigo) ou de `StandardProposalImportResult`."""
    _recusar_financeiro(resultado)
    padrao = "proposal" in resultado
    dados = resultado["proposal"] if padrao else {chave: _valor(valor) for chave, valor in resultado.items()}
    em_lote = batch_id is not None
    # O desktop so leva pedido, lote e observacoes do Nomus na gravacao em lote.
    leva_pedido = em_lote or origem == "NOMUS_PDF"

    numero = _texto(dados.get("proposal_number")).upper()
    cliente = _texto(dados.get("client"))
    data = _data(dados.get("proposal_date"))
    prazo_texto = _texto(dados.get("deadline_raw" if padrao else "delivery_deadline_raw"))
    prazo = _prazo(prazo_texto, data, dados.get("deadline_days") if em_lote else None)
    prazo_pendente = prazo_texto if prazo_texto and not prazo else None

    pendencias: list[str] = []
    if not numero:
        pendencias.append("Número da proposta não preenchido.")
    if not cliente:
        pendencias.append("Cliente não preenchido.")
    if not data:
        pendencias.append("Data da proposta não preenchida ou inválida.")

    itens, sem_peso = [], 0
    for indice, item in enumerate(resultado.get("items") or [], 1):
        descricao = _texto(item.get("description"))
        quantidade = _decimal(item.get("quantity"))
        if quantidade is not None and quantidade <= 0:
            quantidade = None
        bruto = item.get("unit_weight") if padrao else item.get("weight_kg")
        peso = _decimal(bruto)
        # So o total veio: o unitario sai da divisao. Em lote o desktop grava sem peso.
        if padrao and not em_lote and bruto is None and quantidade:
            total = _decimal(item.get("total_weight"))
            peso = (total / quantidade).quantize(_CASAS) if total is not None else None
        if peso is None:
            sem_peso += 1
        peso = peso or None
        if not descricao:
            pendencias.append(f"Item {indice}: descrição não preenchida.")
        if quantidade is None:
            pendencias.append(f"Item {indice}: quantidade inválida.")
        if peso is not None and peso < 0:
            pendencias.append(f"Item {indice}: peso inválido.")
        itens.append(
            {
                "item_number": _texto(item.get("item_number") or indice),
                "product_code": _texto(item.get("product_code")) or (None if em_lote else "-"),
                "description": descricao,
                "quantity": _numero(quantidade),
                "unit": "un",
                "unit_weight": _numero(peso),
                "total_weight": _numero((quantidade * peso).quantize(_CASAS)) if quantidade and peso else None,
                "produce_internally": None,
                "non_production_reason": None,
                "requires_galvanization": None,
                "notes": None,
            }
        )
    if not itens:
        pendencias.append("Inclua pelo menos um item.")

    cadastro = {
        "proposal_number": numero,
        "customer_name": cliente,
        "project_name": _texto(dados.get("site")) or None,
        "purchase_order": (_texto(dados.get("purchase_order")) or None) if leva_pedido else None,
        "requires_inspection": False,
        "batch_reference": (_texto(dados.get("lot")) or None) if leva_pedido else None,
        "proposal_date": data.isoformat() if data else None,
        "deadline_date": prazo.isoformat() if prazo else None,
        "source": origem,
        "warehouse_status": None,
        "notes": (_texto(dados.get("operational_notes")) or None) if em_lote else None,
        "items": itens,
    }
    metadados = _metadados(
        resultado, origem=origem, nome_arquivo=nome_arquivo, sha256=sha256, batch_id=batch_id,
        prazo_pendente=prazo_pendente, sem_peso=sem_peso,
    )
    if metadados:
        cadastro["import_metadata"] = metadados

    avisos = [_aviso_seguro(aviso) for aviso in resultado.get("warnings") or []]
    if prazo and prazo_texto and _data(prazo_texto) is None:
        avisos.append(f"Prazo '{prazo_texto}' calculado a partir da data da proposta: {prazo:%d/%m/%Y}.")
    if prazo_pendente:
        avisos.append(f"Prazo '{prazo_pendente}' nao foi transferido porque ainda precisa de confirmacao.")
    if sem_peso:
        avisos.append(f"{sem_peso} item(ns) permanecem sem peso; isso nao impede o cadastro nem a movimentacao.")
    return mascarar_valores(
        {
            "cadastro": cadastro,
            "pendencias": pendencias,
            "avisos": list(dict.fromkeys(aviso for aviso in avisos if aviso)),
            "prazo_pendente": prazo_pendente,
        }
    )


def _metadados(resultado, *, origem, nome_arquivo, sha256, batch_id, prazo_pendente, sem_peso) -> dict:
    if batch_id is not None:
        tecnico = resultado.get("metadata") or {}
        dados = {
            "origem": origem,
            "batch_id": batch_id[:64],
            "extraction_method": str(tecnico.get("extraction_method") or "nomus_api")[:80],
            "template_id": str(tecnico.get("template_id") or "")[:80],
            "parser_version": str(tecnico.get("parser_version") or "")[:80],
            "requires_human_review": bool(tecnico.get("requires_human_review")),
            "warning_codes": [
                str(aviso["code"])[:80] for aviso in resultado.get("warnings") or [] if aviso.get("code")
            ][:50],
        }
    elif origem == "NOMUS_PDF":
        observacao = (
            f"Prazo relativo pendente: {prazo_pendente}" if prazo_pendente else "",
            f"Itens sem peso confirmado: {sem_peso}" if sem_peso else "",
        )
        dados = {
            "origem": origem,
            "nome_arquivo": _texto(nome_arquivo),
            "hash_sha256": _texto(sha256).lower(),
            "observacao": "; ".join(parte for parte in observacao if parte)[:500],
        }
    else:
        return {}
    return {chave: valor for chave, valor in dados.items() if valor not in ("", [])}


def _recusar_financeiro(valor: Any, caminho: str = "resultado") -> None:
    if isinstance(valor, dict):
        for chave, item in valor.items():
            if re.sub(r"[^a-z0-9]", "", str(chave).lower()) in _CHAVES_FINANCEIRAS:
                raise ValueError(f"Campo financeiro bloqueado: {caminho}.{chave}.")
            _recusar_financeiro(item, f"{caminho}.{chave}")
    elif isinstance(valor, list):
        for indice, item in enumerate(valor):
            _recusar_financeiro(item, f"{caminho}[{indice}]")


def _aviso_seguro(aviso: Any) -> str:
    texto = _texto(aviso.get("message") if isinstance(aviso, dict) else aviso)
    if any(termo in texto.upper() for termo in _TERMOS_COMERCIAIS):
        return "Conteudo comercial descartado pela camada de seguranca."
    return texto


def _valor(valor: Any) -> Any:
    return valor["value"] if isinstance(valor, dict) and "value" in valor else valor


def _texto(valor: Any) -> str:
    return str(valor or "").strip()


def _data(valor: Any) -> date | None:
    for formato in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(_texto(valor), formato).date()
        except ValueError:
            pass
    return None


def _prazo(texto: str, data_proposta: date | None, dias: Any) -> date | None:
    relativo = re.fullmatch(r"(\d+)\s*DIAS?", texto, flags=re.IGNORECASE)
    try:
        if data_proposta and dias is not None and int(dias) >= 0:
            return data_proposta + timedelta(days=int(dias))
        if data_proposta and relativo:
            return data_proposta + timedelta(days=int(relativo.group(1)))
    except OverflowError:
        return None
    return _data(texto)


def _decimal(valor: Any) -> Decimal | None:
    if valor is None or valor == "":
        return None
    try:
        numero = Decimal(str(valor).replace(",", "."))
        return numero.quantize(_CASAS) if numero.is_finite() else None
    except InvalidOperation:
        return None


def _numero(valor: Decimal | None) -> str | None:
    return None if valor is None else str(valor)

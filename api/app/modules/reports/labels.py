"""Rotulos de status e etapa atual, copiados do desktop sem alterar texto.

Origem: app/services/backend_adapter.py e app/models/fiscal_table_model.py.
"""

from __future__ import annotations

from collections.abc import Mapping


STATUS_LABELS = {
    "": "",
    "AGUARDANDO_LIBERACAO": "Aguardando liberação",
    "NAO_LIBERADO": "Não liberado",
    "LIBERADO_PRODUCAO": "Liberado para produção",
    "EM_PRODUCAO": "Em produção",
    "EM_GALVANIZACAO": "Em galvanização",
    "EM_EXPEDICAO": "Em expedição",
    "ENTREGUE": "Entregue",
    "CANCELADA": "Cancelada",
    "NAO_INICIADO": "Aguardando início",
    "FLUXO_INDEFINIDO": "Fluxo indefinido",
    "ITEM_PENDENTE_FABRICACAO": "Item pendente de fabricação",
    "INICIADO": "Em produção",
    "FINALIZADO": "Produção concluída",
    "FINALIZADO_PARCIAL": "Produzido parcialmente",
    "PARADO": "Produção pausada",
    "AGUARDANDO_ENVIO": "Aguardando montagem de carga",
    "AGUARDANDO_RETORNO": "Aguardando retorno",
    "DISPONIVEL_PARCIAL": "Disponível parcialmente",
    "EM_CARGA": "Em carga",
    "ENVIADO_GALVANIZACAO": "Enviado para galvanização",
    "RETORNO_PARCIAL": "Retorno parcial",
    "RETORNADO": "Retornado",
    "RETORNOU_GALVANIZACAO": "Retornou da galvanização",
    "RETORNOU_PARCIAL": "Retornou parcialmente",
    "EM_SEPARACAO": "Aguardando separação",
    "AGUARDANDO_SEPARACAO_PARCIAL": "Aguardando separação parcial",
    "SEPARACAO_INICIADA": "Em separação",
    "SEPARADO": "Separado para entrega",
    "ENTREGUE_PARCIAL": "Entregue parcialmente",
    "AGUARDANDO_CONFIRMACAO": "Aguardando confirmação",
    "SEM_PARAFUSOS": "Sem almoxarifado",
    "ALMOXARIFADO_ENTREGUE": "Almoxarifado entregue",
    "ALMOXARIFADO_ENTREGUE_PARCIAL": "Almoxarifado entregue parcial",
    "NAO_DEFINIDO": "Não definido",
    "SIM": "Sim",
    "NAO": "Não",
    "PRINCIPAL": "Principal",
    "PARCIAL": "Parcial",
    "SEPARADO_COM_PENDENCIA": "Separado com pendência",
}

AREA_STATUS_LABEL_OVERRIDES = {
    "ALMOXARIFADO": {
        "NAO_DEFINIDO": "Aguardando definição",
        "": "Aguardando definição",
        "AGUARDANDO_CONFIRMACAO": "Aguardando confirmação",
        "EM_SEPARACAO": "Em separação",
        "SEM_PARAFUSOS": "Sem almoxarifado",
        "SEPARADO": "Separado",
        "ALMOXARIFADO_ENTREGUE_PARCIAL": "Entregue parcial",
        "ALMOXARIFADO_ENTREGUE": "Entregue",
        "FINALIZADO": "Entregue",
    },
    "PRODUCAO": {
        "FINALIZADO": "Produção concluída",
        "FINALIZADO_PARCIAL": "Produzido parcialmente",
    },
    "GALVANIZACAO": {
        "RETORNOU_GALVANIZACAO": "Retornou da galvanização",
        "RETORNOU_PARCIAL": "Retornou parcialmente",
        "DISPONIVEL": "Disponível para carga",
    },
    "EXPEDICAO": {
        "ENTREGUE": "Entregue",
        "ENTREGUE_PARCIAL": "Entregue parcial",
    },
}

LOAD_STATUS_LABELS = {
    "AGUARDANDO_LIBERACAO": "Aguardando liberação",
    "LIBERADA_PARA_ENVIO": "Liberada para envio",
    "RETORNO_PARCIAL": "Retorno parcial",
    "RETORNADA_GALVANIZACAO": "Retornada da galvanização",
}

AREA_FINISHED_STATUS = {
    "PRODUCAO": {"FINALIZADO"},
    "GALVANIZACAO": {"RETORNOU_GALVANIZACAO"},
    "EXPEDICAO": {"ENTREGUE"},
    "ALMOXARIFADO": {"ALMOXARIFADO_ENTREGUE", "SEM_PARAFUSOS"},
}

FISCAL_STATUS_LABELS = {
    "FALTA_EMITIR_NOTA_FISCAL": "Falta emitir NF",
    "AGUARDANDO_NF": "CP em processamento",
    "CP_EM_PROCESSAMENTO": "CP em processamento",
    "NF_EM_PROCESSAMENTO": "NF em processamento",
    "DISPONIVEL_PARA_EMISSAO": "Disponível para emitir NF",
    "PENDENCIA_FISCAL_CRITICA": "Pendência fiscal crítica",
    "NOTA_FISCAL_PARCIAL": "NF parcial",
    "NF_PARCIAL": "NF parcial",
    "NOTA_FISCAL_EMITIDA": "NF emitida",
    "NF_EMITIDA": "NF emitida",
    "NF_RETIRADA_CLIENTE": "NF retirada pelo cliente",
    "FISCAL_CANCELADO": "Fiscal cancelado",
    "PENDENTE": "Pendente",
    "PARCIAL": "Parcial",
    "FATURADO": "Faturado",
    "CANCELADO": "Cancelado",
}


def _normalize(status: str | None) -> str:
    return str(status or "").strip().upper()


def status_label(status: str | None) -> str:
    return STATUS_LABELS.get(_normalize(status), status or "")


def area_status_label(area: str, status: str | None) -> str:
    normalized = _normalize(status)
    return AREA_STATUS_LABEL_OVERRIDES.get(area, {}).get(normalized, status_label(normalized))


def load_status_label(status: str | None) -> str:
    normalized = _normalize(status)
    return LOAD_STATUS_LABELS.get(normalized, status_label(normalized))


def fiscal_status_label(status: str | None) -> str:
    return FISCAL_STATUS_LABELS.get(_normalize(status), status or "-")


_AREA_ORDER = (
    ("EXPEDICAO", "Expedicao", "status_expedicao"),
    ("GALVANIZACAO", "Galvanizacao", "status_galvanizacao"),
    ("PRODUCAO", "Producao", "status_producao"),
    ("CONTROLE GERAL", "Controle geral", "status_geral"),
)


def current_location(row: Mapping[str, object]) -> tuple[str, str, str]:
    """(chave da area, nome da area, status) onde a proposta esta."""
    if (row.get("tipo_processo") or "PRINCIPAL") == "PRINCIPAL":
        if (row.get("status_producao") or "") in ("FINALIZADO_PARCIAL", "ITEM_PENDENTE_FABRICACAO"):
            return ("PRODUCAO", "Producao", str(row.get("status_producao")))
    if (row.get("status_expedicao") or "") == "UNIFICADA_PRINCIPAL":
        return ("CONTROLE GERAL", "Controle geral", "UNIFICADA_PRINCIPAL")
    for area_key, area_label, column in _AREA_ORDER:
        status = _normalize(row.get(column))
        if not status:
            continue
        if area_key != "CONTROLE GERAL" and status in AREA_FINISHED_STATUS.get(area_key, set()):
            continue
        if area_key == "EXPEDICAO" and status == "UNIFICADA_PRINCIPAL":
            continue
        return (area_key, area_label, status)
    status = _normalize(row.get("status_geral"))
    return ("CONTROLE GERAL", "Controle geral", status) if status else ("", "", "")

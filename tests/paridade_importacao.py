"""Apoio da prova de paridade da importacao (desktop x API). Sem testes aqui.

O corpo do desktop sai do codigo real do desktop (dialogos + payload do storage);
o servico falso so guarda o que `ProcessFormDialog.save` entregaria.
"""
from __future__ import annotations

import os
from decimal import Decimal, InvalidOperation
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox

from app.services.api_proposal_storage import _proposal_create_payload
from app.services.nomus_api_importer import NomusApiImporter
from app.ui.nomus_api_import_dialog import NomusApiImportDialog
from app.ui.process_form_dialog import ProcessFormDialog
from app.ui.proposal_import_dialog import ProposalImportDialog

_NUMERICOS = {"quantity", "unit_weight", "total_weight"}
_AUSENTE = "<ausente>"


class ServicoFalso:
    def __init__(self):
        self.salvo: tuple[dict, dict | None] | None = None

    def save_process(self, data, process_id=None, import_metadata=None, confirm_inspection_logistics=False):
        self.salvo = (data, import_metadata)
        return 1


def _salvar_pelo_formulario(importador_factory) -> dict | None:
    """Roda `importador -> formulario -> Salvar` e devolve o corpo de POST /proposals (None se recusado)."""
    QApplication.instance() or QApplication([])
    servico = ServicoFalso()
    with patch.object(ProcessFormDialog, "_nomus_api_import_available", return_value=(False, "")), \
            patch("app.ui.process_form_dialog.QMessageBox.warning"), \
            patch("app.ui.process_form_dialog.QMessageBox.question", return_value=QMessageBox.Yes), \
            patch("app.ui.proposal_import_dialog.QMessageBox.warning"):
        importador = importador_factory()
        if importador is None:
            return None
        formulario = ProcessFormDialog(servico)
        if not formulario._transfer_import_dialog_data(importador):
            return None
        formulario.save()
    if servico.salvo is None:
        return None
    return _proposal_create_payload(*servico.salvo)


def cadastro_do_desktop(pdf: Path) -> dict | None:
    def abrir():
        importador = ProposalImportDialog(None, allow_pdf_selection=False)
        return importador if importador.load_pdf(pdf) else None

    return _salvar_pelo_formulario(abrir)


def diferencas(desktop: dict, api: dict) -> list[str]:
    achadas: list[str] = []

    def comparar(caminho: str, chave: str, a: Any, b: Any):
        if isinstance(a, dict) and isinstance(b, dict):
            for nome in sorted({*a, *b}):
                comparar(f"{caminho}.{nome}" if caminho else nome, nome, a.get(nome, _AUSENTE), b.get(nome, _AUSENTE))
        elif isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
            for indice, (x, y) in enumerate(zip(a, b)):
                comparar(f"{caminho}[{indice}]", chave, x, y)
        elif not _igual(chave, a, b):
            achadas.append(f"{caminho}: {a!r} != {b!r}")

    comparar("", "", desktop, api)
    return achadas


def _igual(chave: str, a: Any, b: Any) -> bool:
    if a == b:
        return True
    if chave in _NUMERICOS and a not in (None, _AUSENTE) and b not in (None, _AUSENTE):
        try:
            return Decimal(str(a)) == Decimal(str(b))
        except InvalidOperation:
            return False
    return False


class NomusFalso:
    """Responde por `{(endpoint, pagina): payload}` (pagina None na consulta por ID); o resto vem vazio."""

    def __init__(self, respostas: dict):
        self.respostas = respostas
        self.calls: list[tuple[str, dict | None]] = []

    def get(self, endpoint, params=None):
        self.calls.append((endpoint, params))
        return self.respostas.get((endpoint, (params or {}).get("pagina")), [])


def pagina(propostas: list[dict]) -> list[dict]:
    """Pagina cheia (50 registros) como a do Nomus: completa com pedidos que nunca casam com a busca."""
    enchimento = [{"id": 900000 + indice, "proposta": f"ZZ {indice + 1:05d}"} for indice in range(50 - len(propostas))]
    return [*propostas, *enchimento]


def cadastro_nomus_do_desktop(cliente: NomusFalso, identificador: str) -> dict | None:
    configuracao = SimpleNamespace(
        load_settings=lambda: SimpleNamespace(enabled=True, base_url="https://nomus.falso", api_key_configured=True)
    )

    def abrir():
        consulta = NomusApiImportDialog(
            None, config_store=configuracao, importer_factory=lambda: NomusApiImporter(cliente), synchronous=True,
            initial_identifier=identificador,
        )
        consulta.start_lookup()
        if not consulta.preview_payload:
            return None
        return ProposalImportDialog(
            None, initial_data=consulta.preview_payload, standard_result=consulta.standard_result,
            source_label="Origem dos dados", allow_pdf_selection=False,
        )

    return _salvar_pelo_formulario(abrir)

"""Editar proposta com a tabela travada nao manda "itens": nenhum item pode ser tocado."""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from app.services.api_proposal_storage import OfficialProposalApiStorage


def _salvar(data: dict) -> MagicMock:
    proposals = MagicMock()
    proposals.get_proposal.return_value = {"version": 1, "items": [{"id": 5, "version": 1, "active": True}]}
    proposals.update_proposal.return_value = {"id": 1}
    storage = OfficialProposalApiStorage.__new__(OfficialProposalApiStorage)
    storage._client = lambda: (MagicMock(), proposals, "tok")
    with patch("app.services.api_proposal_storage._proposal_update_payload", return_value={}):
        storage.save_process(data, 1)
    return proposals


def test_sem_itens_nao_mexe_nos_itens():
    proposals = _salvar({"cliente": "C"})

    assert not proposals.delete_item.called
    assert not proposals.update_item.called
    assert not proposals.create_item.called


def test_lista_vazia_explicita_ainda_remove():
    _salvar({"cliente": "C", "itens": []}).delete_item.assert_called_once_with("tok", 5)

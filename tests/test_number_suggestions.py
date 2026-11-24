"""Linha "Voce quis dizer" do estado vazio das listas (Controle Geral/Almoxarifado/..., Inspecao, Logistica)."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent))  # test_logistics_desktop importa os vizinhos sem pacote

from PySide6.QtWidgets import QApplication, QMessageBox

from app.integrations.api.proposals_client import ProposalsApiClient
from app.services.api_proposal_storage import OfficialProposalApiStorage
from app.ui import inspection_page as inspection_module
from app.ui import logistics_page as logistics_module
from app.ui.components import number_suggestions as bar_module
from app.ui.components.empty_state import EmptyState
from app.ui.inspection_page import InspectionPage
from app.ui.logistics_page import LogisticsPage
from app.ui.process_page import ProcessPage
from tests.test_control_general_pagination import FakeGeneralService
from tests.test_inspection_desktop import FakeInspectionApi, FakeService as InspectionService
from tests.test_logistics_desktop import FakeLogisticsApi, FakeService as LogisticsService, _sync_worker
from tests.test_process_batch_selection import _run_synchronously


class Suggesting:
    """Servico de teste: devolve sugestoes fixas (ou falha) e guarda os textos pedidos."""

    def __init__(self, numbers=("CP 05252", "CP 05253"), error=None):
        self.numbers, self.error, self.asked = list(numbers), error, []

    def number_suggestions(self, text):
        self.asked.append(text)
        if self.error:
            raise self.error
        return self.numbers


def _texts(bar):
    return [button.text() for button in bar.buttons]


class _Qt(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        patcher = patch.object(bar_module, "start_worker", _run_synchronously)
        patcher.start()
        self.addCleanup(patcher.stop)


class NumberSuggestionsBarTests(_Qt):
    def _empty(self):
        empty = EmptyState("Nada", "")
        self.picked = []
        return empty, empty.suggestions

    def test_shows_buttons_only_after_the_pause_and_click_picks_without_applying_anything(self):
        empty, bar = self._empty()
        service = Suggesting()
        empty.suggest_numbers(empty, service, " CP 5259 ", self.picked.append)
        self.assertTrue(bar._timer.isActive())  # pausa de digitacao: ainda nada pedido
        self.assertEqual(service.asked, [])
        bar._timer.stop()
        bar._fire()
        self.assertEqual(service.asked, ["CP 5259"])
        self.assertEqual(_texts(bar), ["CP 05252", "CP 05253"])
        self.assertFalse(bar.isHidden())
        self.assertEqual(self.picked, [])  # nunca aplica sozinha
        bar.buttons[1].click()
        self.assertEqual(self.picked, ["CP 05253"])

    def test_does_not_ask_for_text_that_is_not_a_number(self):
        empty, bar = self._empty()
        service = Suggesting()
        for text in ("", "acme", "CP 52", "lote 3"):
            empty.suggest_numbers(empty, service, text, self.picked.append)
            self.assertFalse(bar._timer.isActive(), text)
        bar._fire()
        self.assertEqual(service.asked, [])
        self.assertTrue(bar.isHidden())

    def test_service_without_the_method_is_ignored(self):
        empty, bar = self._empty()
        empty.suggest_numbers(empty, object(), "CP 5259", self.picked.append)
        self.assertFalse(bar._timer.isActive())

    def test_endpoint_failure_is_silent(self):
        empty, bar = self._empty()
        with patch.object(QMessageBox, "exec") as exec_, patch.object(QMessageBox, "warning") as warning, patch.object(QMessageBox, "critical") as critical:
            empty.suggest_numbers(empty, Suggesting(error=RuntimeError("fora do ar")), "CP 5259", self.picked.append)
            bar._timer.stop()
            bar._fire()
            for box in (exec_, warning, critical):
                box.assert_not_called()
        self.assertTrue(bar.isHidden())
        self.assertEqual(bar.buttons, [])

    def test_same_text_does_not_clear_nor_ask_again(self):
        empty, bar = self._empty()
        service = Suggesting()
        empty.suggest_numbers(empty, service, "CP 5259", self.picked.append)
        bar._timer.stop()
        bar._fire()
        first_buttons = list(bar.buttons)
        empty.suggest_numbers(empty, service, " CP 5259 ", self.picked.append)  # refresh da lista, mesmo texto
        self.assertEqual(bar.buttons, first_buttons)  # nao apagou (nao pisca)
        self.assertFalse(bar.isHidden())
        self.assertFalse(bar._timer.isActive())  # nada agendado: nenhum GET repetido
        self.assertEqual(service.asked, ["CP 5259"])
        empty.suggest_numbers(empty, service, "CP 5260", self.picked.append)  # texto mudou: limpa e pede de novo
        self.assertEqual(bar.buttons, [])
        bar._timer.stop()
        bar._fire()
        self.assertEqual(service.asked, ["CP 5259", "CP 5260"])

    def test_same_text_asks_again_after_a_failure(self):
        empty, bar = self._empty()
        service = Suggesting(error=RuntimeError("fora do ar"))
        empty.suggest_numbers(empty, service, "CP 5259", self.picked.append)
        bar._timer.stop()
        bar._fire()
        self.assertEqual(service.asked, ["CP 5259"])
        empty.suggest_numbers(empty, service, "CP 5259", self.picked.append)
        self.assertTrue(bar._timer.isActive())  # tentativa nova

    def test_late_failure_of_an_old_request_does_not_reset_the_newer_one(self):
        empty, bar = self._empty()
        service = Suggesting()
        errors = []
        with patch.object(bar_module, "start_worker", lambda _o, _op, _ok, on_error, **_k: errors.append(on_error)):
            empty.suggest_numbers(empty, service, "CP 5259", self.picked.append)
            bar._timer.stop()
            bar._fire()  # pedido velho em voo
            empty.suggest_numbers(empty, service, "CP 5260", self.picked.append)  # texto mudou
            errors[0](RuntimeError("tarde"))
            self.assertEqual(bar._asked, ("CP 5260", service))  # a falha atrasada nao zera o pedido novo
            empty.suggest_numbers(empty, service, "CP 5260", self.picked.append)
            self.assertTrue(bar._timer.isActive() and bar._pending is not None)  # segue agendado uma vez, sem repetir
            bar._timer.stop()
            bar._fire()
            errors[1](RuntimeError("falhou"))
            self.assertIsNone(bar._asked)  # falha do pedido corrente libera nova tentativa

    def test_stale_answer_is_discarded_and_at_most_five_are_shown(self):
        empty, bar = self._empty()
        empty.suggest_numbers(empty, Suggesting(numbers=[f"CP 0{n}" for n in range(5260, 5268)]), "CP 5259", self.picked.append)
        bar._timer.stop()
        stale = bar._token
        bar._fire()
        self.assertEqual(len(bar.buttons), 5)
        bar._arrived(stale, ["CP 99999"], self.picked.append)  # resposta de um pedido anterior
        self.assertNotIn("CP 99999", _texts(bar))
        empty.suggest_numbers(empty, Suggesting(), "", self.picked.append)  # nova busca limpa a linha
        self.assertTrue(bar.isHidden())


class ListsShowSuggestionsTests(_Qt):
    def test_process_page_suggests_and_picking_searches_the_number(self):
        service = FakeGeneralService(total=3)
        service.number_suggestions = Suggesting().number_suggestions
        page = ProcessPage(service, "CONTROLE GERAL", "Controle Geral")
        with patch("app.ui.process_page.start_worker", side_effect=_run_synchronously):
            page.refresh()
            page.search.setText("CP 5259")
            self.assertEqual(page.proxy.rowCount(), 0)
            bar = page.empty_state.suggestions
            bar._timer.stop()
            bar._fire()
            self.assertEqual(_texts(bar), ["CP 05252", "CP 05253"])
            self.assertEqual(page.search.text(), "CP 5259")  # sugerir nao troca a busca
            bar.buttons[0].click()
        self.assertEqual(page.search.text(), "CP 05252")
        self.assertEqual(service.page_calls[-1][0]["text"], "CP 05252")

    def test_process_page_without_number_text_does_not_ask(self):
        service = FakeGeneralService(total=3)
        asked = Suggesting()
        service.number_suggestions = asked.number_suggestions
        page = ProcessPage(service, "CONTROLE GERAL", "Controle Geral")
        with patch("app.ui.process_page.start_worker", side_effect=_run_synchronously):
            page.refresh()
            page.search.setText("zzzz")
        page.empty_state.suggestions._fire()
        self.assertEqual(asked.asked, [])

    def test_inspection_page(self):
        service = InspectionService(FakeInspectionApi([]))
        service.number_suggestions = Suggesting().number_suggestions
        with patch.object(inspection_module, "start_worker", _sync_worker):
            page = InspectionPage(service)
            page.search.setText("5259")
            page._debounce.stop()
            page.refresh()
        bar = page.empty_state.suggestions
        bar._timer.stop()
        bar._fire()
        self.assertEqual(_texts(bar), ["CP 05252", "CP 05253"])
        bar.buttons[0].click()
        self.assertEqual(page.search.text(), "CP 05252")

    def test_logistics_page_logs_tab(self):
        service = LogisticsService(FakeLogisticsApi(logs=[]))
        service.number_suggestions = Suggesting().number_suggestions
        with patch.object(logistics_module, "start_worker", _sync_worker):
            page = LogisticsPage(service)
            page.search.setText("5259")
            page._debounce.stop()
            page.refresh()
        bar = page.empty_state.suggestions
        bar._timer.stop()
        bar._fire()
        self.assertEqual(_texts(bar), ["CP 05252", "CP 05253"])


class ClientChainTests(unittest.TestCase):
    def test_client_get_with_encoded_query(self):
        client = MagicMock()
        client.get.return_value.data = [{"proposal_number": "CP 05252", "key": "CP5252"}]
        self.assertEqual(ProposalsApiClient(client).number_suggestions("tok", "CP 5259")[0]["key"], "CP5252")
        client.get.assert_called_once_with("/api/v1/proposals/number-suggestions?q=CP+5259", access_token="tok")

    def test_storage_returns_the_official_numbers_and_closes_the_client(self):
        storage = OfficialProposalApiStorage.__new__(OfficialProposalApiStorage)
        http, proposals = MagicMock(), MagicMock()
        proposals.number_suggestions.return_value = [{"proposal_number": "CP 05252", "key": "CP5252"}, {"key": "x"}]
        storage._client = lambda: (http, proposals, "tok")
        self.assertEqual(storage.number_suggestions("5259"), ["CP 05252"])
        http.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()

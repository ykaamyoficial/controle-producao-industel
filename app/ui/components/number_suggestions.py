"""Linha "Você quis dizer: CP 05252  CP 05253" do estado vazio das listas (D3, D8 do plano de busca por número).

Nunca aplica nada sozinha: cada sugestão é um botão e o clique chama `on_pick(numero)`. Qualquer falha do
endpoint (rede, permissão, serviço sem o método) deixa a linha escondida, sem diálogo e sem quebrar a lista.
"""

from __future__ import annotations

from typing import Callable

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QGridLayout, QLabel, QVBoxLayout, QWidget

from app.ui.background_worker import start_worker
from app.ui.components.modern_button import ModernButton

MAX_SUGGESTIONS = 5
PER_ROW = 3
DEBOUNCE_MS = 350


class NumberSuggestionsBar(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("NumberSuggestions")
        self.buttons: list[ModernButton] = []
        self._token = 0
        self._asked: tuple[str, object] | None = None  # (texto, servico) ja pedido: o mesmo pedido nao pisca nem repete o GET
        self._pending: tuple[QWidget, object, str, Callable[[str], None]] | None = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(DEBOUNCE_MS)
        self._timer.timeout.connect(self._fire)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.caption = QLabel("Você quis dizer:")
        self.caption.setObjectName("EmptyStateDescription")  # mesmo tom discreto da descricao do estado vazio
        self.caption.setAlignment(Qt.AlignCenter)
        self._grid = QGridLayout()
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setSpacing(4)
        self._grid.setAlignment(Qt.AlignHCenter)
        layout.addWidget(self.caption)
        layout.addLayout(self._grid)
        self.setVisible(False)

    def request(self, owner: QWidget, service, text: str, on_pick: Callable[[str], None]) -> None:
        """Pede sugestões para `text` (com pausa de digitação). Texto sem 3 dígitos ou serviço sem o método só limpa."""
        text = (text or "").strip()
        if self._asked is not None and self._asked[0] == text and self._asked[1] is service:
            return
        self.set_suggestions([], on_pick)
        self._pending = None
        self._asked = None
        if sum(character.isdigit() for character in text) < 3 or not callable(getattr(service, "number_suggestions", None)):
            self._timer.stop()
            return
        self._asked = (text, service)
        self._pending = (owner, service, text, on_pick)
        self._timer.start()

    def _fire(self) -> None:
        if self._pending is None:
            return
        owner, service, text, on_pick = self._pending
        token = self._token
        asked = self._asked
        start_worker(
            owner,
            lambda: service.number_suggestions(text),
            lambda numbers: self._arrived(token, numbers, on_pick),
            lambda _exc: self._failed(asked),
            operation_name="number_suggestions",
        )

    def _failed(self, asked: tuple[str, object] | None) -> None:
        """Falhou: o proximo pedido do mesmo texto tenta de novo, a menos que ja haja um pedido mais novo."""
        if self._asked is asked:
            self._asked = None

    def _arrived(self, token: int, numbers, on_pick: Callable[[str], None]) -> None:
        if token == self._token:
            self.set_suggestions([str(number) for number in (numbers or [])][:MAX_SUGGESTIONS], on_pick)

    def set_suggestions(self, numbers: list[str], on_pick: Callable[[str], None]) -> None:
        self._token += 1
        for button in self.buttons:
            self._grid.removeWidget(button)
            button.deleteLater()
        self.buttons = []
        for index, number in enumerate(numbers):
            button = ModernButton(number, variant="ghost")
            button.setToolTip(f"Buscar {number}")
            button.setAccessibleName(f"Buscar {number}")
            button.clicked.connect(lambda _checked=False, n=number: on_pick(n))
            self._grid.addWidget(button, index // PER_ROW, index % PER_ROW)
            self.buttons.append(button)
        self.setVisible(bool(self.buttons))

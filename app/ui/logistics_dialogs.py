from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any, Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QScrollArea,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.services.inspection_service import STAGE_LABELS as INSPECTION_STAGE_LABELS
from app.services.logistics_service import LOG_STAGE_LABELS, STALE_ERROR_CODES, inspection_confirmation_proposals
from app.ui.background_worker import start_worker
from app.ui.components.badge_delegate import BADGE_ROLE, BadgeColumnDelegate
from app.ui.components.date_quick_field import local_today
from app.ui.components.detail_widgets import (
    EM_DASH,
    STEP_CURRENT,
    STEP_DONE,
    STEP_PENDING,
    CountTabWidget,
    FlowTrail,
    kv_grid,
    make_panel,
    stat_block,
)
from app.ui.components.dialog_shell import dialog_footer, dialog_header, dialog_layout, set_notice_kind, set_validation_state
from app.ui.components.modern_button import ModernButton
from app.ui.components.path_field import open_path
from app.ui.components.status_badge import StatusBadge
from app.ui.date_edit_dialog import DateEditDialog
from app.ui.date_warnings import handle_date_warning
from app.ui.dialog_utils import style_dialog_from_parent
from app.services.proposal_number_key import number_search_matches
from app.ui.inspection_dialogs import _read_only_table, days_text, fit_to_screen, format_date, format_moment, scrolled
from app.ui.logistics_progress import RecordLogProgressDialog
from app.ui.styles import STATUS_BADGE_COLORS, _contrast_text, _is_dark

# Categoria de cor (STATUS_BADGE_COLORS) de cada etapa do LOG e de cada situacao de proposta.
LOG_STAGE_CATEGORY = {"reservada": "waiting", "docs": "attention", "aprovada": "done", "entregue": "final_done"}
ITEM_STATUS = {
    "ok": ("No LOG", "done"),
    "pendente": ("Inclusão pendente", "attention"),
    "reprovada": ("Inclusão reprovada", "danger"),
}
TRAIL_NODES = ("Data reservada", "Documentação enviada", "Aprovada para entrega")
TRAIL_POSITION = {"reservada": 1, "docs": 2, "aprovada": 3}
DATE_FORMAT = "%d/%m/%Y"
LOG_CODE_RE = re.compile(r"^LOG\d+$")
ELIGIBLE_EMPTY_TEXT = "Nenhuma proposta elegível no momento. Ela precisa estar fora de outro LOG."


def category_colors(category: str, palette: dict) -> tuple[str, str]:
    """(fundo, texto) do selo de uma categoria, na paleta ativa."""
    colors = STATUS_BADGE_COLORS["escuro" if _is_dark(palette.get("bg", "#ffffff")) else "claro"]
    background = colors[category]
    return background, _contrast_text(background)


def log_stage_label(stage: str) -> str:
    return LOG_STAGE_LABELS.get(stage, stage or EM_DASH)


def log_stage_colors(stage: str, palette: dict) -> tuple[str, str]:
    return category_colors(LOG_STAGE_CATEGORY.get(stage, "neutral"), palette)


def parse_date(text: str, what: str) -> str:
    """DD/MM/AAAA digitado -> AAAA-MM-DD da API. Levanta ValueError (mensagem pronta) se vazia ou invalida."""
    text = text.strip()
    if not text:
        raise ValueError(f"Informe a {what}.")
    try:
        return datetime.strptime(text, DATE_FORMAT).date().isoformat()
    except ValueError:
        raise ValueError(f"{what.capitalize()} inválida. Use DD/MM/AAAA.") from None


def date_text(value: date) -> str:
    return value.strftime(DATE_FORMAT)


def as_date(value: Any) -> date | None:
    """Data ISO da API (AAAA-MM-DD...) em date; vazio vira None."""
    return date.fromisoformat(str(value)[:10]) if value else None


def _scroll_body(root: QVBoxLayout) -> QVBoxLayout:
    """Corpo rolável do formulário: o cabeçalho e o rodapé ficam fixos, só o miolo rola."""
    body = QWidget()
    layout = QVBoxLayout(body)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(12)
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.NoFrame)
    scroll.setWidget(body)
    root.addWidget(scroll, 1)
    return layout


def inspection_text(p: dict) -> str:
    """Situação da inspeção de um pedido: "DOC BIM em mãos" ou "Inspeção: <etapa>"."""
    if p.get("inspection_finished"):
        return "DOC BIM em mãos"
    stage = p.get("inspection_stage")
    return f"Inspeção: {INSPECTION_STAGE_LABELS.get(stage, stage)}" if stage else "Sem inspeção"


def proposal_entry_text(p: dict) -> str:
    text = f"{p.get('proposal_number', '')}  {p.get('customer_name', '')}  ({p.get('pd_code') or EM_DASH})"
    if p.get("state"):
        text = f"{text}  {p['state']}"
    return f"{text}  ·  {inspection_text(p)}"


def without_doc_text(count: int) -> str:
    return f"{count} {'pedido' if count == 1 else 'pedidos'} ainda sem DOC BIM."


def ask_inspection_confirmation(parent, proposals: list[dict]) -> bool:
    """Pergunta com os pedidos sem DOC BIM do 409. True se "Incluir mesmo assim"; cancelar não faz nada."""
    lines = "\n".join(f"• {p.get('proposal_number') or EM_DASH} ({p.get('customer_name') or EM_DASH}): {inspection_text(p)}" for p in proposals)
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Question)
    box.setWindowTitle("Pedidos sem DOC BIM")
    box.setText("Estes pedidos ainda não têm DOC BIM em mãos. Incluir no LOG mesmo assim?")
    box.setInformativeText(lines)
    confirm = box.addButton("Incluir mesmo assim", QMessageBox.AcceptRole)
    cancel = box.addButton("Cancelar", QMessageBox.RejectRole)
    box.setDefaultButton(cancel)
    box.exec()
    return box.clickedButton() is confirm


def path_value(path: str) -> QWidget:
    """Caminho salvo: só o nome do arquivo ou da pasta, "Abrir" ao lado; o caminho inteiro fica na dica."""
    box = QWidget()
    row = QHBoxLayout(box)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(8)
    name = re.split(r"[\\/]+", path.strip().rstrip("\\/"))[-1] or path
    label = QLabel(name)
    label.setObjectName("ValueLabel")
    label.setToolTip(path)
    label.setTextInteractionFlags(Qt.TextSelectableByMouse)
    row.addWidget(label)
    open_button = ModernButton("Abrir", None, variant="ghost")
    open_button.setToolTip("Abrir o arquivo ou a pasta")
    open_button.clicked.connect(lambda _=False: open_path(path, box))
    row.addWidget(open_button)
    row.addStretch(1)
    return box


class _Checklist(QScrollArea):
    """Lista de caixas de marcacao com id; `checked_ids()` devolve os marcados."""

    selection_changed = Signal()

    def __init__(self, empty_text: str, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setMinimumHeight(120)
        self.setMaximumHeight(220)
        self._empty_text = empty_text
        self.boxes: list[tuple[QCheckBox, int]] = []
        self.set_entries([])

    def set_entries(self, entries: list[tuple[int, str]]) -> None:
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(6)
        self.boxes = []
        for entry_id, text in entries:
            box = QCheckBox(text)
            box.toggled.connect(lambda _=False: self.selection_changed.emit())
            layout.addWidget(box)
            self.boxes.append((box, int(entry_id)))
        if not entries:
            empty = QLabel(self._empty_text)
            empty.setWordWrap(True)
            layout.addWidget(empty)
        layout.addStretch(1)
        self.setWidget(body)

    def set_visible_ids(self, visible: set[int]) -> None:
        for box, entry_id in self.boxes:
            box.setHidden(entry_id not in visible)

    def checked_ids(self) -> list[int]:
        return [entry_id for box, entry_id in self.boxes if box.isChecked()]


class _DetailDialog(QDialog):
    """Base das janelas de detalhe: carrega pela API, redesenha com a resposta,
    bloqueia os botoes durante uma acao e mostra o erro da API no painel.
    `changed` fica True se algo foi gravado, para a lista recarregar."""

    changed_signal = Signal()

    def __init__(self, service, data: dict, parent=None, *, can_edit: bool | None = None, start_action: str | None = None):
        super().__init__(parent)
        self._start_action = start_action  # metodo a disparar quando o detalhe terminar de carregar
        self.service = service
        self.api = service.logistics_service()
        self.data: dict = dict(data)
        self.can_edit = bool(service.can_edit("logistics")) if can_edit is None else bool(can_edit)
        self.changed = False
        self._busy = False
        self._tab_index = 0
        self._notice = ""
        self._content: QWidget | None = None
        self._tabs: CountTabWidget | None = None
        self.error_label: QLabel | None = None  # o primeiro aviso da tela; os demais abas espelham o texto
        self._notice_labels: list[QLabel] = []
        self.action_buttons: list[ModernButton] = []
        self._offered: list = []  # handlers dos botoes realmente oferecidos no ultimo _render
        self.setMinimumSize(760, 480)
        fit_to_screen(self, 1040, 640)
        style_dialog_from_parent(self, parent)
        self._root = dialog_layout(self)

    # ---- dados -----------------------------------------------------------
    def _fetch(self) -> dict:
        raise NotImplementedError

    def _build(self) -> QWidget:
        raise NotImplementedError

    def _reload(self) -> None:
        start_worker(self, self._fetch, self._apply, self._show_error)

    def _apply(self, detail: dict) -> None:
        self._busy = False
        self.data = dict(detail)
        self._render()
        action, self._start_action = self._start_action, None
        handler = getattr(self, action) if action else None
        if handler is not None and handler in self._offered:
            self._submit(handler)

    def _show_error(self, exc: Exception) -> None:
        self._busy = False
        for button in self.action_buttons:
            button.setEnabled(True)
        self._start_action = None
        self._set_notice(str(exc))
        if getattr(exc, "error_code", None) in STALE_ERROR_CODES:
            self._reload()

    def _set_notice(self, message: str) -> None:
        self._notice = message
        for label in self._notice_labels:
            label.setText(message)
            label.setVisible(bool(message))

    def _run(
        self,
        operation: Callable[[], Any],
        on_done: Callable[[Any], None] | None = None,
        *,
        confirmed: Callable[[], Any] | None = None,
        inspection: Callable[[], Any] | None = None,
    ) -> None:
        """`confirmed`: a mesma chamada com confirm_dates=true, usada se a API devolver avisos de data
        e o usuario escolher "Marcar mesmo assim". `inspection`: a mesma chamada com
        confirm_inspection=true, usada se a API pedir confirmação de pedidos sem DOC BIM."""
        if self._busy:
            return
        self._busy = True
        self._set_notice("")
        for button in self.action_buttons:
            button.setEnabled(False)

        def failed(exc: Exception) -> None:
            if confirmed is not None or inspection is not None:
                self._busy = False
                for button in self.action_buttons:
                    button.setEnabled(True)
            if confirmed is not None and handle_date_warning(self, exc, lambda: self._run(confirmed, on_done)):
                return
            proposals = inspection_confirmation_proposals(exc) if inspection is not None else None
            if proposals:
                if ask_inspection_confirmation(self, proposals):
                    self._run(inspection, on_done)
                return
            self._show_error(exc)

        start_worker(self, operation, on_done or self._after_action, failed)

    def _after_action(self, detail: dict) -> None:
        self.changed = True
        self.changed_signal.emit()
        self._notice = ""
        self._apply(detail)

    def _invalid(self, message: str, field: QLineEdit | None = None) -> None:
        self._set_notice(message)
        if field is not None:
            set_validation_state(field, "error")
            field.setFocus()

    # ---- tela ------------------------------------------------------------
    def _render(self) -> None:
        if self._content is not None:
            if self._tabs is not None:
                self._tab_index = self._tabs.currentIndex()
            self._root.removeWidget(self._content)
            self._content.setParent(None)
            self._content.deleteLater()
        self.action_buttons = []
        self._offered = []
        self.error_label = None
        self._notice_labels = []
        self._tabs = None
        self._content = self._build()
        self._root.addWidget(self._content, 1)
        self._set_notice(self._notice)

    def _notice_label(self) -> QLabel:
        label = set_notice_kind(QLabel(""), "danger")
        label.setWordWrap(True)
        label.setVisible(False)
        self._notice_labels.append(label)
        if self.error_label is None:
            self.error_label = label
        return label

    def _make_button(self, text: str, icon: str, variant: str, handler: Callable[[], None]) -> ModernButton:
        button = ModernButton(text, icon, variant=variant)
        button.clicked.connect(lambda _=False: self._submit(handler))
        self.action_buttons.append(button)
        self._offered.append(handler)
        return button

    def _submit(self, handler: Callable[[], None]) -> None:
        self._set_notice("")
        try:
            handler()
        except ValueError as exc:
            self._invalid(str(exc))

    def _history_page(self, events: list[dict]) -> QWidget:
        panel, layout = make_panel("Histórico")
        self.history_table = _read_only_table(["Quando", "Quem", "Registro"])
        self.history_table.setRowCount(len(events))
        for row, event in enumerate(events):
            parts = [event.get("text") or ""]
            if event.get("occurred_on"):
                parts.append(f"Aconteceu em {format_date(event['occurred_on'])}.")
            if event.get("reason"):
                parts.append(f"Motivo: {event['reason']}")
            if event.get("note"):
                parts.append(f"Observação: {event['note']}")
            text = " ".join(part for part in parts if part)
            values = [format_moment(event.get("created_at")), event.get("actor_name") or EM_DASH, text]
            for column, value in enumerate(values):
                cell = QTableWidgetItem(value)
                cell.setTextAlignment(Qt.AlignVCenter | Qt.AlignLeft)
                self.history_table.setItem(row, column, cell)
        header = self.history_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        self.history_table.resizeRowsToContents()
        layout.addWidget(self.history_table, 1)
        return panel


class LogDetailDialog(_DetailDialog):
    """Detalhes do LOG: fluxo (data reservada, documentacao, aprovacao),
    propostas (inclusao pendente, remocao com motivo) e historico."""

    def __init__(self, service, log: dict, parent=None, *, can_edit: bool | None = None, start_action: str | None = None):
        super().__init__(service, log, parent, can_edit=can_edit, start_action=start_action)
        self._eligible: list[dict] = []
        self.reason_field: QLineEdit | None = None
        self.items_table = None
        self.checklist: _Checklist | None = None
        self.setWindowTitle(f"LOG {self.data.get('code', '')}")
        self._render()
        self._reload()
        if self.can_edit:
            self._load_eligible()

    def _fetch(self) -> dict:
        return self.api.get_log(int(self.data["id"]))

    def _load_eligible(self) -> None:
        def loaded(result: dict) -> None:
            self._eligible = list(result.get("items") or [])
            self._fill_checklist()

        start_worker(self, lambda: self.api.eligible_proposals(), loaded, lambda _exc: None)

    def _fill_checklist(self) -> None:
        if self.checklist is not None:
            # O servidor recusa proposta de outro estado; sem estado derivavel entra em qualquer LOG.
            log_state = self.data.get("state")
            self.checklist.set_entries(
                [(p["id"], proposal_entry_text(p)) for p in self._eligible if not p.get("state") or p["state"] == log_state]
            )

    @property
    def in_load(self) -> bool:
        return self.data.get("load_id") is not None

    # ---- tela ------------------------------------------------------------
    def _build(self) -> QWidget:
        data = self.data
        stage = data.get("display_stage") or data.get("stage") or ""  # "entregue" quando delivered_on existe
        palette = self.service.palette
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        background, foreground = log_stage_colors(stage, palette)
        self.stage_badge = StatusBadge(log_stage_label(stage), background, foreground)
        self.days_label = QLabel(days_text(data.get("days_in_stage"), long=True, business=data.get("business_days_in_stage")))
        close = ModernButton("Fechar", "close", variant="ghost")
        close.clicked.connect(self.accept)
        report = ModernButton("Gerar relatório", "reports", variant="secondary")
        report.clicked.connect(lambda _=False: self.generate_report())
        secondary = [report]
        primary = []
        if self.can_edit:
            self.edit_dates_button = self._make_button("Editar datas", "edit", "secondary", self.open_edit_dates)
            secondary.insert(0, self.edit_dates_button)
            if data.get("delivered_on"):
                # Entregue: a unica correcao possivel e a data/comprovante da entrega (a API pede motivo se a data mudar).
                self.delivery_button = self._make_button("Corrigir entrega", "edit", "secondary", self.open_delivery)
                secondary.insert(0, self.delivery_button)
            else:
                primary.append(self._make_button("Registrar andamento", "check", "primary", self.open_progress))
        status = [self.stage_badge, self.days_label]
        missing = int(data.get("without_doc_count") or 0)
        if missing:
            status.append(set_notice_kind(QLabel(without_doc_text(missing)), "warning"))
        layout.addWidget(
            dialog_header(
                f"{data.get('code', '')} | {data.get('state', '')}",
                f"Entrega no CD em {format_date(data.get('delivery_date'))} · carregamento em {format_date(data.get('loading_date'))}",
                status=status,
                actions=[*secondary, *primary, close],
            )
        )

        items = list(data.get("items") or [])
        events = list(data.get("events") or [])
        tabs = CountTabWidget()
        tabs.addTab(scrolled(self._summary_page()), "Resumo")
        tabs.addTab(scrolled(self._proposals_page(items)), "Propostas", len(items))
        tabs.addTab(self._history_page(events), "Histórico", len(events))
        tabs.setCurrentIndex(min(self._tab_index, tabs.count() - 1))
        self._tabs = tabs
        layout.addWidget(tabs, 1)
        return content

    def _summary_page(self) -> QWidget:
        data = self.data
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        flow_panel, flow_layout = make_panel("Fluxo do LOG", highlight=True)
        current = TRAIL_POSITION.get(data.get("stage") or "", 1)
        details = [
            format_date(data.get("reserved_date")),
            "NF, XML e BIM" if data.get("nf_link") else "Falta enviar",
            "Tudo ok no portal",
        ]
        color = log_stage_colors(data.get("stage") or "", self.service.palette)[0]
        steps = [
            {
                "name": name,
                "state": STEP_DONE if index < current else STEP_CURRENT if index == current else STEP_PENDING,
                "label": details[index],
                "color": color,
            }
            for index, name in enumerate(TRAIL_NODES)
        ]
        self.trail = FlowTrail()
        self.trail.set_steps(steps)
        flow_layout.addWidget(self.trail)
        layout.addWidget(flow_panel)
        missing = int(data.get("without_doc_count") or 0)
        if missing:
            layout.addWidget(set_notice_kind(QLabel(without_doc_text(missing)), "warning"))

        info, info_layout = make_panel("Dados do LOG")
        info_layout.addLayout(
            kv_grid(
                [
                    ("Código", data.get("code") or EM_DASH),
                    ("Estado", data.get("state") or EM_DASH),
                    ("Data pedida", format_date(data.get("requested_date"))),
                    ("Data reservada", format_date(data.get("reserved_date"))),
                    ("Carregamento no pátio", format_date(data.get("loading_date"))),
                    ("Entrega no CD", format_date(data.get("delivery_date"))),
                ]
            )
        )
        shown = data.get("display_stage") or data.get("stage") or ""
        status, status_layout = make_panel("Situação atual")
        status_layout.addLayout(
            kv_grid(
                [
                    ("Etapa atual", StatusBadge(log_stage_label(shown), *log_stage_colors(shown, self.service.palette))),
                    ("Dias na etapa", days_text(data.get("days_in_stage"), business=data.get("business_days_in_stage"))),
                    ("Propostas", str(data.get("proposal_count", len(data.get("items") or [])))),
                    ("Carga de entrega", data.get("load_code") or EM_DASH),
                    ("Entregue no CD em", format_date(data.get("delivered_on"))),
                    ("Comprovante da entrega", path_value(data["delivery_proof_link"]) if data.get("delivery_proof_link") else EM_DASH),
                    ("NF", path_value(data["nf_link"]) if data.get("nf_link") else EM_DASH),
                    ("XML", path_value(data["xml_link"]) if data.get("xml_link") else EM_DASH),
                    ("BIM", path_value(data["bim_link"]) if data.get("bim_link") else EM_DASH),
                ]
            )
        )
        row = QWidget()
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(12)
        # AlignTop: sem isso o painel mais baixo e esticado pelo vizinho e o titulo sobra no meio.
        row_layout.addWidget(info, 1, Qt.AlignTop)
        row_layout.addWidget(status, 1, Qt.AlignTop)
        layout.addWidget(row)
        layout.addWidget(self._notice_label())
        layout.addStretch(1)
        return page

    def _proposals_page(self, items: list[dict]) -> QWidget:
        palette = self.service.palette
        self._items = items
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        panel, panel_layout = make_panel("Propostas do LOG")
        table = _read_only_table(["Proposta", "Cliente", "PD", "Inspeção", "Situação"])
        table.setSelectionMode(QAbstractItemView.SingleSelection)
        table.setItemDelegateForColumn(4, BadgeColumnDelegate(table))
        table.setRowCount(len(items))
        for row, item in enumerate(items):
            label, category = ITEM_STATUS.get(item.get("status"), (item.get("status") or EM_DASH, "neutral"))
            values = [item.get("proposal_number") or EM_DASH, item.get("customer_name") or EM_DASH, item.get("pd_code") or EM_DASH, inspection_text(item), label]
            for column, value in enumerate(values):
                cell = QTableWidgetItem(value)
                cell.setTextAlignment(Qt.AlignVCenter | (Qt.AlignCenter if column == 4 else Qt.AlignLeft))
                if column == 4:
                    cell.setData(BADGE_ROLE, category_colors(category, palette))
                table.setItem(row, column, cell)
        header = table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Stretch)
        header.setSectionResizeMode(4, QHeaderView.Fixed)
        table.setColumnWidth(4, 190)
        table.itemSelectionChanged.connect(self._sync_item_buttons)
        self.items_table = table
        panel_layout.addWidget(table, 1)
        layout.addWidget(panel, 1)

        self.reason_field = None
        self.checklist = None
        if self.can_edit:
            self.approve_item_button = self._make_button("Aprovar inclusão", "check", "secondary", lambda: self._resolve("ok"))
            self.reject_item_button = self._make_button("Reprovar inclusão", "close", "secondary", lambda: self._resolve("reprovada"))
            self.remove_item_button = self._make_button("Remover proposta", "remove", "secondary", self._remove)
            if self.in_load:
                note = QLabel(f"Este LOG está na carga de entrega {self.data.get('load_code') or ''}. Desfaça a carga para remover propostas.")
                note.setWordWrap(True)
                panel_layout.addWidget(note)
                actions = [self.approve_item_button, self.reject_item_button]
            else:
                panel_layout.addWidget(QLabel("A remoção exige motivo. A proposta volta a ficar disponível e o vínculo antigo fica no histórico."))
                self.reason_field = QLineEdit()
                self.reason_field.setMinimumHeight(34)
                self.reason_field.setPlaceholderText("Motivo da remoção")
                self.reason_field.setAccessibleName("Motivo da remoção")
                panel_layout.addWidget(self.reason_field)
                actions = [self.approve_item_button, self.reject_item_button, self.remove_item_button]
            for button in actions:
                panel_layout.addWidget(button)
            if self.in_load:
                # A API recusa incluir proposta em LOG que ja esta numa carga.
                note = QLabel("LOG em carga não recebe novos pedidos.")
                note.setWordWrap(True)
                layout.addWidget(note)
            else:
                include, include_layout = make_panel("Incluir novos pedidos")
                self.checklist = _Checklist(ELIGIBLE_EMPTY_TEXT)
                include_layout.addWidget(self.checklist)
                include_layout.addWidget(self._make_button("Incluir no LOG", "new", "secondary", self._include))
                layout.addWidget(include)
                self._fill_checklist()
            layout.addWidget(self._notice_label())
        self._sync_item_buttons()
        return page

    # ---- selecao ---------------------------------------------------------
    def selected_item(self) -> dict | None:
        table = self.items_table
        rows = table.selectionModel().selectedRows() if table is not None and table.selectionModel() else []
        if not rows or not 0 <= rows[0].row() < len(self._items):
            return None
        return self._items[rows[0].row()]

    def _sync_item_buttons(self) -> None:
        if not self.can_edit or self._busy:
            return
        item = self.selected_item()
        pending = item is not None and item.get("status") == "pendente"
        self.approve_item_button.setEnabled(pending)
        self.reject_item_button.setEnabled(pending)
        self.remove_item_button.setEnabled(item is not None)

    # ---- acoes -----------------------------------------------------------
    def _log_id(self) -> int:
        return int(self.data["id"])

    def open_edit_dates(self) -> None:
        """Editar datas do LOG: so as que mudaram vao para a API, com o motivo."""
        data, log_id = self.data, self._log_id()
        specs = [
            ("requested_date", "Data pedida"),
            ("reserved_date", "Data reservada"),
            ("loading_date", "Carregamento no pátio"),
            ("delivery_date", "Entrega no CD"),
        ]
        dialog = DateEditDialog(
            self,
            title="Editar datas do LOG",
            subtitle=f"{data.get('code', '')} · altere só o que mudou e diga o motivo",
            dates=[(key, caption, as_date(data.get(key))) for key, caption in specs],
            send=lambda values, reason, _link, confirm: self.api.update_log_dates(log_id, values, reason, confirm),
        )
        if dialog.exec() and dialog.result_data is not None:
            self._after_action(dialog.result_data)

    def open_progress(self) -> None:
        """"Registrar andamento": a etapa atual decide os resultados (documentação, aprovação, entrega)."""
        dialog = RecordLogProgressDialog(self.service, self.data, self)
        if dialog.exec() and dialog.result_data is not None:
            self._after_action(dialog.result_data)
        elif dialog.reloaded:  # a etapa mudou enquanto a janela estava aberta: mostra o LOG atual
            self._apply(dialog.log)

    def open_delivery(self) -> None:
        """Corrige a entrega real no CD + comprovante (so texto). Motivo so ao mudar a data ja gravada."""
        data, log_id = self.data, self._log_id()
        delivered = as_date(data.get("delivered_on"))
        dialog = DateEditDialog(
            self,
            title="Corrigir entrega",
            subtitle=f"{data.get('code', '')} · data em que a carga chegou no CD da Equatorial",
            dates=[("delivered_on", "Entregue no CD em", delivered)],
            send=lambda values, reason, link, confirm: self.api.log_delivery(
                log_id, values["delivered_on"], link, reason or None, confirm_dates=confirm
            ),
            ok_text="Salvar correção",
            only_changed=False,
            shortcuts=True,
            reason_needed=lambda values: delivered is not None and values["delivered_on"] != delivered.isoformat(),
            link=("Link ou caminho do comprovante", data.get("delivery_proof_link") or ""),
        )
        if dialog.exec() and dialog.result_data is not None:
            self._after_action(dialog.result_data)

    def generate_report(self) -> None:
        from app.ui import report_actions  # import tardio: o modulo de relatorios e opcional nesta tela

        report_actions.save_log_report(self, self.data, self.service)

    def _resolve(self, result: str) -> None:
        item = self.selected_item()
        if item is None or item.get("status") != "pendente":
            raise ValueError("Selecione uma proposta com inclusão pendente.")
        if result == "reprovada" and len(self._items) == 1 and not self._confirm_last_removal("Reprovar a última proposta apaga o LOG. Continuar?"):
            return
        self._run(lambda: self.api.resolve_item(self._log_id(), int(item["id"]), result), lambda res: self._after_removal(res, reload_eligible=False))

    def _confirm_last_removal(self, text: str) -> bool:
        answer = QMessageBox.question(self, "Remover última proposta", text, QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        return answer == QMessageBox.Yes

    def _after_removal(self, result: dict, *, reload_eligible: bool = True) -> None:
        """Remover ou reprovar a ultima inclusao apaga o LOG (`log_deleted`): a janela fecha."""
        self.changed = True
        self.changed_signal.emit()
        if reload_eligible:
            self._load_eligible()
        if result.get("log_deleted"):
            self.accept()
            return
        self._notice = ""
        log = result.get("log") if "log_deleted" in result else result  # sem a chave: o proprio LOG
        self._apply(log or self.data)

    def _include(self) -> None:
        ids = self.checklist.checked_ids() if self.checklist is not None else []
        if not ids:
            raise ValueError("Escolha ao menos uma proposta.")

        def done(detail: dict) -> None:
            self._load_eligible()
            self._after_action(detail)

        self._run(
            lambda: self.api.add_proposals(self._log_id(), ids),
            done,
            inspection=lambda: self.api.add_proposals(self._log_id(), ids, confirm_inspection=True),
        )

    def _remove(self) -> None:
        item = self.selected_item()
        if item is None:
            raise ValueError("Selecione a proposta que será removida.")
        reason = self.reason_field.text().strip() if self.reason_field is not None else ""
        if not reason:
            raise ValueError("Informe o motivo da remoção.")
        if len(self._items) == 1 and not self._confirm_last_removal("Esta é a última proposta do LOG. Remover apaga o LOG. Continuar?"):
            return
        self._run(lambda: self.api.remove_item(self._log_id(), int(item["id"]), reason), self._after_removal)


class NewLogDialog(QDialog):
    """Registra o LOG que o portal da Equatorial gerou. Nasce em "Data reservada"."""

    def __init__(self, service, parent=None):
        super().__init__(parent)
        self.service = service
        self.api = service.logistics_service()
        self.created: dict | None = None
        self._busy = False
        self._eligible: list[dict] = []
        self.setWindowTitle("Novo LOG")
        self.setMinimumSize(640, 420)
        fit_to_screen(self, 900, 640)
        style_dialog_from_parent(self, parent)
        root = dialog_layout(self)
        root.addWidget(dialog_header("Novo LOG", "Registre o LOG que o portal gerou"))
        body = _scroll_body(root)

        panel, layout = make_panel("Escolha da data no portal")
        note = QLabel(
            "No portal, escolha a data de entrega. Se estiver disponível, ela fica reservada e o portal gera o código LOG. "
            "Se não, escolha a data disponível mais próxima."
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        today = local_today()
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        _, self.state_field = self._field(grid, 0, 0, "Estado da Equatorial", "Definido pela proposta escolhida")
        self.state_field.setReadOnly(True)  # automatico; so editavel se a proposta escolhida nao tem estado
        _, self.code_field = self._field(grid, 0, 1, "Código LOG (gerado no portal)", "LOG103")
        delivery_default = date_text(today + timedelta(days=25))
        _, self.requested_field = self._field(grid, 1, 0, "Data pedida", "DD/MM/AAAA", delivery_default)
        self.available = QCheckBox("A data pedida estava disponível (ficou reservada)")
        self.available.setChecked(True)
        self.available.toggled.connect(self._toggle_reserved)
        grid.addWidget(self.available, 1, 1, Qt.AlignBottom)
        self.reserved_caption, self.reserved_field = self._field(
            grid, 2, 0, "Data mais próxima (reservada)", "DD/MM/AAAA", delivery_default
        )
        _, self.loading_field = self._field(grid, 3, 0, "Carregamento no pátio Industel", "DD/MM/AAAA", date_text(today + timedelta(days=24)))
        _, self.delivery_field = self._field(grid, 3, 1, "Entrega no CD da Equatorial", "DD/MM/AAAA", delivery_default)
        # A data reservada é a da entrega no CD: acompanha a entrega até o usuário digitar outra.
        self._reserved_edited = False
        self.reserved_field.textEdited.connect(lambda _text: setattr(self, "_reserved_edited", True))
        self.delivery_field.textEdited.connect(self._follow_delivery)
        layout.addLayout(grid)
        self._toggle_reserved(True)
        body.addWidget(panel)

        proposals, proposals_layout = make_panel("Propostas neste LOG")
        self.search = QLineEdit()
        self.search.setPlaceholderText("Filtrar propostas...")
        self.search.setAccessibleName("Filtrar propostas")
        self.search.setMinimumHeight(34)
        self.search.textChanged.connect(self._apply_filter)
        proposals_layout.addWidget(self.search)
        self.checklist = _Checklist(ELIGIBLE_EMPTY_TEXT)
        self.checklist.selection_changed.connect(self._sync_state)
        proposals_layout.addWidget(self.checklist)
        body.addWidget(proposals, 1)

        self.error_label = set_notice_kind(QLabel(""), "danger")
        self.error_label.setWordWrap(True)
        self.error_label.setVisible(False)
        body.addWidget(self.error_label)
        cancel = ModernButton("Cancelar", "close", variant="ghost")
        cancel.clicked.connect(self.reject)
        self.create_button = ModernButton("Registrar LOG", "check", variant="primary")
        self.create_button.clicked.connect(self.submit)
        root.addWidget(dialog_footer(right=[cancel, self.create_button]))
        self.code_field.setFocus()
        start_worker(self, lambda: self.api.eligible_proposals(), self._eligible_loaded, self._eligible_failed)

    def _field(self, grid: QGridLayout, row: int, column: int, caption: str, placeholder: str, value: str = "") -> tuple[QLabel, QLineEdit]:
        cell = QWidget()
        box = QVBoxLayout(cell)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(4)
        label = QLabel(caption)
        box.addWidget(label)
        field = QLineEdit(value)
        field.setPlaceholderText(placeholder)
        field.setMinimumHeight(34)
        field.setAccessibleName(caption)
        box.addWidget(field)
        grid.addWidget(cell, row, column)
        return label, field

    def _follow_delivery(self, text: str) -> None:
        if not self._reserved_edited:
            self.reserved_field.setText(text)

    def _toggle_reserved(self, available: bool) -> None:
        self.reserved_caption.setVisible(not available)
        self.reserved_field.setVisible(not available)

    def _eligible_loaded(self, result: dict) -> None:
        self._eligible = list(result.get("items") or [])
        self._fill_checklist()

    def _eligible_failed(self, exc: Exception) -> None:
        self._fail(str(exc))

    def _fill_checklist(self, *_args) -> None:
        self.checklist.set_entries([(p["id"], proposal_entry_text(p)) for p in self._eligible])
        self._apply_filter()

    def _sync_state(self) -> None:
        """Estado vem da proposta marcada; sem marcacao limpa. Proposta sem estado libera o campo (fallback)."""
        checked = set(self.checklist.checked_ids())
        states = {p["state"] for p in self._eligible if p["id"] in checked and p.get("state")}
        if not checked:
            self.state_field.clear()
        elif states:
            self.state_field.setText(sorted(states)[0])
        self.state_field.setReadOnly(not checked or bool(states))
        self._apply_filter()

    def _apply_filter(self, *_args) -> None:
        """Texto de busca + mesmo estado da selecao (o servidor recusa estados diferentes ou derivavel misturado com sem-estado)."""
        checked = set(self.checklist.checked_ids())
        locked = checked and next((p.get("state") for p in self._eligible if p["id"] in checked), None)
        needle = self.search.text().strip().lower()
        self.checklist.set_visible_ids(
            {
                p["id"]
                for p in self._eligible
                if (not checked or (p.get("state") or None) == (locked or None))
                and (not needle or needle in " ".join(str(p.get(k) or "") for k in ("proposal_number", "customer_name", "pd_code", "project_name", "state")).lower() or number_search_matches(needle, p.get("proposal_number")))
            }
        )

    def payload(self) -> dict[str, Any]:
        """Valida o formulario e monta o corpo de POST /logs. Levanta ValueError com a mensagem."""
        code = self.code_field.text().strip().upper()
        if not LOG_CODE_RE.match(code):
            raise ValueError("O código deve ser LOG seguido de números, ex.: LOG103.")
        state = self.state_field.text().strip().upper()
        if not state:
            raise ValueError("Informe o estado da Equatorial.")
        payload: dict[str, Any] = {
            "code": code,
            "state": state,
            "requested_date": parse_date(self.requested_field.text(), "data pedida"),
            "loading_date": parse_date(self.loading_field.text(), "data de carregamento"),
            "delivery_date": parse_date(self.delivery_field.text(), "data de entrega"),
        }
        if not self.available.isChecked():
            payload["reserved_date"] = parse_date(self.reserved_field.text(), "data reservada")
        ids = self.checklist.checked_ids()
        if not ids:
            raise ValueError("Escolha ao menos uma proposta.")
        payload["proposal_ids"] = ids
        return payload

    def submit(self) -> None:
        if self._busy:
            return
        self.error_label.setVisible(False)
        try:
            payload = self.payload()
        except ValueError as exc:
            self._fail(str(exc))
            return
        self._send(payload)

    def _send(self, payload: dict[str, Any], confirm_dates: bool = False, confirm_inspection: bool = False) -> None:
        body = {**payload, "confirm_dates": True} if confirm_dates else payload
        self._busy = True
        self.create_button.setEnabled(False)
        start_worker(
            self,
            lambda: self.api.create_log(body, confirm_inspection=confirm_inspection),
            self._done,
            lambda exc: self._error(exc, payload, confirm_dates, confirm_inspection),
        )

    def _done(self, detail: dict) -> None:
        self.created = detail
        self.accept()

    def _error(self, exc: Exception, payload: dict[str, Any] | None = None, confirm_dates: bool = False, confirm_inspection: bool = False) -> None:
        self._busy = False
        self.create_button.setEnabled(True)
        if payload is not None and handle_date_warning(self, exc, lambda: self._send(payload, True, confirm_inspection)):
            return
        proposals = inspection_confirmation_proposals(exc) if payload is not None else None
        if proposals:  # "Cancelar" nao faz nada: a janela segue com os dados
            if ask_inspection_confirmation(self, proposals):
                self._send(payload, confirm_dates, True)
            return
        self._fail(str(exc))

    def _fail(self, message: str) -> None:
        self.error_label.setText(message)
        self.error_label.setVisible(True)


class LoadDetailDialog(_DetailDialog):
    """Detalhes da carga de entrega: resumo, LOGs do caminhao, saida e historico.
    "Desfazer carga" apaga a carga e libera os LOGs."""

    def __init__(self, service, load: dict, parent=None, *, can_edit: bool | None = None, start_action: str | None = None):
        super().__init__(service, load, parent, can_edit=can_edit, start_action=start_action)
        self.deleted = False
        self.date_field: QLineEdit | None = None
        self.reason_field: QLineEdit | None = None
        self.setWindowTitle(f"Carga de entrega {self.data.get('code', '')}")
        self._render()
        self._reload()

    def _fetch(self) -> dict:
        return self.api.get_load(int(self.data["id"]))

    def _build(self) -> QWidget:
        data = self.data
        palette = self.service.palette
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        close = ModernButton("Fechar", "close", variant="ghost")
        close.clicked.connect(self.accept)
        report = ModernButton("Gerar relatório", "reports", variant="secondary")
        report.clicked.connect(lambda _=False: self.generate_report())
        undo = [report]
        if self.can_edit:
            undo_button = self._make_button("Desfazer carga", "close", "secondary", self._undo)
            self.departed_button = self._make_button("Saiu em", "check", "secondary", self.open_departed)
            undo += [self.departed_button, undo_button]
        departed = data.get("departed_on")
        layout.addWidget(
            dialog_header(
                f"Carga de entrega {data.get('code', '')}",
                f"Saída prevista do pátio em {format_date(data.get('departure_date'))}"
                + (f" · saiu em {format_date(departed)}" if departed else ""),
                actions=[*undo, close],
            )
        )

        logs = list(data.get("logs") or [])
        events = list(data.get("events") or [])
        summary = QWidget()
        summary_layout = QVBoxLayout(summary)
        summary_layout.setContentsMargins(0, 0, 0, 0)
        summary_layout.setSpacing(12)
        stats, stats_layout = make_panel()
        row = QWidget()
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        states = sorted({log.get("state") for log in logs if log.get("state")})
        for number, caption in (
            (str(len(logs)), "LOGs na carga"),
            (str(data.get("proposal_count", 0)), "propostas"),
            (str(len(states)), "estados"),
            (format_date(data.get("departure_date")), "saída prevista"),
            (format_date(departed), "saiu em"),
            (f"{data.get('logs_delivered', 0)} de {data.get('logs_total', len(logs))}", "LOGs entregues"),
        ):
            row_layout.addLayout(stat_block(number, caption))
        stats_layout.addWidget(row)
        summary_layout.addWidget(stats)

        if self.can_edit:
            edit, edit_layout = make_panel("Saída prevista do pátio")
            self.date_field = QLineEdit(format_date(data.get("departure_date")))
            self.date_field.setMinimumHeight(34)
            self.date_field.setAccessibleName("Data de saída prevista do pátio")
            edit_layout.addWidget(self.date_field)
            self.reason_field = QLineEdit()
            self.reason_field.setMinimumHeight(34)
            self.reason_field.setPlaceholderText("Motivo da mudança (obrigatório)")
            self.reason_field.setAccessibleName("Motivo da mudança da saída")
            edit_layout.addWidget(self.reason_field)
            edit_layout.addWidget(self._make_button("Salvar data", "save", "secondary", self._save_date))
            summary_layout.addWidget(edit)

        self.retire_buttons: list[ModernButton] = []
        for log in logs:
            panel, panel_layout = make_panel(f"{log.get('code', '')} · {log.get('state', '')}", right=StatusBadge(log_stage_label(log.get("stage") or ""), *log_stage_colors(log.get("stage") or "", palette)))
            props = ", ".join(f"{i.get('proposal_number')} ({i.get('customer_name')})" for i in log.get("items") or []) or EM_DASH
            panel_layout.addLayout(
                kv_grid(
                    [
                        ("Carregamento no pátio", format_date(log.get("loading_date"))),
                        ("Entrega no CD", format_date(log.get("delivery_date"))),
                        ("Entregue no CD em", format_date(log.get("delivered_on"))),
                        ("Propostas", props),
                    ]
                )
            )
            if self.can_edit:
                button = self._make_button("Retirar da carga", "remove", "ghost", lambda log=log: self._retire(log))
                self.retire_buttons.append(button)
                panel_layout.addWidget(button)
            summary_layout.addWidget(panel)
        summary_layout.addWidget(self._notice_label())
        summary_layout.addStretch(1)

        tabs = CountTabWidget()
        tabs.addTab(scrolled(summary), "Resumo")
        tabs.addTab(self._history_page(events), "Histórico", len(events))
        tabs.setCurrentIndex(min(self._tab_index, tabs.count() - 1))
        self._tabs = tabs
        layout.addWidget(tabs, 1)
        return content

    def _load_id(self) -> int:
        return int(self.data["id"])

    def generate_report(self) -> None:
        from app.ui import report_actions  # import tardio: o modulo de relatorios e opcional nesta tela

        report_actions.save_load_report(self, self.data, self.service)

    def open_departed(self) -> None:
        """"Saiu em": saída REAL da carga. Motivo só ao mudar uma data já gravada."""
        load_id = self._load_id()
        departed = as_date(self.data.get("departed_on"))
        dialog = DateEditDialog(
            self,
            title="Saiu em",
            subtitle=f"Carga {self.data.get('code', '')} · data em que o caminhão saiu do pátio",
            dates=[("departed_on", "Saiu do pátio em", departed)],
            send=lambda values, reason, _link, _confirm: self.api.load_departed(load_id, values["departed_on"], reason or None),
            ok_text="Registrar saída",
            only_changed=False,
            shortcuts=True,
            reason_needed=lambda values: departed is not None and values["departed_on"] != departed.isoformat(),
        )
        if dialog.exec() and dialog.result_data is not None:
            self._after_action(dialog.result_data)

    def _save_date(self) -> None:
        text = self.date_field.text() if self.date_field is not None else ""
        departure = parse_date(text, "data de saída")
        reason = self.reason_field.text().strip() if self.reason_field is not None else ""
        if not reason:
            raise ValueError("Informe o motivo da mudança da saída.")
        self._run(
            lambda: self.api.update_load(self._load_id(), departure, reason),
            confirmed=lambda: self.api.update_load(self._load_id(), departure, reason, True),
        )

    def _retire(self, log: dict) -> None:
        if len(self.data.get("logs") or []) <= 1:
            raise ValueError('Este é o último LOG da carga. Use "Desfazer carga".')
        self._run(lambda: self.api.remove_log_from_load(self._load_id(), int(log["id"])))

    def _undo(self) -> None:
        answer = QMessageBox.question(
            self,
            "Desfazer carga",
            f"Desfazer a carga {self.data.get('code', '')}? Os LOGs ficam livres para outra carga.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return

        def done(_result: Any) -> None:
            self.changed = True
            self.deleted = True
            self.changed_signal.emit()
            self.accept()

        self._run(lambda: self.api.delete_load(self._load_id()), done)


class NewLoadDialog(QDialog):
    """Monta uma carga de entrega com LOGs aprovados e livres (podem ser de estados diferentes)."""

    def __init__(self, service, parent=None):
        super().__init__(parent)
        self.service = service
        self.api = service.logistics_service()
        self.created: dict | None = None
        self._busy = False
        self._free_logs: list[dict] = []
        self.setWindowTitle("Nova carga de entrega")
        self.setMinimumSize(560, 420)
        fit_to_screen(self, 900, 560)
        style_dialog_from_parent(self, parent)
        root = dialog_layout(self)
        root.addWidget(dialog_header("Nova carga de entrega", "Reúna LOGs aprovados no mesmo caminhão"))
        body = _scroll_body(root)

        panel, layout = make_panel("Dados da carga")
        layout.addWidget(QLabel("Data de saída do pátio"))
        self.date_field = QLineEdit(date_text(local_today() + timedelta(days=23)))
        self._date_edited = False  # a saída acompanha o carregamento dos LOGs marcados até o usuário digitar outra
        self.date_field.textEdited.connect(lambda _text: setattr(self, "_date_edited", True))
        self.date_field.setPlaceholderText("DD/MM/AAAA")
        self.date_field.setMinimumHeight(34)
        self.date_field.setAccessibleName("Data de saída do pátio")
        layout.addWidget(self.date_field)
        body.addWidget(panel)

        logs_panel, logs_layout = make_panel("LOGs aprovados para entrega")
        hint = QLabel("Escolha os LOGs que vão no mesmo caminhão. Podem ser de estados diferentes.")
        hint.setWordWrap(True)
        logs_layout.addWidget(hint)
        self.checklist = _Checklist("Nenhum LOG aprovado e livre. Aprove um LOG na aba LOGs primeiro.")
        self.checklist.selection_changed.connect(self._follow_loading)
        logs_layout.addWidget(self.checklist)
        body.addWidget(logs_panel, 1)

        self.error_label = set_notice_kind(QLabel(""), "danger")
        self.error_label.setWordWrap(True)
        self.error_label.setVisible(False)
        body.addWidget(self.error_label)
        cancel = ModernButton("Cancelar", "close", variant="ghost")
        cancel.clicked.connect(self.reject)
        self.create_button = ModernButton("Montar carga", "check", variant="primary")
        self.create_button.clicked.connect(self.submit)
        root.addWidget(dialog_footer(right=[cancel, self.create_button]))
        start_worker(
            self,
            lambda: self.api.list_logs(stage="aprovada", in_load=False, limit=200),
            self._logs_loaded,
            lambda exc: self._fail(str(exc)),
        )

    def _logs_loaded(self, result: dict) -> None:
        self._free_logs = list(result.get("items") or [])
        self.checklist.set_entries(
            [
                (
                    log["id"],
                    f"{log.get('code', '')}  {log.get('state', '')}  entrega {format_date(log.get('delivery_date'))}, {log.get('proposal_count', 0)} propostas",
                )
                for log in self._free_logs
            ]
        )

    def _follow_loading(self) -> None:
        """Saída da carga = carregamento dos LOGs marcados (o mais tarde, se forem diferentes)."""
        if self._date_edited:
            return
        checked = set(self.checklist.checked_ids())
        dates = [str(log["loading_date"])[:10] for log in self._free_logs if log["id"] in checked and log.get("loading_date")]
        if dates:
            self.date_field.setText(format_date(max(dates)))

    def submit(self) -> None:
        if self._busy:
            return
        self.error_label.setVisible(False)
        ids = self.checklist.checked_ids()
        if not ids:
            self._fail("Escolha ao menos um LOG.")
            return
        try:
            departure = parse_date(self.date_field.text(), "data de saída")
        except ValueError as exc:
            self._fail(str(exc))
            set_validation_state(self.date_field, "error")
            return
        self._send(departure, ids)

    def _send(self, departure: str, ids: list[int], confirm_dates: bool = False) -> None:
        self._busy = True
        self.create_button.setEnabled(False)
        start_worker(
            self,
            lambda: self.api.create_load(departure, ids, True) if confirm_dates else self.api.create_load(departure, ids),
            self._done,
            lambda exc: self._error(exc, departure, ids),
        )

    def _done(self, detail: dict) -> None:
        self.created = detail
        self.accept()

    def _error(self, exc: Exception, departure: str | None = None, ids: list[int] | None = None) -> None:
        self._busy = False
        self.create_button.setEnabled(True)
        if departure is not None and handle_date_warning(self, exc, lambda: self._send(departure, ids or [], True)):
            return
        self._fail(str(exc))

    def _fail(self, message: str) -> None:
        self.error_label.setText(message)
        self.error_label.setVisible(True)

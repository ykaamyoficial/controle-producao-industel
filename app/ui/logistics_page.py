from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QStackedLayout,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.services.log_report import stage_text
from app.services.xlsx_export import write_logs_xlsx
from app.ui.action_center.row_action_center import RowActionCenter
from app.ui.background_worker import start_worker
from app.ui.components.badge_delegate import BADGE_ROLE, BadgeColumnDelegate
from app.ui.components.detail_widgets import EM_DASH
from app.ui.components.empty_state import EmptyState
from app.ui.components.modern_button import ModernButton
from app.ui.components.modern_table import TABLE_HEADER_HEIGHT, TABLE_ROW_HEIGHT
from app.ui.components.operational_layout import OPERATIONAL_PAGE_MARGINS, OPERATIONAL_PAGE_SPACING
from app.ui.components.operational_table import configure_operational_table
from app.ui.components.page_header import page_header
from app.ui.components.row_actions import ACTION_COLUMN, RowAction, install_row_actions
from app.ui.components.skeleton import SkeletonRows
from app.ui.components.top_tabs import OperationalTabSwitch
from app.ui.inspection_dialogs import days_text, format_date
from app.ui.logistics_dialogs import (
    LoadDetailDialog,
    LogDetailDialog,
    NewLoadDialog,
    NewLogDialog,
    category_colors,
    log_stage_colors,
)
from app.ui import report_actions
from app.ui.report_actions import open_file

PAGE_SIZE = 100
EXPORT_PAGE_SIZE = 500  # maximo aceito pela API
LOG_COLUMNS = ["", "LOG", "Estado", "Data reservada", "Carregamento", "Entrega no CD", "Etapa", "Dias na etapa", "Propostas", "Carga"]
LOG_STAGE_COLUMN = 6  # a coluna 0 e o icone que abre a Central de Acoes
LOG_STAGE_FILTERS = ("reservada", "docs", "aprovada", "entregue")
LOAD_COLUMNS = ["", "Carga", "Saída prevista", "LOGs", "Estados", "Propostas", "Andamento"]
LOAD_LEFT_COLUMNS = (3, 4)


def log_row_colors(stage: str, palette: dict) -> tuple[str, str]:
    """"Entregue" tem selo proprio (token final_done); as outras etapas seguem o LOG."""
    return category_colors("final_done", palette) if stage == "entregue" else log_stage_colors(stage, palette)


def fetch_all_logs(api, filters: dict) -> list[dict]:
    """Todas as paginas do filtro, para o XLSX: a API devolve no maximo EXPORT_PAGE_SIZE por vez."""
    rows: list[dict] = []
    offset = 0
    while True:
        page = api.list_logs(**filters, limit=EXPORT_PAGE_SIZE, offset=offset)
        items = page.get("items") or []
        rows.extend(items)
        offset += len(items)
        if not items or offset >= int(page.get("total") or 0):
            return rows


def load_progress_text(load: dict) -> str:
    """"saiu 05/12, 2 de 3 LOGs entregues"; sem saída registrada, só a contagem."""
    total = int(load.get("logs_total", load.get("log_count", 0)) or 0)
    count = f"{int(load.get('logs_delivered') or 0)} de {total} LOGs entregues"
    departed = load.get("departed_on")
    return f"saiu {format_date(departed)[:5]}, {count}" if departed else count


class LogisticsPage(QWidget):
    """Logistica: aba "LOGs" (agendamento de entrega) e aba "Cargas de entrega"
    (LOGs aprovados reunidos no mesmo caminhao). Duplo clique ou "Detalhes"
    abre a janela do item selecionado."""

    def __init__(self, service, parent=None):
        super().__init__(parent)
        self.service = service
        self.api = service.logistics_service()
        self.can_edit = bool(service.can_edit("logistics"))
        self._log_rows: list[dict] = []
        self._load_rows: list[dict] = []
        self._all_loads: list[dict] = []
        self._generation = 0
        self._offset = 0
        self._total = 0
        self._totals: dict[str, int | None] = {"logs": None, "loads": None}
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(280)
        self._debounce.timeout.connect(self._filters_changed)
        self._build()

    @property
    def tab(self) -> str:
        return self.tabs.current_key()

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(*OPERATIONAL_PAGE_MARGINS)
        root.setSpacing(OPERATIONAL_PAGE_SPACING)

        self.details_button = ModernButton("Detalhes", "info")
        self.details_button.clicked.connect(self.open_selected)
        actions = [self.details_button]
        self.new_log_button = ModernButton("Novo LOG", "new", variant="primary")
        self.new_log_button.clicked.connect(self.open_new_log)
        self.new_load_button = ModernButton("Nova carga de entrega", "new", variant="primary")
        self.new_load_button.clicked.connect(self.open_new_load)
        if self.can_edit:
            actions += [self.new_log_button, self.new_load_button]
        header = page_header("Logística", "Agendamento de entrega (LOG) e cargas de entrega.", actions=actions)
        self.header = header

        self.tabs = OperationalTabSwitch("LOGISTICA", self.service.palette)
        self.tabs.setAccessibleName("Visão")
        self._set_tab_options()
        self.tabs.changed.connect(lambda _key: self._tab_changed())
        self.search = QLineEdit()
        self.search.setAccessibleName("Busca")
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumHeight(34)
        self.search.setMinimumWidth(260)
        self.search.textChanged.connect(lambda _text: self._debounce.start())
        self.stage_filter = self._filter_combo("Etapa", [(None, "Todas as etapas"), *((stage, stage_text(stage)) for stage in LOG_STAGE_FILTERS)])
        self.state_filter = self._filter_combo("Estado", [(None, "Todos os estados")])
        self.load_filter = self._filter_combo("Carga", [(None, "Com e sem carga"), (True, "Com carga"), (False, "Sem carga")])
        self._states_known = False
        self.export_button = ModernButton("Exportar", "excel")
        self.export_button.clicked.connect(self.export_logs)
        self.refresh_button = ModernButton("Atualizar", "refresh", variant="ghost")
        self.refresh_button.clicked.connect(self.refresh)
        filters = QHBoxLayout()
        filters.setSpacing(8)
        filters.addWidget(self.search)
        for combo in (self.stage_filter, self.state_filter, self.load_filter):
            filters.addWidget(combo)
        filters.addStretch(1)
        filters.addWidget(self.export_button)
        filters.addWidget(self.refresh_button)
        header.body_layout.addLayout(filters)
        root.addWidget(self.tabs)  # abas no topo, igual a Produção
        root.addWidget(header)

        self.logs_table = self._make_table(LOG_COLUMNS, badge_column=LOG_STAGE_COLUMN, left_columns=(1, 2))
        self.loads_table = self._make_table(LOAD_COLUMNS, left_columns=LOAD_LEFT_COLUMNS)

        self.skeleton = SkeletonRows(top_offset=TABLE_HEADER_HEIGHT)
        clear_button = ModernButton("Limpar filtros", "clear", variant="ghost")
        clear_button.clicked.connect(self.clear_filters)
        self.empty_state = EmptyState("Nenhum LOG encontrado", "", self.service.palette, icon="search", action=clear_button)
        retry_button = ModernButton("Tentar novamente", "refresh")
        retry_button.clicked.connect(self.refresh)
        self.error_state = EmptyState("Não foi possível carregar a Logística", "", self.service.palette, icon="warning", action=retry_button)
        stack_frame = QFrame()
        stack_frame.setObjectName("TableStack")
        self.stack = QStackedLayout(stack_frame)
        self.stack.setContentsMargins(0, 0, 0, 0)
        for widget in (self.logs_table, self.loads_table, self.empty_state, self.error_state, self.skeleton):
            self.stack.addWidget(widget)
        root.addWidget(stack_frame, 1)

        self.count_label = QLabel("")
        self.previous_button = ModernButton("Anterior", "previous", variant="ghost")
        self.next_button = ModernButton("Próxima", "next", variant="ghost")
        self.previous_button.clicked.connect(lambda: self._move(-PAGE_SIZE))
        self.next_button.clicked.connect(lambda: self._move(PAGE_SIZE))
        footer = QHBoxLayout()
        footer.setContentsMargins(16, 0, 16, 8)
        footer.addStretch(1)
        footer.addWidget(self.previous_button)
        footer.addWidget(self.count_label)
        footer.addWidget(self.next_button)
        footer.addStretch(1)
        root.addLayout(footer)
        self._sync_tab_widgets()

    def _make_table(self, columns: list[str], *, badge_column: int | None = None, left_columns: tuple = ()) -> QTableWidget:
        table = QTableWidget(0, len(columns))
        configure_operational_table(table)
        table.setHorizontalHeaderLabels(columns)
        table.verticalHeader().setVisible(False)
        table.verticalHeader().setDefaultSectionSize(TABLE_ROW_HEIGHT)
        table.horizontalHeader().setFixedHeight(TABLE_HEADER_HEIGHT)
        table.horizontalHeader().setDefaultAlignment(Qt.AlignCenter)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setSelectionMode(QAbstractItemView.SingleSelection)
        table.setAlternatingRowColors(True)
        table.setShowGrid(False)
        table.setProperty("left_columns", list(left_columns))
        if badge_column is not None:
            table.horizontalHeader().setSectionResizeMode(badge_column, QHeaderView.Fixed)
            table.setColumnWidth(badge_column, 210)
            table.setItemDelegateForColumn(badge_column, BadgeColumnDelegate(table))
        table.itemSelectionChanged.connect(self._sync_buttons)
        table.doubleClicked.connect(lambda index: index.column() != ACTION_COLUMN and self.open_selected())
        actions = self._log_actions if columns is LOG_COLUMNS else self._load_actions
        install_row_actions(table, self.service.palette, actions, self._open_action_center)
        return table

    def _set_tab_options(self) -> None:
        self.tabs.set_options([("logs", "LOGs", self._totals["logs"]), ("loads", "Cargas de entrega", self._totals["loads"])])

    def _filter_combo(self, name: str, options: list[tuple]) -> QComboBox:
        combo = QComboBox()
        combo.setAccessibleName(name)
        combo.setMinimumHeight(34)
        for value, label in options:
            combo.addItem(label, value)
        combo.currentIndexChanged.connect(lambda _index: self._filters_changed())
        return combo

    def _sync_tab_widgets(self) -> None:
        logs = self.tab == "logs"
        self.search.setPlaceholderText("Pesquisar LOG, estado, proposta..." if logs else "Pesquisar carga ou LOG...")
        self.new_log_button.setVisible(logs)
        self.new_load_button.setVisible(not logs)
        for widget in (self.stage_filter, self.state_filter, self.load_filter, self.export_button):
            widget.setVisible(logs)
        self._sync_buttons()

    # ---- carga -----------------------------------------------------------
    def refresh(self) -> None:
        self._generation += 1
        generation = self._generation
        self.stack.setCurrentWidget(self.skeleton)
        if self.tab == "logs":
            if not self._states_known:
                self._load_states()
            filters, offset = self._log_filters(), self._offset
            operation = lambda: self.api.list_logs(**filters, limit=PAGE_SIZE, offset=offset)  # noqa: E731
            on_success = lambda result: self._logs_loaded(result, generation)  # noqa: E731
        else:
            operation = lambda: self.api.list_loads(limit=200, offset=0)  # noqa: E731
            on_success = lambda result: self._loads_loaded(result, generation)  # noqa: E731
        start_worker(self, operation, on_success, lambda exc: self._failed(exc, generation))

    def _logs_loaded(self, result: dict, generation: int) -> None:
        if generation != self._generation:
            return
        self._log_rows = list(result.get("items") or [])
        self._total = int(result.get("total") or 0)
        if not self._filters_active():
            self._totals["logs"] = self._total
            self._set_tab_options()
        palette = self.service.palette
        self.logs_table.setRowCount(len(self._log_rows))
        for row, log in enumerate(self._log_rows):
            stage = log.get("display_stage") or log.get("stage") or ""
            values = [
                "",
                log.get("code") or EM_DASH,
                log.get("state") or EM_DASH,
                format_date(log.get("reserved_date")),
                format_date(log.get("loading_date")),
                format_date(log.get("delivery_date")),
                stage_text(stage),
                days_text(log.get("days_in_stage"), business=log.get("business_days_in_stage")),
                str(log.get("proposal_count", 0)),
                log.get("load_code") or EM_DASH,
            ]
            self._fill_row(self.logs_table, row, values, LOG_STAGE_COLUMN, log_row_colors(stage, palette))
        start = self._offset + 1 if self._log_rows else 0
        end = self._offset + len(self._log_rows)
        total = self._total
        self.count_label.setText(f"{start}-{end} de {total} LOGs" if total > PAGE_SIZE else f"{total} LOGs")
        self._show(self.logs_table if self._log_rows else self.empty_state, "Nenhum LOG encontrado")

    def _loads_loaded(self, result: dict, generation: int) -> None:
        if generation != self._generation:
            return
        self._all_loads = list(result.get("items") or [])
        self._totals["loads"] = int(result.get("total") or len(self._all_loads))
        self._set_tab_options()
        self._apply_load_filter()

    def _apply_load_filter(self) -> None:
        needle = self.search.text().strip().lower()
        self._load_rows = [
            load
            for load in self._all_loads
            if not needle or needle in " ".join([load.get("code") or "", *(load.get("log_codes") or [])]).lower()
        ]
        self._total = len(self._load_rows)
        self.loads_table.setRowCount(len(self._load_rows))
        for row, load in enumerate(self._load_rows):
            values = [
                "",
                load.get("code") or EM_DASH,
                format_date(load.get("departure_date")),
                ", ".join(load.get("log_codes") or []) or EM_DASH,
                ", ".join(load.get("states") or []) or EM_DASH,
                str(load.get("proposal_count", 0)),
                load_progress_text(load),
            ]
            self._fill_row(self.loads_table, row, values)
        self.count_label.setText(f"{self._total} cargas")
        self._show(self.loads_table if self._load_rows else self.empty_state, "Nenhuma carga encontrada")

    def _fill_row(self, table: QTableWidget, row: int, values: list[str], badge_column: int = -1, colors=None) -> None:
        left = table.property("left_columns") or []
        for column, value in enumerate(values):
            cell = QTableWidgetItem(value)
            cell.setTextAlignment(Qt.AlignVCenter | (Qt.AlignLeft if column in left else Qt.AlignCenter))
            if column == badge_column:
                cell.setData(BADGE_ROLE, colors)
            table.setItem(row, column, cell)

    def _show(self, widget: QWidget, empty_title: str) -> None:
        if widget is self.empty_state:
            filtered = self._filters_active()
            if self.tab == "loads" and not filtered:
                self.empty_state.set_text(
                    "Nenhuma carga de entrega montada",
                    "Monte uma carga com LOGs aprovados para entrega. O caminhão pode levar LOGs de vários estados.",
                )
            else:
                self.empty_state.set_text(empty_title, "Ajuste a busca ou limpe os filtros." if filtered else "Nada cadastrado ainda.")
            self.empty_state.set_action_visible(filtered)
            # A busca de cargas e por codigo; so a de LOGs (que acha por proposta) ganha "Voce quis dizer".
            self.empty_state.suggest_numbers(self, self.service, self.search.text() if self.tab != "loads" else "", self.search.setText)
        self.stack.setCurrentWidget(widget)
        self._sync_buttons()

    def _failed(self, exc: Exception, generation: int) -> None:
        if generation != self._generation:
            return
        self._log_rows, self._load_rows, self._total = [], [], 0
        self.logs_table.setRowCount(0)
        self.loads_table.setRowCount(0)
        self.error_state.set_text("Não foi possível carregar a Logística", str(exc))
        self.stack.setCurrentWidget(self.error_state)
        self._sync_buttons()

    # ---- filtros e paginas -----------------------------------------------
    def _log_filters(self) -> dict:
        """Filtros da aba LOGs, no formato de `LogisticsService.list_logs`."""
        return {
            "search": self.search.text().strip(),
            "stage": self.stage_filter.currentData(),
            "state": self.state_filter.currentData(),
            "in_load": self.load_filter.currentData(),
        }

    def _filters_active(self) -> bool:
        if self.tab == "loads":
            return bool(self.search.text().strip())
        filters = self._log_filters()
        return bool(filters["search"] or filters["stage"] or filters["state"] or filters["in_load"] is not None)

    def _load_states(self) -> None:
        start_worker(self, self.api.list_log_states, self._states_loaded, lambda _exc: None)

    def _states_loaded(self, states: list[str]) -> None:
        current = self.state_filter.currentData()
        self.state_filter.blockSignals(True)
        self.state_filter.clear()
        self.state_filter.addItem("Todos os estados", None)
        for state in states:
            self.state_filter.addItem(state, state)
        self.state_filter.setCurrentIndex(max(0, self.state_filter.findData(current)))
        self.state_filter.blockSignals(False)
        self._states_known = True

    def export_logs(self) -> None:
        filters = self._log_filters()
        path, _ = QFileDialog.getSaveFileName(self, "Salvar como", "LOGs.xlsx", "Planilha Excel (*.xlsx)")
        if not path:
            return
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        self.export_button.setEnabled(False)  # evita um segundo XLSX enquanto o primeiro é gerado

        def done(_result) -> None:
            self.export_button.setEnabled(True)
            open_file(self, path)

        def failed(exc: Exception) -> None:
            self.export_button.setEnabled(True)
            QMessageBox.warning(self, "Exportar LOGs", f"Não foi possível exportar: {exc}")

        start_worker(self, lambda: write_logs_xlsx(path, fetch_all_logs(self.api, filters)), done, failed)

    def _tab_changed(self) -> None:
        self._offset = 0
        self._sync_tab_widgets()
        self.refresh()

    def _filters_changed(self) -> None:
        self._offset = 0
        if self.tab == "loads" and self._all_loads:
            self._apply_load_filter()  # busca de cargas e local: a API nao filtra
        else:
            self.refresh()

    def clear_filters(self) -> None:
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        for combo in (self.stage_filter, self.state_filter, self.load_filter):
            combo.blockSignals(True)
            combo.setCurrentIndex(0)
            combo.blockSignals(False)
        self._filters_changed()

    def _move(self, delta: int) -> None:
        self._offset = max(0, self._offset + delta)
        self.refresh()

    # ---- selecao e dialogos ----------------------------------------------
    def _current_table(self) -> QTableWidget:
        return self.logs_table if self.tab == "logs" else self.loads_table

    def selected(self) -> dict | None:
        table = self._current_table()
        rows = self._log_rows if self.tab == "logs" else self._load_rows
        selection = table.selectionModel().selectedRows() if table.selectionModel() else []
        if not selection or not 0 <= selection[0].row() < len(rows):
            return None
        return rows[selection[0].row()]

    def _sync_buttons(self) -> None:
        if not hasattr(self, "previous_button"):
            return
        self.details_button.setEnabled(self.selected() is not None)
        paged = self.tab == "logs" and self._total > PAGE_SIZE
        self.previous_button.setEnabled(self._offset > 0)
        self.next_button.setEnabled(self._offset + PAGE_SIZE < self._total)
        self.previous_button.setVisible(paged)
        self.next_button.setVisible(paged)

    def open_selected(self) -> None:
        self._open_detail()

    def _open_detail(self, start_action: str | None = None) -> None:
        """Abre o detalhe do item selecionado; `start_action` dispara a acao (metodo do dialogo) ao carregar."""
        item = self.selected()
        if item is None or (start_action and not self.can_edit):
            return
        dialog_class = LogDetailDialog if self.tab == "logs" else LoadDetailDialog
        extra = {"start_action": start_action} if start_action else {}
        dialog = dialog_class(self.service, item, self, can_edit=self.can_edit, **extra)
        dialog.exec()
        if dialog.changed:
            self._refresh_all()

    def _print_report(self) -> None:
        """A linha da lista não traz itens: busca o detalhe (como o botão do detalhe) e emite o PDF."""
        item = self.selected()
        if item is None:
            return
        api, logs = self.service.logistics_service(), self.tab == "logs"
        try:
            detail = api.get_log(int(item["id"])) if logs else api.get_load(int(item["id"]))
        except Exception as exc:
            QMessageBox.warning(self, "Imprimir relatório", f"Não foi possível carregar os dados: {exc}")
            return
        (report_actions.save_log_report if logs else report_actions.save_load_report)(self, detail, self.service)

    def _log_actions(self, row: int) -> list[RowAction]:
        """Acoes do LOG: as mesmas do cabecalho do LogDetailDialog."""
        if not 0 <= row < len(self._log_rows):
            return []
        log = self._log_rows[row]
        actions = [RowAction("Detalhes", "info", True, self._open_detail, "Consulte o fluxo, as propostas e o histórico do LOG.")]
        actions.append(RowAction("Imprimir relatório", "reports", True, self._print_report, "Gere o PDF do LOG com o peso por proposta."))
        if not self.can_edit:
            return actions
        actions.append(RowAction("Editar datas", "edit", True, lambda: self._open_detail("open_edit_dates"), "Altere as datas do LOG e diga o motivo."))
        if log.get("delivered_on") or log.get("display_stage") == "entregue":
            actions.append(RowAction("Corrigir entrega", "edit", True, lambda: self._open_detail("open_delivery"), "Corrija a data e o comprovante da entrega no CD."))
        else:
            actions.append(RowAction("Registrar andamento", "check", True, lambda: self._open_detail("open_progress"), "Informe o resultado da etapa atual.", primary=True))
        return actions

    def _load_actions(self, row: int) -> list[RowAction]:
        if not 0 <= row < len(self._load_rows):
            return []
        actions = [RowAction("Detalhes", "info", True, self._open_detail, "Consulte os LOGs, a saída e o histórico da carga.")]
        actions.append(RowAction("Imprimir relatório", "reports", True, self._print_report, "Gere o PDF da carga com o peso por LOG."))
        if self.can_edit:
            actions.append(RowAction("Saiu em", "check", True, lambda: self._open_detail("open_departed"), "Registre a data real de saída do pátio.", primary=True))
            actions.append(RowAction("Desfazer carga", "close", True, lambda: self._open_detail("_undo"), "Apague a carga e libere os LOGs.", destructive=True))
        return actions

    def _open_action_center(self, row: int, actions: list[RowAction]) -> None:
        rows = self._log_rows if self.tab == "logs" else self._load_rows
        title = str(rows[row].get("code") or ("LOG" if self.tab == "logs" else "Carga"))
        center = RowActionCenter(self.service.palette, title, actions, self)
        center.exec()
        center.deleteLater()

    def open_new_log(self) -> None:
        dialog = NewLogDialog(self.service, self)
        if dialog.exec() and dialog.created:
            self.refresh()
            detail = LogDetailDialog(self.service, dialog.created, self, can_edit=self.can_edit)
            detail.exec()
            self._refresh_all()

    def open_new_load(self) -> None:
        dialog = NewLoadDialog(self.service, self)
        if dialog.exec() and dialog.created:
            self.refresh()
            detail = LoadDetailDialog(self.service, dialog.created, self, can_edit=self.can_edit)
            detail.exec()
            self._refresh_all()

    def _refresh_all(self) -> None:
        """Um LOG muda a carga e vice-versa: zera os totais da outra aba."""
        other = "loads" if self.tab == "logs" else "logs"
        self._totals[other] = None
        if other == "loads":
            self._all_loads = []
        self._set_tab_options()
        self.refresh()

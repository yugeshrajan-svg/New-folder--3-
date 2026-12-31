"""Historical imports, local collection controls, and floating dashboard."""

import os
import signal
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime
from errno import EADDRINUSE
from hashlib import sha256
from pathlib import Path
from sqlite3 import Error as SQLiteError
from threading import Event, Lock
from time import monotonic

from PySide6.QtCore import (
    QByteArray,
    QLockFile,
    QObject,
    QSettings,
    Qt,
    QThreadPool,
    QTimer,
    QUrl,
    Signal,
    Slot,
)
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..backup import BackupError
from ..collection import ContactMonitor
from ..csv_import import CSVValidationReport
from ..database import DatabaseError, HistoryRepository
from ..floating_research import FloatingResearchReader
from ..model_streaks import FULL, MATCHED, SIMULATION
from ..service import ImportOutcome, ImportService, ValidationFailed
from ..sessions import (
    SessionStore,
    close_session,
    open_session,
    reconcile_interruptions,
    record_heartbeat,
)
from ..sessions import is_active as session_is_active
from ..simulation import (
    ACCELERATED_INTERVAL,
    DISCOVERY_PORTS,
    GAME,
    NAME,
    NORMAL_INTERVAL,
    SOURCE,
    SYNC_SECONDS,
    SyntheticHistory,
    pairing_token,
    simulated_page,
    simulated_script,
    simulation_database,
)
from .floating_dashboard import FloatingResearchDashboard
from .preview_details import PreviewDetails
from .research_session import ResearchSessionPanel
from .round_summary import WARNING, RoundSummary, app_icon, result_colours
from .tasks import Job as _Job


class _CollectionSignals(QObject):
    collected = Signal(object)
    rejected = Signal(object)
    failed = Signal(str)


class _TrainingSignals(QObject):
    job = Signal(object)
    progress = Signal(int, int)
    stage = Signal(str)


def _label(text: str, name: str = "") -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    if name:
        label.setObjectName(name)
    return label


def _table(headers: list[str]) -> QTableWidget:
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    table.setAlternatingRowColors(True)
    table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    table.verticalHeader().setVisible(False)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    table.horizontalHeader().setStretchLastSection(True)
    return table


def _fill(table: QTableWidget, rows) -> None:
    rows = list(rows)
    header = table.horizontalHeader()
    modes = [header.sectionResizeMode(column) for column in range(table.columnCount())]
    updates = table.updatesEnabled()
    sorting = table.isSortingEnabled()
    try:
        table.setUpdatesEnabled(False)
        table.setSortingEnabled(False)
        # Accessibility/layout queries can force ResizeToContents during each
        # setItem. With 500 rows that repeatedly measures the entire table while
        # Qt holds the GIL, starving the receiver. Size once after the batch.
        header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        table.setRowCount(len(rows))
        for row_index, values in enumerate(rows):
            for column, value in enumerate(values):
                table.setItem(row_index, column, QTableWidgetItem(str(value)))
    finally:
        if modes and all(mode == modes[0] for mode in modes):
            header.setSectionResizeMode(modes[0])
        else:
            for column, mode in enumerate(modes):
                header.setSectionResizeMode(column, mode)
        table.setSortingEnabled(sorting)
        table.setUpdatesEnabled(updates)


def _receiver_marker(database: Path) -> Path | None:
    marker = database.with_suffix(".receiver-active")
    configured = os.environ.get("WINGO_RECEIVER_MARKER")
    return marker if configured == str(marker) else None


class MainWindow(QMainWindow):
    # Open the simulation (true) or the recorded history, and whether to start a session there.
    workspace_requested = Signal(bool, bool)

    def __init__(
        self,
        database_path: Path,
        *,
        simulation: bool = False,
        settings: QSettings | None = None,
    ):
        super().__init__()
        self.simulation = simulation
        self._simulation_feed: SyntheticHistory | None = None
        self._sync_simulator: Callable | None = None
        self._next_simulator_sync = 0.0
        self.setWindowTitle("WinGo AI Research" + (" · Local simulation" if simulation else ""))
        self.setWindowIcon(app_icon())
        screen = self.screen().availableGeometry()
        self.resize(min(1120, screen.width() - 32), min(720, screen.height() - 50))
        self._settings = settings  # the launcher passes one; without it nothing is remembered
        self._database_seen = False
        self._start_pending = False
        self._backup_pending = False
        # Stop research session holds background training until the next start.
        self._training_held = False
        self._contact = ContactMonitor()
        self._interrupted = False
        self.repository = HistoryRepository(database_path)
        self._sessions = SessionStore(self.repository)
        self._session_id: str | None = None
        self._session_scope: tuple[str, str | None] | None = None
        self._last_heartbeat_contact: str | None = None
        self._heartbeat_job = None
        self._receiver_marker = _receiver_marker(self.repository.path) if simulation else None
        self.service = ImportService(self.repository)
        self.thread_pool = QThreadPool(self)
        self.thread_pool.setMaxThreadCount(1)
        self._active_job = None
        self._job_callback = None
        self._job_failure = None
        self._busy = False
        self._report: CSVValidationReport | None = None
        self._source_name = ""
        self._bridge = None
        self._collection_inflight = Event()
        self._pending_refresh = False
        self._pending_features = False
        self._pending_learning = False
        self.health: dict | None = None
        # Training has its own thread, so imports and other work never wait for it.
        self.training_pool = QThreadPool(self)
        self.training_pool.setMaxThreadCount(1)
        self._training_job = None
        self._collection_automatic = None
        self._completed_training = False
        self._training_stop = Event()
        self._training_action = None
        self._monitor_job = None
        self._closing = False
        self._training_signals = _TrainingSignals(self)
        self._session_inserted = 0
        self._session_duplicates = 0
        self._collection_signals = _CollectionSignals(self)
        self._collection_signals.collected.connect(self._collection_arrived)
        self._collection_signals.rejected.connect(self._show_collection_issues)
        self._collection_signals.failed.connect(self._collection_failed)
        self.dashboard = FloatingResearchDashboard(database_path, self, settings=settings)
        self._floating_reader = FloatingResearchReader(self.repository)
        self._floating_pool = QThreadPool(self)
        self._floating_pool.setMaxThreadCount(1)
        self._floating_job = None
        self._preview_mode_job = None
        self._floating_timer = QTimer(self)
        self._floating_timer.setInterval(1000)
        self._floating_timer.timeout.connect(self._refresh_floating_dashboard)
        self._floating_timer.start()
        self._build_ui(database_path)
        self.summary.mode_control.requested.connect(self._choose_preview_mode)
        self.dashboard.mode_control.requested.connect(self._choose_preview_mode)
        self.collection_timer = QTimer(self)
        self.collection_timer.setInterval(1000)
        self.collection_timer.timeout.connect(self._poll_collection)
        self.collection_timer.start()
        self.backup_timer = QTimer(self)
        self.backup_timer.setInterval(15 * 60 * 1000)
        self.backup_timer.timeout.connect(self._maintain_backup)
        self.backup_timer.start()
        self.training_timer = QTimer(self)
        self.training_timer.setInterval(60_000)
        self.training_timer.timeout.connect(self._check_history)
        self.training_timer.start()
        self.training_monitor = QTimer(self)
        self.training_monitor.setInterval(1500)
        self.training_monitor.timeout.connect(self._monitor_training)
        self.training_monitor.start()
        self._timers = (
            self._floating_timer,
            self.collection_timer,
            self.backup_timer,
            self.training_timer,
            self.training_monitor,
        )
        self._checked_records = None
        self._checked_sync = (0, 0)
        self._recovery_job = None
        if simulation:
            self._fill_simulation_fields()
        self._restore_settings()
        self._update_controls()
        self.refresh()

    def _build_ui(self, database_path: Path):
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(20, 16, 20, 12)
        layout.setSpacing(12)
        heading = QHBoxLayout()
        heading.setSpacing(10)
        icon = QLabel()
        icon.setPixmap(self.windowIcon().pixmap(34, 34))
        heading.addWidget(icon)
        title = _label("WinGo AI Research", "title")
        title.setWordWrap(False)
        heading.addWidget(title)
        mode = _label("SIMULATOR" if self.simulation else "RECORDED", "modeBadge")
        mode.setToolTip(
            "Synthetic results in a separate database"
            if self.simulation
            else "Your local collection database"
        )
        mode.setWordWrap(False)
        heading.addWidget(mode)
        heading.addStretch()
        self._build_session_panel()
        self.advanced_view_button = QPushButton("Advanced view")
        self.advanced_view_button.clicked.connect(
            lambda: self._set_advanced_view(not self._advanced_view)
        )
        heading.addWidget(self.advanced_view_button)
        self.features_button = QPushButton("Feature research")
        self.features_button.clicked.connect(self.show_features)
        self.learning_button = QPushButton("AI dashboard")
        self.learning_button.clicked.connect(self.show_learning)
        heading.addWidget(self.learning_button)
        heading.addWidget(self.features_button)
        heading.addWidget(self.dashboard_button)
        layout.addLayout(heading)
        layout.addWidget(self.session_panel)

        self.workspace = QWidget()
        workspace = QVBoxLayout(self.workspace)
        workspace.setContentsMargins(0, 0, 0, 0)
        workspace.setSpacing(layout.spacing())
        layout.addWidget(self.workspace)
        self.summary = RoundSummary()
        workspace.addWidget(self.summary)
        self.metrics = QFrame()
        self.metrics.setObjectName("card")
        metrics = QHBoxLayout(self.metrics)
        metrics.setContentsMargins(14, 8, 14, 8)
        self.record_count = _label("—", "metricSmall")
        self.new_record_count = _label("0", "metricSmall")
        self.duplicate_count = _label("0", "metricSmall")
        self.gap_count = _label("—", "metricSmall")
        self.database_state = _label("Connecting", "metricSmall")
        self.database_state.setToolTip(str(database_path.resolve()))
        self.latest_period = _label("—", "metricSmall")
        for name, value in (
            ("Stored", self.record_count),
            ("This session", self.new_record_count),
            ("Duplicates", self.duplicate_count),
            ("Missing", self.gap_count),
            ("Database", self.database_state),
            ("Latest period", self.latest_period),
        ):
            metric = QVBoxLayout()
            metric.setSpacing(2)
            metric.addWidget(_label(name, "muted"))
            metric.addWidget(value)
            metrics.addLayout(metric, 2 if value is self.latest_period else 1)
        workspace.addWidget(self.metrics)

        self.import_panel = QFrame()
        self.import_panel.setObjectName("card")
        imports = QVBoxLayout(self.import_panel)
        controls = QHBoxLayout()
        self.choose_button = QPushButton("Choose file…")
        self.choose_button.clicked.connect(self.choose_csv)
        controls.addWidget(self.choose_button)
        controls.addWidget(_label("Time zone for rows without an offset"))
        self.timezone = QComboBox()
        self.timezone.setEditable(True)
        self.timezone.addItems(["UTC", "Asia/Kolkata", "Europe/London", "America/New_York"])
        self.timezone.setToolTip("Applies when you choose a file to validate")
        controls.addWidget(self.timezone)
        controls.addStretch()
        self.close_import = QPushButton("Cancel import")
        self.close_import.clicked.connect(self._cancel_import)
        controls.addWidget(self.close_import)
        imports.addLayout(controls)
        self.preview_summary = _label("", "muted")
        imports.addWidget(self.preview_summary)
        self.commit_controls = QWidget()
        self.commit_controls.setObjectName("commitControls")
        commit = QHBoxLayout(self.commit_controls)
        commit.setContentsMargins(0, 0, 0, 0)
        self.partial = QCheckBox("Skip invalid rows")
        self.partial.toggled.connect(self._update_controls)
        self.commit_button = QPushButton("Import validated records")
        self.commit_button.setObjectName("primary")
        self.commit_button.setEnabled(False)
        self.commit_button.clicked.connect(self.commit)
        commit.addWidget(self.partial)
        commit.addStretch()
        commit.addWidget(self.commit_button)
        imports.addWidget(self.commit_controls)
        workspace.addWidget(self.import_panel)
        self.import_panel.hide()
        self.commit_controls.hide()

        self.tabs = QTabWidget()
        toolbar = QWidget()
        actions = QHBoxLayout(toolbar)
        actions.setContentsMargins(0, 0, 0, 4)
        self.history_count = _label("", "muted")
        self.history_count.setWordWrap(False)
        actions.addWidget(self.history_count)
        self.import_button = QPushButton("Import…")
        self.import_button.clicked.connect(self._open_import)
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.clicked.connect(self.refresh)
        self.export_button = QPushButton("Export CSV")
        self.export_button.clicked.connect(self.choose_export)
        for button in (self.refresh_button, self.import_button, self.export_button):
            button.setObjectName("toolbarButton")
            actions.addWidget(button)
        self.tabs.setCornerWidget(toolbar)
        self.history = _table(
            [
                "Period ID",
                "Number",
                "Colour",
                "Size",
                "Timestamp (UTC)",
                "Time kind",
                "Collected at (UTC)",
                "Data source",
            ]
        )
        self.issues = _table(["CSV line", "Field", "Validation issue"])
        self.gaps = _table(["First missing (numeric)", "Last missing (numeric)", "Count"])
        self.history.setObjectName("roundHistory")
        self.history.setShowGrid(False)
        self.history.verticalHeader().setDefaultSectionSize(36)
        self.history.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.history_empty = _label(
            "No results yet. Set up Chrome, import a file or start the simulator.", "muted"
        )
        self.history_empty.setParent(self.history.viewport())
        self.history_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.history_empty.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        empty = QVBoxLayout(self.history.viewport())
        empty.addWidget(self.history_empty)
        self.tabs.addTab(self.history, "History")
        self.preview_details = PreviewDetails()
        self.preview_details.details.hide()
        self.tabs.addTab(self.preview_details, "Predictions")
        self._displayed_preview_mode = False
        self.tabs.addTab(self.issues, "Validation issues")
        self.tabs.addTab(self.gaps, "Gaps")
        self.conflicts = _table(
            ["Period ID", "Detected at (UTC)", "Data source", "Incoming result"]
        )
        self.tabs.addTab(self.conflicts, "Conflicts")
        self._build_collection_tab()
        self._build_analysis_tab()
        self._build_models_tab()
        self._build_training_tab()
        self._build_streaks_tab()
        self._build_settings_tab()
        self._build_pattern_tab()
        self._build_feature_window()
        self._build_learning_window()
        self._build_nav_rail()
        body = QHBoxLayout()
        body.setSpacing(10)
        body.addWidget(self._nav_rail)
        body.addWidget(self.tabs, 1)
        layout.addLayout(body, 1)
        self.gap_help = _label(
            "Gaps count missing counters within a date and series. "
            "Date/series boundaries have unknown missing counts; no rounds are invented.",
            "muted",
        )
        layout.addWidget(self.gap_help)
        footer = QHBoxLayout()
        self.notice = _label("Local database  ·  " + database_path.name, "muted")
        self.notice.setToolTip(str(database_path.resolve()))
        footer.addWidget(self.notice, 1)
        warning = _label(WARNING, "muted")
        warning.setWordWrap(False)
        footer.addWidget(warning)
        layout.addLayout(footer)
        self.tabs.currentChanged.connect(self._workspace_changed)
        self._set_advanced_view(False)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setMaximumHeight(5)
        self.progress.hide()
        layout.addWidget(self.progress)

    def _build_session_panel(self):
        panel = self.session_panel = ResearchSessionPanel(self)
        panel.start_button.clicked.connect(self.start_session)
        panel.stop_button.clicked.connect(self.stop_session)
        panel.automatic.clicked.connect(self.set_automatic_training)
        self.dashboard_button = panel.dashboard_button
        self.dashboard_button.clicked.connect(self.show_dashboard)
        panel.setup_button.clicked.connect(self._open_collection)
        panel.history_button.clicked.connect(self.return_to_history)
        panel.history_button.setVisible(self.simulation)

    def _build_nav_rail(self):
        self._nav_rail = QWidget()
        self._nav_rail.setObjectName("navRail")
        self._nav_rail.setFixedWidth(150)
        nav = QVBoxLayout(self._nav_rail)
        nav.setContentsMargins(6, 10, 6, 10)
        nav.setSpacing(2)
        self._nav_targets = {
            "dashboard": self.history,
            "models": self.models_tab,
            "training": self.training_tab,
            "streaks": self.streaks_tab,
            "history": self.history,
            "settings": self.settings_tab,
        }
        self._nav_buttons = {}
        self._nav_key = "dashboard"
        self._report_loading = False
        self._report_loaded_at = None
        self._report_notes = []
        for page in (self.models_tab, self.training_tab, self.streaks_tab):
            note = _label("", "muted")
            note.hide()
            page.layout().insertWidget(0, note)
            self._report_notes.append(note)
        for key, title in (
            ("dashboard", "Dashboard"),
            ("models", "AI Models"),
            ("training", "Training"),
            ("streaks", "Streak Analysis"),
            ("history", "History"),
            ("settings", "Settings"),
        ):
            button = QPushButton(title)
            button.setObjectName("navButton")
            button.setCheckable(True)
            button.clicked.connect(lambda _checked=False, k=key: self.show_page(k))
            nav.addWidget(button)
            self._nav_buttons[key] = button
        nav.addStretch()
        self.tabs.tabBar().setVisible(False)
        self.tabs.currentChanged.connect(self._sync_nav)
        self.show_page("dashboard")

    @Slot(str)
    def show_page(self, key: str) -> None:
        target = self._nav_targets.get(key)
        if target is not None:
            self._nav_key = key
            self.tabs.setCurrentWidget(target)
        self._sync_nav()
        if key in ("models", "training", "streaks", "settings"):
            self._load_report_pages()

    def _load_report_pages(self) -> None:
        """Read the report behind these pages, at most every ten minutes: it is slow to build."""
        loaded = self._report_loaded_at
        if self._report_loading or (loaded is not None and monotonic() - loaded < 600):
            return
        self._report_loading = True
        self._note_report("Loading the saved results. This can take up to a minute.")
        self.load_learning()

    def _note_report(self, text: str) -> None:
        for note in self._report_notes:
            note.setText(text)
            note.setVisible(bool(text))

    def _report_failed(self, message: str) -> None:
        self._report_loading = False
        self._note_report("Could not load these results. Open the page again to retry.")
        self._job_failure = None
        self._job_failed(message)

    def _sync_nav(self, *_) -> None:
        current = self.tabs.currentWidget()
        if current is self.preview_details:
            current = self.history  # The dashboard's own cards, opened on the Predictions page.
            self._nav_key = "dashboard"
        # Dashboard and History share one page; only the entry that was chosen lights up.
        if self._nav_targets.get(self._nav_key) is not current:
            self._nav_key = next(
                (key for key, page in self._nav_targets.items() if page is current), None
            )
        for key, button in self._nav_buttons.items():
            button.setChecked(key == self._nav_key)

    def _build_models_tab(self):
        self.models_tab = panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.addWidget(
            _label(
                "Every model family and checkpoint: training/validation status, accuracy by "
                "target, evaluated rounds and streak ranges. The validated champion and the "
                "research-preview checkpoint are marked; neither is ranked above the other "
                "on historical accuracy alone.",
                "muted",
            )
        )
        controls = QHBoxLayout()
        controls.addWidget(_label("Target"))
        self.models_target_filter = QComboBox()
        self.models_target_filter.addItem("All targets", None)
        for target in ("number", "colour", "size"):
            self.models_target_filter.addItem(target.title(), target)
        self.models_target_filter.currentIndexChanged.connect(self._filter_models_table)
        controls.addWidget(self.models_target_filter)
        controls.addWidget(_label("Family"))
        self.models_family_filter = QComboBox()
        self.models_family_filter.addItem("All families", None)
        self.models_family_filter.currentIndexChanged.connect(self._filter_models_table)
        controls.addWidget(self.models_family_filter)
        controls.addStretch()
        self.open_ai_dashboard_button = QPushButton("Open full AI dashboard")
        self.open_ai_dashboard_button.clicked.connect(self.show_learning)
        controls.addWidget(self.open_ai_dashboard_button)
        layout.addLayout(controls)
        self.models_table = _table(
            [
                "Model",
                "Version",
                "Role",
                "Number acc.",
                "Colour acc.",
                "Size acc.",
                "Evaluated",
                "Correct streak (min\u2013max)",
                "Incorrect streak (min\u2013max)",
                "Last trained",
            ]
        )
        self.models_table.setSortingEnabled(True)
        layout.addWidget(self.models_table, 1)
        self._models_rows: list[tuple] = []
        self.tabs.addTab(panel, "AI Models")

    def _build_training_tab(self):
        self.training_tab = panel = QWidget()
        layout = QVBoxLayout(panel)
        self.training_automatic = QCheckBox("Automatic training")
        self.training_automatic.clicked.connect(self.set_automatic_training)
        layout.addWidget(self.training_automatic)
        status = QFrame()
        status.setObjectName("card")
        grid = QGridLayout(status)
        self.training_status_label = _label("—", "metricSmall")
        self.training_model_label = _label("—", "metricSmall")
        self.training_eligible_label = _label("—", "metricSmall")
        self.training_needed_label = _label("—", "metricSmall")
        self.training_last_label = _label("—", "metricSmall")
        self.training_resources_label = _label("—", "metricSmall")
        for column, (caption, value) in enumerate(
            (
                ("Status", self.training_status_label),
                ("Model being trained", self.training_model_label),
                ("New eligible records", self.training_eligible_label),
                ("Records needed next cycle", self.training_needed_label),
                ("Last completed training", self.training_last_label),
                ("Resource profile", self.training_resources_label),
            )
        ):
            cell = QVBoxLayout()
            cell.addWidget(_label(caption, "muted"))
            cell.addWidget(value)
            grid.addLayout(cell, column // 3, column % 3)
        layout.addWidget(status)
        buttons = QHBoxLayout()
        self.training_pause_button = QPushButton("Pause training")
        self.training_pause_button.clicked.connect(self.toggle_pause_training)
        buttons.addWidget(self.training_pause_button)
        self.training_manual_button = QPushButton("Train now")
        self.training_manual_button.clicked.connect(self.toggle_training)
        buttons.addWidget(self.training_manual_button)
        buttons.addStretch()
        self.open_training_details_button = QPushButton("Full training history && checkpoints")
        self.open_training_details_button.clicked.connect(self.show_learning)
        buttons.addWidget(self.open_training_details_button)
        layout.addLayout(buttons)
        layout.addWidget(_label("Checkpoint versions, resource usage and training history are " "available in the full AI dashboard.", "muted"))
        layout.addStretch()
        self.tabs.addTab(panel, "Training")

    def _build_streaks_tab(self):
        self.streaks_tab = panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.addWidget(
            _label(
                "Per-model correct/incorrect streak ranges, current streak, totals, accuracy "
                "and evaluation coverage.",
                "muted",
            )
        )
        controls = QHBoxLayout()
        controls.addWidget(_label("Rounds"))
        self.streaks_scope_filter = QComboBox()
        self.streaks_scope_filter.addItem("Full history", "full")
        self.streaks_scope_filter.addItem("Identical unseen periods (prospective)", "matched")
        self.streaks_scope_filter.currentIndexChanged.connect(self._filter_streaks_tables)
        controls.addWidget(self.streaks_scope_filter)
        controls.addStretch()
        layout.addLayout(controls)
        self.streaks_target_tabs = QTabWidget()
        self.streaks_tables: dict[str, QTableWidget] = {}
        for target in ("number", "colour", "size"):
            table = _table(
                [
                    "Model",
                    "Evidence",
                    "Min streak (correct)",
                    "Max streak (correct)",
                    "Avg streak (correct)",
                    "Min streak (incorrect)",
                    "Max streak (incorrect)",
                    "Avg streak (incorrect)",
                    "Current streak",
                    "Correct",
                    "Incorrect",
                    "Accuracy",
                    "Evaluated",
                ]
            )
            self.streaks_tables[target] = table
            self.streaks_target_tabs.addTab(table, target.title())
        layout.addWidget(self.streaks_target_tabs, 1)
        self._streaks_rows: dict = {}
        self.tabs.addTab(panel, "Streak Analysis")

    def _build_settings_tab(self):
        self.settings_tab = panel = QWidget()
        layout = QVBoxLayout(panel)

        def group(title, description):
            frame = QFrame()
            frame.setObjectName("card")
            box = QVBoxLayout(frame)
            box.addWidget(_label(title, "sectionTitle"))
            box.addWidget(_label(description, "muted"))
            layout.addWidget(frame)
            return box

        chrome = group(
            "Chrome connection",
            "Pairing, port and the authorized history page used to collect rounds.",
        )
        self.settings_chrome_status = _label("—", "muted")
        chrome.addWidget(self.settings_chrome_status)
        open_chrome = QPushButton("Open Chrome connection setup")
        open_chrome.clicked.connect(lambda: self._open_settings_target(self.collection_panel))
        chrome.addWidget(open_chrome)

        session = group(
            "Session management",
            "Start, stop and monitor the research session, and the floating dashboard.",
        )
        open_dashboard_page = QPushButton("Go to Dashboard")
        open_dashboard_page.clicked.connect(lambda: self.show_page("dashboard"))
        session.addWidget(open_dashboard_page)

        training = group(
            "Automatic training",
            "Retrain automatically once enough new eligible records arrive.",
        )
        self.settings_automatic = QCheckBox("Automatic training")
        self.settings_automatic.clicked.connect(self.set_automatic_training)
        training.addWidget(self.settings_automatic)

        resources = group(
            "Resource profiles",
            "CPU/GPU usage and concurrency limits used while training.",
        )
        open_resources = QPushButton("Open resource settings")
        open_resources.clicked.connect(self.show_learning)
        resources.addWidget(open_resources)

        preferences = group(
            "Model research preferences",
            "Choose between the validated champion and the research-preview checkpoint.",
        )
        open_preferences = QPushButton("Go to Dashboard display mode")
        open_preferences.clicked.connect(lambda: self.show_page("dashboard"))
        preferences.addWidget(open_preferences)

        appearance = group("Appearance", "Switch between the dark and light theme.")
        theme_row = QHBoxLayout()
        self.theme_dark_button = QPushButton("Dark")
        self.theme_dark_button.setCheckable(True)
        self.theme_dark_button.setChecked(True)
        self.theme_dark_button.clicked.connect(lambda: self.set_app_theme("dark"))
        self.theme_light_button = QPushButton("Light")
        self.theme_light_button.setCheckable(True)
        self.theme_light_button.clicked.connect(lambda: self.set_app_theme("light"))
        theme_row.addWidget(self.theme_dark_button)
        theme_row.addWidget(self.theme_light_button)
        theme_row.addStretch()
        appearance.addLayout(theme_row)

        layout.addStretch()
        self.tabs.addTab(panel, "Settings")

    def _open_settings_target(self, widget) -> None:
        self.tabs.setCurrentWidget(widget)
        self._sync_nav()

    def _build_collection_tab(self):
        panel = QWidget()
        panel.setObjectName("collectionSetup")
        form = QVBoxLayout(panel)
        form.setContentsMargins(16, 14, 16, 14)
        form.setSpacing(10)
        form.addWidget(
            _label(
                "Simulator settings" if self.simulation else "1   Connect your page", "sectionTitle"
            )
        )
        form.addWidget(
            _label(
                "This workspace uses generated rounds. Return to recorded history for Chrome."
                if self.simulation
                else "Paste the exact address of the history tab. Only visible, completed rounds "
                "are collected. The extension never reads sign-in details or places bets.",
                "muted",
            )
        )
        fields = QGridLayout()
        fields.setColumnStretch(1, 1)
        fields.setHorizontalSpacing(12)
        fields.setVerticalSpacing(8)
        self.authorized_url = QLineEdit()
        self.authorized_url.setPlaceholderText("https://example.com/authorized-history-page")
        self.collection_game = QLineEdit()
        self.collection_game.setPlaceholderText("Game ID for this history database")
        self.collection_game.setToolTip(
            "Set a Game ID to pair this database to one game. Legacy collection can leave it blank."
        )
        self.collection_source = QLineEdit()
        self.collection_source.setPlaceholderText("Automatically derived from the authorized URL")
        self.collection_port = QLineEdit("8765")
        self.collection_port.setMaximumWidth(100)
        self.collection_token = QLineEdit()
        self.collection_token.setReadOnly(True)
        self.collection_token.setEchoMode(QLineEdit.EchoMode.Password)
        fields.addWidget(_label("History URL"), 0, 0)
        fields.addWidget(self.authorized_url, 0, 1)
        fields.addWidget(_label("Game ID"), 1, 0)
        fields.addWidget(self.collection_game, 1, 1)
        self.source_caption = _label("Source ID")
        fields.addWidget(self.source_caption, 2, 0)
        fields.addWidget(self.collection_source, 2, 1)
        form.addLayout(fields)
        self.permission = QCheckBox(
            "I have permission to collect this page's history for the game in this database."
        )
        self.permission.toggled.connect(self._update_controls)
        form.addWidget(self.permission)
        form.addWidget(
            _label(
                "Optional Chrome pairing" if self.simulation else "2   Pair Chrome", "sectionTitle"
            )
        )
        pairing = QHBoxLayout()
        pairing.addWidget(_label("Port"))
        pairing.addWidget(self.collection_port)
        pairing.addWidget(_label("Pairing token"))
        self.collection_token.setPlaceholderText("Available after you start collection")
        pairing.addWidget(self.collection_token, 1)
        self.copy_token_button = QPushButton("Copy pairing token")
        self.copy_token_button.clicked.connect(self._copy_token)
        pairing.addWidget(self.copy_token_button)
        form.addLayout(pairing)
        buttons = QHBoxLayout()
        self.start_button = QPushButton("Start Collection")
        self.start_button.setObjectName("primary")
        self.start_button.clicked.connect(self.start_session)
        self.stop_button = QPushButton("Stop Collection")
        self.stop_button.clicked.connect(self.stop_collection)
        buttons.addWidget(self.start_button)
        buttons.addWidget(self.stop_button)
        self.collection_status = _label("Stopped. No Chrome connection is active.")
        buttons.addWidget(self.collection_status, 1)
        form.addLayout(buttons)
        form.addWidget(
            _label(
                "Copy the token into the extension. Select Start Collection in Chrome "
                "and keep the history table visible. Pair again after restarting the app.",
                "muted",
            )
        )
        self.collection_summary = _label("Database records — · Latest completed period —", "muted")
        self.collection_contact = _label("Browser contact —", "muted")
        form.addWidget(self.collection_summary)
        form.addWidget(self.collection_contact)
        self.sync_errors = _table(["Collection error (UTC)", "Source", "Details"])
        self.sync_errors.setMaximumHeight(125)
        form.addWidget(self.sync_errors)
        extension = QHBoxLayout()
        self.extension_button = QPushButton("Show Chrome extension folder")
        self.extension_button.setToolTip(
            "Copies the extension to your data folder and opens it, ready for "
            "Chrome's Load unpacked"
        )
        self.extension_button.clicked.connect(self.show_extension)
        self.extension_folder = _label("", "muted")
        extension.addWidget(self.extension_button)
        extension.addWidget(self.extension_folder, 1)
        form.addLayout(extension)
        self.backup_status = _label("Automatic backups: checking on startup…", "muted")
        form.addWidget(self.backup_status)
        form.addStretch()
        # Its natural height would otherwise become the minimum height of the window.
        self.collection_panel = QScrollArea()
        self.collection_panel.setFrameShape(QFrame.Shape.NoFrame)
        self.collection_panel.setWidgetResizable(True)
        self.collection_panel.setWidget(panel)
        tab_name = "Simulator" if self.simulation else "Chrome collection"
        self.tabs.addTab(self.collection_panel, tab_name)
        self.open_page_button = QPushButton("Open simulated page")
        self.open_page_button.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(self.authorized_url.text()))
        )
        self.open_page_button.setVisible(self.simulation)
        fields.addWidget(self.open_page_button, 0, 2)
        if self.simulation:
            self.simulation_pace = QComboBox()
            self.simulation_pace.addItem("30 seconds per round", NORMAL_INTERVAL)
            self.simulation_pace.addItem("Accelerated · 1 second per round", ACCELERATED_INTERVAL)
            saved_pace = self._setting("simulator-interval", NORMAL_INTERVAL, int)
            self.simulation_pace.setCurrentIndex(max(0, self.simulation_pace.findData(saved_pace)))
            self.simulation_pace.currentIndexChanged.connect(self._change_simulation_pace)
            fields.addWidget(_label("Simulation pace"), 5, 0)
            fields.addWidget(self.simulation_pace, 5, 1, 1, 2)

    def _copy_token(self):
        if self.collection_token.text():
            QApplication.clipboard().setText(self.collection_token.text())
            self.copy_token_button.setText("Token copied")
            QTimer.singleShot(1800, self._reset_copy_button)

    def _reset_copy_button(self):
        self.copy_token_button.setText("Copy pairing token")

    def _fill_simulation_fields(self):
        self.permission.setChecked(True)  # the page and its results belong to this app
        self.permission.hide()
        self.collection_game.setText(GAME)
        self.collection_source.setText(SOURCE)
        for field in (self.authorized_url, self.collection_game, self.collection_source):
            field.setReadOnly(True)
        self.authorized_url.setPlaceholderText("Shown after the session starts")

    @Slot()
    def _change_simulation_pace(self):
        interval = self.simulation_pace.currentData()
        self._write_setting("simulator-interval", interval)
        if self._simulation_feed is not None:
            self._simulation_feed.set_interval(interval)

    def _build_analysis_tab(self):
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.addWidget(
            _label(
                "Historical frequencies, contiguous streaks/transitions, "
                "and limited randomness checks. Missing periods reset every sequence window. "
                "Random reference predictions are saved "
                "with their actual correct/incorrect outcomes; no prediction model is trained."
            )
        )
        controls = QHBoxLayout()
        self.analysis_order = QComboBox()
        self.analysis_order.addItem("Numeric period proxy · event chronology unverified", "period")
        self.analysis_order.addItem(
            "Event timestamps · requires known distinct event times", "event"
        )
        controls.addWidget(self.analysis_order, 1)
        self.analysis_button = QPushButton("Analyze && save random baseline")
        self.analysis_button.clicked.connect(self.analyze_stored_history)
        controls.addWidget(self.analysis_button)
        layout.addLayout(controls)
        self.analysis_text = QPlainTextEdit()
        self.analysis_text.setReadOnly(True)
        self.analysis_text.setPlaceholderText(
            "Results will distinguish observed sample proportions from future probabilities. "
            "Collection time is never substituted for event time in chronological evaluation."
        )
        layout.addWidget(self.analysis_text, 1)
        self.tabs.addTab(panel, "Historical analysis")

    @Slot()
    def analyze_stored_history(self):
        if self._busy or self._collection_inflight.is_set():
            return
        from ..research import analyze_database

        order = self.analysis_order.currentData()
        self._run_job(lambda: analyze_database(self.repository, order=order), self._show_analysis)

    def _show_analysis(self, report):
        from ..research import render_report

        self.analysis_text.setPlainText(render_report(report))
        self.record_count.setText(f"{report['actual_database_records']:,}")
        self.notice.setText(
            f"Analysis saved: {report['artifacts']['report_markdown']}. "
            "Random references evaluated offline; Phase 3 has not started."
        )

    def _build_pattern_tab(self):
        from .pattern_tab import PatternTab

        self.patterns = PatternTab(self)
        self.patterns.analyze_button.clicked.connect(self.analyze_patterns)
        self.patterns.export_button.clicked.connect(self.choose_pattern_export)
        self.tabs.addTab(self.patterns, "Pattern Analysis")

    @Slot()
    def analyze_patterns(self):
        if self._busy or self._collection_inflight.is_set():
            return
        from ..pattern_report import analyze_repository

        order = self.patterns.order_choice.currentData()
        self._run_job(lambda: analyze_repository(self.repository, order=order), self._show_patterns)

    def _show_patterns(self, result):
        self.patterns.show_result(result)
        totals = result[0]["hypothesis_summary"]
        self.notice.setText(
            f"Pattern analysis finished: {totals['tested']} patterns tested, "
            f"{totals['unusual']} unusual. Not saved until you export it."
        )

    @Slot()
    def choose_pattern_export(self):
        path = QFileDialog.getExistingDirectory(self, "Choose a folder for the pattern export")
        if path:
            self.export_patterns(Path(path))

    def export_patterns(self, directory: Path):
        if self.patterns.report is None:
            return
        from ..pattern_report import export_patterns

        report, sequence = self.patterns.report, self.patterns.sequence
        self._run_job(
            lambda: export_patterns(report, sequence, directory),
            lambda saved: self.notice.setText(
                f"Pattern analysis exported to {saved['artifacts']['directory']}"
            ),
        )

    def _build_feature_window(self):
        from .feature_window import FeatureWindow

        self.features = FeatureWindow(self)
        self.features.opened.connect(self.load_features)
        self.features.refresh_button.clicked.connect(self.refresh_features)
        self.features.verify_button.clicked.connect(self.verify_features)
        self.features.export_button.clicked.connect(self.choose_feature_export)

    @Slot()
    def show_features(self):
        self.features.show()
        self.features.raise_()
        self.features.activateWindow()

    @Slot()
    def load_features(self):
        self._pending_features = self._busy
        if self._busy:
            return
        from ..feature_report import overview

        self._run_job(lambda: overview(self.repository), self.features.show_overview)

    @Slot()
    def refresh_features(self):
        if self._busy or self._collection_inflight.is_set():
            return
        from ..feature_report import overview
        from ..feature_store import FeatureStore, FeatureStoreError

        def execute():
            update = FeatureStore(self.repository).update(trigger="manual")
            if update.status == "failed":
                raise FeatureStoreError(update.message)
            return overview(self.repository)

        self._run_job(execute, self.features.show_overview)

    @Slot()
    def verify_features(self):
        if self._busy or self._collection_inflight.is_set():
            return
        from ..feature_report import research_repository

        level = self.features.level_choice.currentData()
        reorderings = self.features.reorderings
        self.features.status.setText("Checking features against chance…")
        self._run_job(
            lambda: research_repository(self.repository, level=level, reorderings=reorderings),
            self.features.show_report,
        )

    @Slot()
    def choose_feature_export(self):
        path = QFileDialog.getExistingDirectory(
            self.features, "Choose a folder for the feature export"
        )
        if path:
            self.export_features(Path(path))

    def export_features(self, directory: Path):
        if self.features.report is None:
            return
        from ..feature_report import export_features

        report = self.features.report
        self._run_job(
            lambda: export_features(report, self.repository, directory),
            lambda saved: self.features.status.setText(
                f"Feature research exported to {saved['artifacts']['directory']}"
            ),
        )

    def _build_learning_window(self):
        from .learning_window import LearningWindow

        self.learning = LearningWindow(self)
        self.learning.opened.connect(self.load_learning)
        self.learning.pause_button.clicked.connect(self.toggle_pause_training)
        self.learning.rollback_button.clicked.connect(self.rollback_training)
        self.learning.train_button.clicked.connect(self.toggle_training)
        self.learning.export_button.clicked.connect(self.choose_learning_export)
        self.learning.diagnostics_button.clicked.connect(self.choose_diagnostics_export)
        self.learning.automatic.clicked.connect(self.set_automatic_training)
        self.learning.resources_changed.connect(self.set_training_resources)
        self.learning.interval_changed.connect(self.set_retraining_interval)
        self._training_signals.stage.connect(self.learning.show_stage)
        self._training_signals.progress.connect(self.learning.show_progress)
        self._training_signals.job.connect(self.learning.show_job)
        self._training_signals.job.connect(self._show_retraining_job)

    @Slot()
    def show_learning(self):
        self.learning.show()
        self.learning.raise_()
        self.learning.activateWindow()

    def _show_report(self, report: dict) -> None:
        """Feed one already-computed dashboard report to every view that shows it."""
        self.learning.show_report(report)
        self._last_report = report
        self._report_loading = False
        self._report_loaded_at = monotonic()
        self._note_report("")
        self._update_models_tab(report)
        self._update_training_tab(report)
        self._update_streaks_tab(report)
        self._update_settings_tab(report)

    def _update_models_tab(self, report: dict) -> None:
        from ..research_preview import MODEL_ID as PREVIEW_MODEL_ID

        self._models_rows = []
        champion_id = report.get("champion") and report["champion"].get("model_id")
        status_by_key = {entry["key"]: entry["status"] for entry in report.get("selector", [])}
        streaks_by_model: dict[str, dict[str, dict]] = defaultdict(dict)
        for row in report.get("streaks", {}).get("rows", []):
            # One figure per model: historical simulation, or live rounds if it has none.
            if row["scope"] == FULL and (
                row["evidence"] == SIMULATION
                or row["target"] not in streaks_by_model[row["model"]]
            ):
                streaks_by_model[row["model"]][row["target"]] = row
        families = set()
        for model in report.get("models", []):
            model_id = model["model_id"]
            per_target = streaks_by_model.get(model_id, {})
            any_row = next(iter(per_target.values()), None)
            role = []
            if model_id == champion_id:
                role.append("Validated champion")
            if model_id == PREVIEW_MODEL_ID:
                role.append("Research preview")
            families.add(model["model_name"])

            def pct(target):
                row = per_target.get(target)
                if not row or row.get("accuracy") is None:
                    return "—"
                return f"{row['accuracy'] * 100:.1f}%"

            def streak_range(key):
                row = per_target.get("number") or any_row
                if not row or row.get(f"{key}_shortest") is None:
                    return "—"
                return f"{row[f'{key}_shortest']}\u2013{row[f'{key}_longest']}"

            self._models_rows.append(
                (
                    model["model_name"],
                    model_id,
                    str(model["model_version"]),
                    " · ".join(role) or status_by_key.get(model_id, "Unvalidated"),
                    pct("number"),
                    pct("colour"),
                    pct("size"),
                    str(any_row["evaluated"]) if any_row else "0",
                    streak_range("correct"),
                    streak_range("incorrect"),
                    (model.get("created_at") or "—")[:19],
                )
            )
        previous_family = self.models_family_filter.currentData()
        self.models_family_filter.blockSignals(True)
        self.models_family_filter.clear()
        self.models_family_filter.addItem("All families", None)
        for family in sorted(families):
            self.models_family_filter.addItem(family, family)
        if previous_family:
            self.models_family_filter.setCurrentIndex(
                max(0, self.models_family_filter.findData(previous_family))
            )
        self.models_family_filter.blockSignals(False)
        self._filter_models_table()

    def _filter_models_table(self, *_) -> None:
        target = self.models_target_filter.currentData()
        family = self.models_family_filter.currentData()
        target_column = {None: None, "number": 3, "colour": 4, "size": 5}[target]
        self.models_table.setSortingEnabled(False)
        self.models_table.setRowCount(0)
        for family_name, model_id, version, role, number, colour, size, *rest in self._models_rows:
            if family and family_name != family:
                continue
            row_index = self.models_table.rowCount()
            self.models_table.insertRow(row_index)
            values = [family_name, version, role, number, colour, size, *rest]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if target_column is not None and column not in (0, 1, 2, target_column):
                    item.setForeground(QColor("#6a7a8c"))
                self.models_table.setItem(row_index, column, item)
        self.models_table.setSortingEnabled(True)

    def _update_training_tab(self, report: dict) -> None:
        training = report.get("training", {})
        self.training_automatic.setChecked(bool(training.get("automatic")))
        self.training_status_label.setText(str(training.get("message") or training.get("status") or "—"))
        job = training.get("job")
        self.training_model_label.setText(job.get("challenger_id", "—") if job else "Idle")
        self.training_eligible_label.setText(str(training.get("total_models", "—")))
        self.training_needed_label.setText(str(training.get("rounds_needed") or "0"))
        self.training_last_label.setText((training.get("last_trained_at") or "Never")[:19])
        registry = report.get("registry", {})
        resources = registry.get("resources", {})
        profile_key = resources.get("profile")
        profiles = resources.get("profiles", {})
        self.training_resources_label.setText(profiles.get(profile_key, profile_key or "—"))
        self.training_pause_button.setText(
            "Resume training" if self.learning.pause_button.text() == "Resume" else "Pause training"
        )

    def _update_streaks_tab(self, report: dict) -> None:
        self._streaks_rows = report.get("streaks", {})
        self._filter_streaks_tables()

    def _filter_streaks_tables(self, *_) -> None:
        report = self._streaks_rows or {}
        want_matched = self.streaks_scope_filter.currentData() == "matched"
        grouped: dict[str, list] = defaultdict(list)
        for row in report.get("rows", []):
            is_matched = row["scope"] == MATCHED
            if is_matched != want_matched:
                continue
            grouped[row["target"]].append(row)
        for target, table in self.streaks_tables.items():
            table.setSortingEnabled(False)
            table.setRowCount(0)
            for row in grouped.get(target, []):
                index = table.rowCount()
                table.insertRow(index)
                accuracy = f"{row['accuracy'] * 100:.1f}%" if row.get("accuracy") is not None else "—"
                values = [
                    row["model"],
                    row["evidence"],
                    row.get("correct_shortest") if row.get("correct_shortest") is not None else "—",
                    row.get("correct_longest") if row.get("correct_longest") is not None else "—",
                    f"{row['correct_average']:.1f}" if row.get("correct_average") is not None else "—",
                    row.get("incorrect_shortest") if row.get("incorrect_shortest") is not None else "—",
                    row.get("incorrect_longest") if row.get("incorrect_longest") is not None else "—",
                    f"{row['incorrect_average']:.1f}" if row.get("incorrect_average") is not None else "—",
                    f"{row['current']} {row['current_length']}" if row.get("current") else "—",
                    str(row.get("correct", "—")),
                    str(row.get("incorrect", "—")),
                    accuracy,
                    str(row.get("evaluated", "—")),
                ]
                for column, value in enumerate(values):
                    table.setItem(index, column, QTableWidgetItem(str(value)))
            table.setSortingEnabled(True)

    def _update_settings_tab(self, report: dict) -> None:
        self.settings_automatic.setChecked(bool(report.get("training", {}).get("automatic")))
        self.settings_chrome_status.setText(self.collection_status.text())

    def set_app_theme(self, name: str) -> None:
        from . import theme

        dark = name != "light"
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(theme.stylesheet(dark))
        self.summary.set_theme(dark)
        self.theme_dark_button.setChecked(dark)
        self.theme_light_button.setChecked(not dark)
        if self._settings is not None:
            self._settings.setValue("app/theme", "dark" if dark else "light")

    @Slot()
    def load_learning(self):
        self._pending_learning = self._busy
        if self._busy:
            return
        from ..learning_report import dashboard

        self._run_job(
            lambda: dashboard(self.repository), self._show_report, self._report_failed
        )

    @Slot()
    def toggle_training(self):
        if self._training_job is not None or self.learning.work_state in {
            "running",
            "paused",
            "pausing",
            "stopping",
            "saving",
            "limiting",
        }:
            self._send_training_control("stop")
        else:
            self.start_training(manual=True)

    @Slot()
    def toggle_pause_training(self):
        if self.learning.work_state == "paused" and self._training_job is None:
            self.start_training(manual=True, resume=True)
        else:
            self._send_training_control("pause")

    def _send_training_control(self, action: str):
        if self._training_job is not None:
            self._training_action = action
            self._training_stop.set()
            self.learning.set_control_pending(action)
            return
        from ..training_controller import TrainingController

        key = self.learning.last_job["id"] if self.learning.last_job else None
        self._run_job(
            lambda: TrainingController(self.repository).control(action, key), self.learning.show_job
        )

    @Slot()
    def rollback_training(self):
        from ..learning_report import dashboard
        from ..training_controller import TrainingController

        champion = (self.learning.report or {}).get("champion")
        if not champion or self._training_job is not None:
            return

        def execute():
            TrainingController(self.repository).rollback(champion["model_id"])
            return dashboard(self.repository)

        self._run_job(execute, self._show_report)

    @Slot()
    def _monitor_training(self):
        if self._training_job is not None or self._monitor_job is not None:
            return
        if not self.learning.isVisible() or self._busy:
            return
        from ..training_jobs import TrainingFile

        job = _Job(TrainingFile(self.repository.path).latest)
        self._monitor_job = job
        job.signals.succeeded.connect(self._show_monitored_training)
        job.signals.finished.connect(self._training_monitor_finished)
        self.thread_pool.start(job)

    @Slot(object)
    def _show_monitored_training(self, job):
        if self._training_job is not None:
            return
        previous = self.learning.work_state
        automatic = (self.learning.report or {}).get("training", {}).get("automatic")
        self._recovery_job = job if automatic or (job and job["manual"]) else None
        self.learning.show_job(job)
        if previous in {"running", "pausing", "stopping", "saving", "limiting"} and (
            self.learning.work_state not in {"running", "pausing", "stopping", "saving", "limiting"}
        ):
            self.load_learning()

    @Slot()
    def _training_monitor_finished(self):
        self._monitor_job = None

    def start_training(self, *, manual: bool, resume: bool = False):
        """Run or follow the background worker through its persisted controls."""
        if self._training_job is not None or self._closing:
            return
        from ..training_controller import TrainingController

        self._training_stop.clear()
        self._completed_training = False
        self._training_action = None
        signals = self._training_signals
        job = _Job(
            lambda: TrainingController(self.repository).run(
                manual=manual,
                resume=resume,
                control=lambda: (
                    (self._training_action or "shutdown") if self._training_stop.is_set() else None
                ),
                progress=signals.progress.emit,
                stage=signals.stage.emit,
                status=signals.job.emit,
            )
        )
        self._training_job = job
        job.signals.succeeded.connect(self._training_succeeded)
        job.signals.failed.connect(self._training_failed)
        job.signals.finished.connect(self._training_finished)
        self.learning.set_training(True)
        self._show_training("Training in progress")
        self._update_controls()
        self.training_pool.start(job)

    def _show_training(self, status: str, detail: str = ""):
        self.dashboard.retraining.setText(f"Automatic retraining  {status}")
        self.session_panel.training.setText(" · ".join(filter(None, (status, detail))))

    @Slot(object)
    def _training_succeeded(self, update):
        self.session_panel.set_error("training", "")
        self.learning.outcome.setText(update.message)
        if update.status in ("promoted", "retained"):
            self._completed_training = True
            self.notice.setText(f"Training finished. {update.message}")

    @Slot(str)
    def _training_failed(self, message):
        self._checked_records = None
        self.learning.outcome.setText(f"Training failed: {message}")
        self.notice.setText(self.learning.outcome.text())
        self._show_training("Training failed", "saved checkpoints and evaluations are kept")
        self.session_panel.set_error("training", self.learning.outcome.text())

    @Slot()
    def _training_finished(self):
        self._training_job = None
        self.learning.set_training(False)
        self._refresh_floating_dashboard()
        if self._closing:
            self.close()
            return
        if self._training_held:
            self._show_training("Held", "starts again with the next research session")
            self._maintain_backup()
        if self._completed_training:
            self._pending_refresh = self._busy
            self.refresh()
        elif self.learning.isVisible():
            self.load_learning()

    @Slot(object)
    def _show_retraining_job(self, job):
        from ..training_jobs import job_state

        state = job_state(job)
        if state == "finished":
            status = "On · last cycle complete" if self._collection_automatic else "Off"
        elif state in {"running", "pausing", "stopping", "saving", "limited", "paused", "stopped"}:
            status = state.capitalize()
        else:
            return
        detail = ""
        if state == "running":
            detail = job["stage"]
            if job["total"]:
                detail += f" · {job['done']:,}/{job['total']:,}"
        self._show_training(status, detail)

    @Slot(bool)
    def set_automatic_training(self, enabled: bool):
        from ..learning_report import dashboard
        from ..learning_store import LearningStore

        def execute():
            LearningStore(self.repository).set_automatic(enabled)
            return dashboard(self.repository)

        if self._busy:
            self.session_panel.set_automatic(not enabled)
            return
        if enabled:
            self._training_held = False
        # The refresh shows the saved choice in both windows and starts due training.
        self._pending_refresh = True
        self._run_job(execute, self._show_report)

    @Slot(int)
    def set_retraining_interval(self, rounds: int):
        from ..learning_report import dashboard
        from ..learning_store import LearningStore

        def execute():
            LearningStore(self.repository).set_retrain_every(rounds)
            return dashboard(self.repository)

        self._pending_refresh = True
        self._run_job(execute, self._show_report)

    @Slot(object)
    def set_training_resources(self, values: dict):
        from dataclasses import asdict

        from ..learning_report import dashboard
        from ..learning_store import LearningStore
        from ..training_jobs import Resources

        def execute():
            LearningStore(self.repository).set_resources(asdict(Resources(**values)))
            return dashboard(self.repository)

        self._run_job(execute, self._show_report)

    @Slot()
    def choose_learning_export(self):
        path = QFileDialog.getExistingDirectory(
            self.learning, "Choose a folder for the error analysis export"
        )
        if path:
            self.export_learning(Path(path))

    def export_learning(self, directory: Path):
        from ..learning_report import export_learning

        self._run_job(
            lambda: export_learning(self.repository, directory),
            lambda saved: self.learning.outcome.setText(
                f"Error analysis exported to {saved['artifacts']['directory']}"
            ),
        )

    @Slot()
    def show_extension(self):
        from ..paths import install_chrome_extension

        try:
            folder = install_chrome_extension(self.repository.path.parent)
        except OSError as exc:
            self.extension_folder.setText(f"The extension could not be copied: {exc}")
            return
        self.extension_folder.setText(
            f"{folder} · In Chrome open chrome://extensions, turn on Developer mode, choose "
            "Load unpacked and select this folder. After an app update, click its reload icon."
        )
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    @Slot()
    def choose_diagnostics_export(self):
        path = QFileDialog.getExistingDirectory(
            self.learning, "Choose a folder for the diagnostic report"
        )
        if path:
            self.export_diagnostics(Path(path))

    def export_diagnostics(self, directory: Path):
        from ..diagnostics import export_diagnostics

        self._run_job(
            lambda: export_diagnostics(self.repository, directory),
            lambda saved: self.learning.outcome.setText(
                f"Diagnostic report exported to {saved['artifacts']['directory']} · "
                f"health: {saved['health']['status']}"
            ),
        )

    @Slot()
    def _open_collection(self):
        self.tabs.setCurrentWidget(self.collection_panel)
        self.collection_panel.verticalScrollBar().setValue(0)
        if self.authorized_url.isEnabled() and not self.simulation:
            self.authorized_url.setFocus()
        elif self.copy_token_button.isEnabled():
            self.copy_token_button.setFocus()

    def _open_import(self):
        self.tabs.setCurrentWidget(self.issues if self._report else self.history)
        if self._report is None:
            self.preview_summary.setText("Choose a CSV, JSON, HTML table or screenshot to review.")
        self.import_panel.show()
        self._workspace_changed()
        self.choose_button.setFocus()

    def _cancel_import(self):
        self._report = None
        self.partial.setChecked(False)
        self.issues.setRowCount(0)
        self.import_panel.hide()
        self.commit_controls.hide()
        self.tabs.setCurrentWidget(self.history)
        self.tabs.setTabVisible(self.tabs.indexOf(self.issues), self._advanced_view)
        self._workspace_changed()
        self._update_controls()

    def _workspace_changed(self):
        current = self.tabs.currentWidget()
        self.workspace.setVisible(current is not self.patterns)
        importing = not self.import_panel.isHidden()
        predictions_open = current is self.preview_details
        # Keep the same live cards on simple History and on the scrollable Predictions page.
        container = (
            self.preview_details.page_layout if predictions_open else self.workspace.layout()
        )
        if container.indexOf(self.summary) < 0:
            container.insertWidget(0, self.summary)
        self.summary.setVisible(
            predictions_open
            or (current is self.history and not self._advanced_view and not importing)
        )
        self.metrics.setVisible(
            self._advanced_view
            and current not in (self.collection_panel, self.preview_details)
            and not importing
        )
        self.gap_help.setVisible(current is self.gaps)
        self.history_count.setVisible(current is self.history and not self._advanced_view)
        self._update_controls()
        # Force the workspace to settle on this frame instead of a later, visibly delayed
        # layout pass, since its visibility just changed with the summary card it hosts.
        self.workspace.layout().activate()
        self.workspace.updateGeometry()

    @Slot(bool)
    def _set_advanced_view(self, advanced: bool):
        self._advanced_view = bool(advanced)
        self.advanced_view_button.setText("Simple view" if advanced else "Advanced view")
        self.features_button.setVisible(advanced)
        self.learning_button.setVisible(advanced)
        self.session_panel.details.setVisible(advanced)
        self.collection_source.setVisible(advanced or bool(self.collection_source.text()))
        self.source_caption.setVisible(advanced or bool(self.collection_source.text()))
        self.backup_status.setVisible(advanced)
        self.collection_summary.setVisible(advanced)
        self.stop_button.setVisible(advanced)
        for index in range(self.tabs.count()):
            page = self.tabs.widget(index)
            visible = (
                advanced
                or page in (self.history, self.collection_panel, self.preview_details)
            )
            if page is self.issues and self._report is not None:
                visible = True
            if not visible and page is self.tabs.currentWidget():
                self.tabs.setCurrentWidget(self.history)
            self.tabs.setTabVisible(index, visible)
        header = self.history.horizontalHeader()
        for index in (4, 5, 7):
            self.history.setColumnHidden(index, not advanced)
        header.setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents if advanced else QHeaderView.ResizeMode.Stretch
        )
        header.setStretchLastSection(advanced)
        if not advanced:
            header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
            header.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        self._workspace_changed()

    @Slot()
    def show_dashboard(self):
        self.dashboard.setWindowState(
            self.dashboard.windowState() & ~Qt.WindowState.WindowMinimized
        )
        self.dashboard.show()
        self.dashboard.raise_()
        self.dashboard.activateWindow()
        self._refresh_floating_dashboard()

    @Slot()
    def _refresh_floating_dashboard(self):
        if self._closing or self._floating_job is not None:
            return
        monitor = self.dashboard.isVisible() and not self.dashboard.isMinimized()
        if not monitor and (not self.summary.isVisible() or self.isMinimized()):
            return
        job = _Job(self._floating_reader.read)
        self._floating_job = job
        job.signals.succeeded.connect(self._display_rounds)
        job.signals.failed.connect(self._rounds_failed)
        job.signals.finished.connect(self._floating_read_finished)
        self._floating_pool.start(job)

    @Slot(object)
    def _display_rounds(self, snapshot):
        if self._preview_mode_job is not None:
            return
        if snapshot.preview_mode:
            self.preview_details.render(snapshot.preview)
        self.preview_details.details.setVisible(snapshot.preview_mode)
        self.preview_details.second.setVisible(
            snapshot.preview_mode and bool(snapshot.preview.get("panes"))
        )
        if (
            snapshot.preview_mode
            and not self._displayed_preview_mode
            and self.tabs.currentWidget() is self.history
        ):
            self.tabs.setCurrentWidget(self.preview_details)
        self._displayed_preview_mode = snapshot.preview_mode
        if self.dashboard.isVisible():
            self.dashboard.display(snapshot)
        if (
            not snapshot.preview_mode
            and snapshot.latest_result
            and snapshot.latest_result.period_id != self.latest_period.text()
        ):
            self.summary.clear_estimate()
        else:
            self.summary.show_estimate(snapshot)

    @Slot(str)
    def _choose_preview_mode(self, view):
        if self._preview_mode_job is not None:
            return
        self.summary.mode_control.setEnabled(False)
        self.dashboard.mode_control.setEnabled(False)

        def configure():
            from ..research_preview import initialize, seed_current

            store = self._floating_reader.learning.store
            store.set_preview_view(view)
            if view != "champion":
                initialize(store)
                seed_current(store)
            return view

        job = _Job(configure)
        self._preview_mode_job = job
        job.signals.failed.connect(self._preview_mode_failed)
        job.signals.finished.connect(self._preview_mode_finished)
        self._floating_pool.start(job)

    @Slot(str)
    def _preview_mode_failed(self, message):
        self.notice.setText(f"Research Preview: {message}")

    @Slot()
    def _preview_mode_finished(self):
        self._preview_mode_job = None
        self.summary.mode_control.setEnabled(True)
        self.dashboard.mode_control.setEnabled(True)
        self._refresh_floating_dashboard()

    @Slot(str)
    def _rounds_failed(self, message):
        self.summary.clear_estimate()
        self.dashboard.set_refresh_error(message)

    @Slot()
    def _floating_read_finished(self):
        self._floating_job = None

    def _update_controls(self, *_):
        for widget in (
            self.import_button,
            self.close_import,
            self.choose_button,
            self.refresh_button,
            self.timezone,
            self.partial,
            self.export_button,
            self.analysis_button,
            self.analysis_order,
        ):
            widget.setEnabled(not self._busy)
        self.patterns.set_busy(self._busy)
        self.features.set_busy(self._busy)
        self.learning.set_busy(self._busy)
        running = self._bridge is not None and self._bridge.status["running"]
        ready = (
            not self._busy
            and not running
            and not self._collection_inflight.is_set()
            and not self._closing
        )
        self.start_button.setEnabled(ready and self.permission.isChecked())
        self._show_session(running, ready)
        self.stop_button.setEnabled(running)
        self.authorized_url.setEnabled(not running)
        self.collection_port.setEnabled(not running)
        self.collection_game.setEnabled(not running)
        self.collection_source.setEnabled(not running)
        self.permission.setEnabled(not running)
        self.copy_token_button.setEnabled(running)
        can_commit = (
            self._report is not None
            and self._report.valid_rows > 0
            and (self._report.is_valid or self.partial.isChecked())
        )
        self.commit_button.setEnabled(not self._busy and can_commit)
        self.timezone.setEnabled(not self._busy and self._report is None)

    def _show_session(self, running: bool, ready: bool):
        panel = self.session_panel
        if running:
            status = "Interrupted" if self._interrupted else "Active"
        else:
            status = "Stopped · training held" if self._training_held else "Stopped"
        training = self._training_job is not None and not self._training_held
        panel.set_session(status, can_start=ready, can_stop=running or training)
        panel.automatic.setEnabled(not self._busy)
        panel.history_button.setEnabled(not self._closing)
        in_setup = self.tabs.currentWidget() is self.collection_panel
        panel.setup_button.setVisible(not self.simulation and not in_setup and not running)
        if in_setup and not self.simulation:
            panel.start_button.hide()
        self.start_button.setVisible(not running and not self.simulation)
        panel.start_button.setText(
            "Start Chrome collection"
            if self.permission.isChecked() and not self.simulation
            else "Start simulator"
        )
        primary = self.simulation or self.permission.isChecked()
        name = "primary" if primary else "simulate"
        if panel.start_button.objectName() != name:
            panel.start_button.setObjectName(name)
            panel.start_button.style().unpolish(panel.start_button)
            panel.start_button.style().polish(panel.start_button)
        if self.simulation:
            source = "Local simulator  ·  Saved separately from recorded history"
            self.open_page_button.setEnabled(running)
        elif self.permission.isChecked():
            source = "Chrome  ·  " + (self.collection_game.text().strip() or "Authorized page")
        else:
            source = (
                "Permission not confirmed. Check the box below to enable collection."
                if in_setup
                else "Chrome permission not confirmed. The simulator uses sample data."
            )
        panel.source.setText(source)

    def _set_connection(self, status: str, detail: str = ""):
        self.dashboard.collection.setText(f"Data connection  {status}")
        self.session_panel.connection.setText(" · ".join(filter(None, (status, detail))))
        self.session_panel.session.setToolTip(self.session_panel.connection.text())
        if self._bridge is not None and self._bridge.status["running"]:
            source = "Simulator" if self.simulation else self.collection_game.text() or "Chrome"
            self.session_panel.source.setText(f"{source}  ·  {status}")

    def _run_job(self, function: Callable, callback: Callable, failed: Callable | None = None):
        """Run off the UI thread. ``failed`` handles errors of automatic work without a dialog."""
        if self._busy or self._closing:
            return
        self._busy = True
        self.progress.show()
        self._update_controls()
        self._job_callback = callback
        self._job_failure = failed
        job = _Job(function)
        self._active_job = job
        job.signals.succeeded.connect(self._job_succeeded)
        job.signals.failed.connect(self._job_failed)
        job.signals.finished.connect(self._job_finished)
        self.thread_pool.start(job)

    @Slot(object)
    def _job_succeeded(self, result):
        try:
            if self._job_callback is not None:
                self._job_callback(result)
        except Exception as exc:
            self._job_failed(str(exc))

    @Slot(str)
    def _job_failed(self, message):
        if self._job_failure is not None:
            self._job_failure(message)
            return
        self.notice.setText(message)
        self.features.status.setText(message)
        self.learning.outcome.setText(message)
        if self._report is None:
            self.preview_summary.setText("Operation failed. Review the error details below.")
        self.dashboard.state.setText("Last operation failed · refresh to check database")
        QMessageBox.warning(self, "Operation failed", message)

    @Slot()
    def _job_finished(self):
        self._busy = False
        self._active_job = None
        self._job_callback = None
        self._job_failure = None
        self.progress.hide()
        self._update_controls()
        if self._closing:
            QTimer.singleShot(0, self.close)
        elif self._start_pending:
            self._start_pending = False
            self.start_session()
        elif self._backup_pending:
            self._maintain_backup()
        elif self._pending_refresh:
            self._pending_refresh = False
            QTimer.singleShot(0, self.refresh)
        elif self._pending_features:
            self.load_features()
        elif self._pending_learning:
            self.load_learning()

    @Slot()
    def choose_csv(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Import historical results",
            "",
            "History data (*.csv *.tsv *.json *.html *.htm *.png *.jpg *.jpeg *.bmp);;"
            "CSV/TSV (*.csv *.tsv);;JSON (*.json);;Saved history tables (*.html *.htm);;"
            "Screenshots (*.png *.jpg *.jpeg *.bmp)",
        )
        if path:
            self.validate_path(Path(path))

    def validate_path(self, path: Path):
        if self._busy:
            return
        self.import_panel.show()
        self.commit_controls.hide()
        self._workspace_changed()
        self._report = None
        self._source_name = path.name
        self.partial.setChecked(False)
        self.issues.setRowCount(0)
        zone = self.timezone.currentText().strip()
        if path.suffix.casefold() in {".png", ".jpg", ".jpeg", ".bmp"}:
            try:
                from .screenshot_review import ScreenshotReview

                review = ScreenshotReview(path, naive_timezone=zone, parent=self)
                if review.exec() == QDialog.DialogCode.Accepted and review.report is not None:
                    self._show_validation(review.report)
                else:
                    self.preview_summary.setText("Screenshot review cancelled; no records written.")
            except (OSError, ValueError) as exc:
                self._job_failed(str(exc))
            self._update_controls()
            return
        self.preview_summary.setText(f"Validating {path.name}…")
        self._run_job(
            lambda: self.service.preview_data(path, naive_timezone=zone), self._show_validation
        )

    def _show_validation(self, report: CSVValidationReport):
        self._report = report
        self.import_panel.show()
        self.commit_controls.show()
        self.partial.setVisible(bool(report.invalid_rows))
        self.tabs.setTabVisible(self.tabs.indexOf(self.issues), True)
        collection_only = sum(r.timestamp_kind == "collection" for r in report.records)
        self.preview_summary.setText(
            f"{self._source_name} · {report.total_rows:,} rows · "
            f"{report.valid_rows:,} valid · {report.invalid_rows:,} invalid · "
            f"{report.naive_timestamp_rows:,} naive timestamps assigned "
            f"{self.timezone.currentText().strip()} · "
            f"{collection_only:,} rows have collection time only. Validated snapshot ready."
        )
        _fill(self.issues, ((i.row_number or "—", i.field, i.message) for i in report.issues))
        self.tabs.setCurrentWidget(self.issues)
        self.notice.setText(
            "Only the retained validation issues are shown; more issues were found."
            if report.issues_truncated
            else (
                "Validation complete. Exact duplicates will be skipped; "
                "conflicts will keep existing data."
            )
        )

    @Slot()
    def _check_history(self):
        # Imports are append-only. Avoid rescanning an unchanged history each minute.
        if self._busy or self._training_job is not None or self._closing:
            return
        from ..training_jobs import job_recovery

        try:
            changed = self.repository.collection_revision() != (
                self._checked_records,
                self._checked_sync,
            )
        except (DatabaseError, OSError, SQLiteError):
            changed = True  # the refresh reports the problem and is tried again every minute
        if changed or (job_recovery(self._recovery_job) and not self._training_held):
            self.refresh()

    def _snapshot(self):
        created = not self.repository.path.is_file()
        if created and self._database_seen:
            raise DatabaseError(
                f"{self.repository.path} is missing and was not replaced by an empty database. "
                f"Newest backup: {self.service.backups.latest_backup() or 'none'}"
            )
        self.repository.initialize()
        if created and self.simulation:
            from ..learning_store import LearningStore

            # Synthetic results train models only if the user turns this on.
            LearningStore(self.repository).set_automatic(False)
        backup = None
        backup_warning = None
        try:
            backup = self.service.ensure_daily_backup()
        except (BackupError, OSError) as exc:
            backup_warning = str(exc)
        from ..training_controller import TrainingController

        state = TrainingController(self.repository).refresh(trigger="app refresh")
        database = self.repository.status()
        latest_period = database.latest_completed_period
        latest_result = self.repository.latest_record(latest_period) if latest_period else None
        synchronization = self.repository.integration_status(latest_period)
        from ..learning_store import LearningStore
        from ..monitoring import system_health

        try:
            settings = LearningStore(self.repository).resources()
        except DatabaseError:
            settings = None
        health = system_health(self.repository, backups=self.service.backups, settings=settings)
        return (
            database,
            self.repository.fetch_records(limit=500, newest_first=True),
            self.repository.detect_missing_periods(),
            self.repository.metrics(),
            backup,
            self.repository.fetch_conflicts(limit=100),
            backup_warning,
            state.features,
            (
                state.learning,
                state.scheduled,
                state.job if state.automatic or (state.job and state.job["manual"]) else None,
            ),
            latest_result,
            synchronization,
            state.automatic,
            health,
        )

    @Slot()
    def refresh(self):
        self._run_job(self._snapshot, self._show_snapshot, self._database_failed)

    def _database_failed(self, message: str):
        self._checked_records = None
        self.database_state.setText("Needs attention")
        self.session_panel.database.setText("Needs attention · trying again every minute")
        self.session_panel.set_error("database", f"Database: {message}")
        self.dashboard.state.setText("Database needs attention · see the main window")
        self.notice.setText(message)

    def _show_snapshot(self, snapshot):
        (
            status,
            records,
            gaps,
            metrics,
            backup,
            conflicts,
            backup_warning,
            features,
            (learning, scheduled, self._recovery_job),
            latest_result,
            synchronization,
            automatic,
            health,
        ) = snapshot
        self._database_seen = True
        panel = self.session_panel
        panel.set_error("database", "")
        panel.set_error("backup", f"Automatic backup: {backup_warning}" if backup_warning else "")
        self.health = health
        serious = [
            notice["message"]
            for notice in health["notifications"]
            if notice["level"] == "error" or (notice["level"] == "warning" and not backup_warning)
        ]
        panel.set_error("health", f"Health: {' '.join(serious)}" if serious else "")
        self.dashboard.show_health(health)
        panel.set_automatic(automatic)
        panel.database.setText(
            f"Ready · {status.records:,} records · latest {status.latest_completed_period or '—'}"
        )
        self.record_count.setText(f"{status.records:,}")
        self.history_count.setText(
            f"{status.records:,} rounds"
            if status.records <= 500
            else f"Latest 500 of {status.records:,}"
        )
        self.history_empty.setVisible(not records)
        self.summary.show_history(records, synchronization["last_sync"])
        if self.latest_period.text() != status.latest_completed_period:
            self.summary.clear_estimate()
        self.patterns.history_changed(status.records)
        self.gap_count.setText(f"{gaps.total_missing:,}")
        self.database_state.setText("Ready")
        self.latest_period.setText(status.latest_completed_period or "—")
        self.latest_period.setToolTip("Highest stored numeric period ID, not a live game status.")
        self.dashboard.latest.setText(
            f"Latest completed period  {status.latest_completed_period or '—'}"
        )
        self.dashboard.state.setText("SQLite ready · local")
        self.dashboard.count.setText(f"Stored records  {status.records:,}")
        self.collection_summary.setText(
            f"Database records {status.records:,} · "
            f"Latest completed period {status.latest_completed_period or '—'}"
        )
        self.dashboard.latest_result.setText(
            "Latest recorded result  "
            + (
                f"{latest_result.number} · {latest_result.colour} · {latest_result.size.title()}"
                if latest_result
                else "—"
            )
        )
        self.dashboard.conflicts.setText(f"Conflicts detected  {metrics.conflicting_records:,}")
        self.dashboard.duplicates.setText(
            f"Duplicates rejected  {metrics.duplicates_rejected:,} total · "
            f"{self._session_duplicates:,} this session"
        )
        self._display_sync(synchronization)
        self._checked_sync = synchronization["revision"]
        self._collection_automatic = automatic
        self.dashboard.eligibility.setText(f"Training eligibility  {learning.message}")
        from ..training_jobs import job_state

        work_state = job_state(self._recovery_job)
        if self._training_job is not None or work_state == "running":
            retraining = "Training in progress"
        elif work_state in {"paused", "stopped", "limited"}:
            retraining = f"Training {work_state}"
        elif not automatic:
            retraining = "Off"
        elif scheduled:
            retraining = "Due"
        else:
            retraining = "On · waiting for eligible history"
        if self._training_job is None:
            if self._training_held:
                self._show_training("Held", "starts again with the next research session")
            else:
                self._show_training(retraining, learning.message)
        self.dashboard.gaps.setText(f"Potential missing periods  {gaps.total_missing:,}")
        _fill(
            self.history,
            (
                (
                    r.period_id,
                    r.number,
                    r.colour,
                    r.size,
                    r.timestamp.strftime("%Y-%m-%d  %H:%M:%S"),
                    r.timestamp_kind,
                    r.collection_timestamp.strftime("%Y-%m-%d  %H:%M:%S"),
                    r.data_source,
                )
                for r in records
            ),
        )
        for index, row in enumerate(records):
            ink = QColor(result_colours(row.colour)[0])
            for column in (1, 2):
                item = self.history.item(index, column)
                item.setForeground(ink)
                if column == 1:
                    font = item.font()
                    font.setBold(True)
                    font.setPixelSize(16)
                    item.setFont(font)
            self.history.item(index, 4).setToolTip(row.timestamp.isoformat())
            self.history.item(index, 6).setToolTip(row.collection_timestamp.isoformat())
        if backup_warning:
            self.backup_status.setText(f"Automatic backup needs attention: {backup_warning}")
        elif backup:
            self.backup_status.setText(f"Automatic backup verified: {backup}")
        else:
            self.backup_status.setText(
                f"Automatic backups are current: {self.service.backups.directory}"
            )
        _fill(
            self.conflicts,
            (
                (c["period_id"], c["detected_at"], c["source_name"], c["incoming_json"])
                for c in conflicts
            ),
        )
        self.conflicts.setToolTip(
            f"Persisted totals: {metrics.new_records:,} inserted, "
            f"{metrics.duplicates_rejected:,} duplicates, "
            f"{metrics.conflicting_records:,} conflicts."
        )
        _fill(self.gaps, ((g.start, g.end, g.count) for g in gaps.ranges[:500]))
        self._checked_records = features.records if self._training_job is None else None
        failures = [update.message for update in (features, learning) if update.status == "failed"]
        panel.set_error("research", f"Research data: {' '.join(failures)}" if failures else "")
        from ..feedback_verification import describe

        problems = (learning.verification or {}).get("problems")
        panel.set_error(
            "feedback", f"Feedback verification: {describe(problems)}" if problems else ""
        )
        if features.status == "failed":
            self.notice.setText(f"Features need attention: {features.message}")
            self.features.status.setText(self.notice.text())
        elif self.features.isVisible():
            self._pending_features = True
        if learning.status == "failed":
            self.notice.setText(f"Self-learning needs attention: {learning.message}")
            self.learning.outcome.setText(self.notice.text())
        elif scheduled and not self._training_held:
            self.start_training(manual=False)
        self._pending_learning = self._pending_learning or self.learning.isVisible()
        if gaps.ambiguous_numeric_ids:
            self.notice.setText(
                f"{len(gaps.ambiguous_numeric_ids)} numeric period aliases have different leading "
                "zeros. They are stored separately; review before analysis."
            )
        self._refresh_floating_dashboard()

    @Slot()
    def commit(self):
        if self._report is None or self._busy:
            return
        report = self._report
        source_name = self._source_name
        allow_partial = self.partial.isChecked()

        def execute():
            outcome = self.service.commit(
                report, source_name=source_name, allow_partial=allow_partial
            )
            # A refresh failure must not hide an already committed transaction.
            try:
                return outcome, self._snapshot(), None
            except Exception as exc:
                return outcome, None, str(exc)

        self._run_job(execute, self._import_complete)

    def _import_complete(self, result):
        outcome: ImportOutcome
        outcome, snapshot, refresh_error = result
        counts = outcome.insertion
        self._session_inserted += counts.inserted
        self._session_duplicates += counts.duplicates
        self._show_session_counts()
        message = (
            f"Inserted {counts.inserted:,} · duplicates skipped {counts.duplicates:,} · "
            f"conflicts skipped {counts.conflicts:,} · invalid rows skipped "
            f"{outcome.validation.invalid_rows:,}"
        )
        if outcome.backup_warning:
            message += f". {outcome.backup_warning}"
        if outcome.feature_warning:
            message += f". {outcome.feature_warning}"
        elif outcome.feature_update:
            message += f". Features updated: {outcome.feature_update.message}"
        if outcome.learning_warning:
            message += f". {outcome.learning_warning}"
        self._report = None
        self.preview_summary.setText(message)
        if snapshot is not None:
            self._show_snapshot(snapshot)
        if refresh_error:
            self.database_state.setText("Refresh needed")
            self.dashboard.state.setText("Import saved · database refresh failed")
            self.notice.setText(f"Import saved. {message}. Refresh failed: {refresh_error}")
        else:
            self.notice.setText(message)
        self.dashboard.import_result.setText(message)
        self.tabs.setCurrentWidget(self.history)
        self.import_panel.hide()
        self.commit_controls.hide()
        self.tabs.setTabVisible(self.tabs.indexOf(self.issues), self._advanced_view)
        self._workspace_changed()

    def _show_session_counts(self):
        self.new_record_count.setText(f"{self._session_inserted:,}")
        self.duplicate_count.setText(f"{self._session_duplicates:,}")
        self.dashboard.new_records.setText(f"New records this session  {self._session_inserted:,}")

    @Slot()
    def choose_export(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "Export local history", "wingo_history.csv", "CSV (*.csv)"
        )
        if path:
            self.export_path(Path(path))

    def export_path(self, path: Path):
        from ..export import export_csv

        self._run_job(
            lambda: export_csv(self.repository, path),
            lambda result: self.notice.setText(
                f"Exported {result.records:,} records to {result.path}"
            ),
        )

    @Slot()
    def start_session(self):
        """Collect from the authorized page, or from the local simulator until one is confirmed."""
        if not self.permission.isChecked():
            self.workspace_requested.emit(True, True)
            return
        self._training_held = False
        self.tabs.setCurrentWidget(self.collection_panel)
        self.start_collection()

    def start_when_ready(self):
        if self._busy:
            self._start_pending = True
        else:
            self.start_session()

    @Slot()
    def stop_session(self):
        """Stop collecting and save training progress; nothing restarts until the next start."""
        self._training_held = True
        self.stop_collection()
        self._write_setting("active", False)
        if self._training_job is not None:
            self._send_training_control("shutdown")
        else:
            self._show_training("Held", "starts again with the next research session")
            self._maintain_backup()
        self._update_controls()

    @Slot()
    def return_to_history(self):
        self.stop_session()
        self.workspace_requested.emit(False, False)

    @Slot()
    def start_collection(self):
        if (
            self._busy
            or self._closing
            or self._collection_inflight.is_set()
            or not self.permission.isChecked()
        ):
            return
        from ..collection import CollectionBridge, normalized_page_url, sanitize_source_url
        from ..integration import (
            SYNC_ERRORS,
            HistoryBatch,
            HistoryReceiver,
            SourceAuthorization,
            source_identifier,
        )
        from ..validation import resolve_timezone

        if self._bridge is not None and self._bridge.status["running"]:
            return
        try:
            zone = self.timezone.currentText().strip()
            resolve_timezone(zone)
            page = script = feed = allowed = None
            if self.simulation:
                page, script = simulated_page(continuous=True), simulated_script()
                feed = SyntheticHistory(self.repository, self.simulation_pace.currentData())
                name, game_id, source_id = NAME, GAME, SOURCE
            else:
                allowed = normalized_page_url(self.authorized_url.text().strip())
                name = sanitize_source_url(allowed)
                game_id = self.collection_game.text().strip() or None
                source_id = self.collection_source.text().strip() or source_identifier(
                    "chrome", allowed
                )
            # A prior crash leaves an open session with no "closed" event; flush it
            # as an interruption before starting the new one, so it is never
            # mistaken for the session that is starting now.
            self._sessions.initialize()
            reconcile_interruptions(self._sessions, source_id, game_id)
            self._session_scope = (source_id, game_id)
            self._session_id = open_session(self._sessions, source_id, game_id)
            self._last_heartbeat_contact = None

            def session_gate():
                return session_is_active(self._sessions, source_id, game_id)

            receiver = HistoryReceiver(
                self.repository,
                SourceAuthorization(source_id, name, True, game_id),
                session_gate=session_gate,
            )
            checked = Event()
            imports = Lock()

            def demo_history():
                if not checked.wait(4):
                    raise DatabaseError("The simulator database check has not finished.")
                return feed.snapshot()

            def receive(source_url, rows, collected_at, envelope=None):
                with imports:
                    return save(source_url, rows, collected_at, envelope)

            def save(_source_url, rows, collected_at, envelope=None):
                # Until the database is checked, the browser keeps its batch and retries.
                if not checked.wait(4):
                    raise DatabaseError("The database check has not finished.")
                self._collection_inflight.set()
                try:
                    if not self.repository.path.is_file():
                        raise DatabaseError("The history database is missing.")
                    metadata = envelope or {}
                    outcome = receiver.receive(
                        HistoryBatch(
                            rows,
                            datetime.fromisoformat(collected_at),
                            game_id=metadata.get("game_id"),
                            source_id=metadata.get("source_id"),
                            batch_id=metadata.get("batch_id"),
                        ),
                        naive_timezone=zone,
                        desktop_schedules=True,
                    )
                    self._collection_signals.collected.emit(outcome)
                    return {
                        "inserted": outcome.insertion.inserted,
                        "duplicates": outcome.insertion.duplicates,
                        "conflicts": outcome.insertion.conflicts,
                        "invalid_rows": outcome.validation.invalid_rows,
                        "total_rows": outcome.validation.total_rows,
                        "replayed": outcome.replayed,
                    }
                except ValidationFailed as exc:
                    self._collection_signals.rejected.emit(exc.report)
                    self._collection_signals.failed.emit(SYNC_ERRORS["validation"])
                    raise
                except ValueError:
                    self._collection_signals.failed.emit(SYNC_ERRORS["validation"])
                    raise
                except Exception:
                    self._collection_signals.failed.emit(SYNC_ERRORS["storage"])
                    raise
                finally:
                    self._collection_inflight.clear()

            def transport_failed():
                if self.repository.path.is_file():
                    receiver.record_error("transport")
                self._collection_signals.failed.emit(SYNC_ERRORS["transport"])

            token = pairing_token(self.repository.path) if feed is not None else None

            def listen(port):
                return CollectionBridge(
                    receive,
                    allowed_url=allowed,
                    token=token,
                    port=port,
                    on_envelope=receive,
                    on_error=transport_failed,
                    game_id=game_id,
                    source_id=source_id,
                    demo_html=page,
                    demo_script=script,
                    demo_history=demo_history if feed is not None else None,
                    status_provider=receiver.sync_status,
                    prediction_provider=receiver.prediction_status,
                ).start()

            port = int(self.collection_port.text().strip())
            try:
                bridge = listen(port)
            except OSError as exc:
                if exc.errno != EADDRINUSE:
                    raise
                if not self.simulation:
                    # Chrome ties its unsent results to this address, so the user decides.
                    raise ValueError(
                        f"Port {port} is used by another program. Close it, or choose another "
                        "local bridge port in the Chrome collection tab."
                    ) from exc
                for alternate in (*DISCOVERY_PORTS, 0):
                    if alternate == port:
                        continue
                    try:
                        bridge = listen(alternate)
                    except OSError as conflict:
                        if conflict.errno != EADDRINUSE:
                            raise
                    else:
                        break
            self.collection_port.setText(bridge.address.rsplit(":", 1)[1])
        except (OSError, ValueError, RuntimeError) as exc:
            if self._session_id is not None and self._session_scope is not None:
                close_session(
                    self._sessions, self._session_id, *self._session_scope, reason="start_failed"
                )
                self._session_id = None
                self._session_scope = None
            self._start_failed(str(exc))
            return
        self._bridge = bridge
        self._simulation_feed = feed
        self._contact, self._interrupted = ContactMonitor(), False
        self.session_panel.set_error("connection", "")
        self.session_panel.set_error("session", "")
        if self.simulation:
            self.authorized_url.setText(bridge.allowed_url)
        self.collection_token.setText(bridge.token)
        self.collection_status.setText(f"Listening at {bridge.address}.")
        self._set_connection(
            "Starting local simulator" if self.simulation else "Listening for Chrome",
            bridge.address,
        )
        self.collection_contact.setText("Browser contact —")

        def synchronize():
            with imports:
                snapshot = feed.snapshot(limit=240)
                if snapshot["backlog"]:
                    rows = [
                        {
                            "period_id": period,
                            "number": number,
                            "colour": colour,
                            "size": size,
                            "game_id": game,
                        }
                        for period, number, colour, size, _, game in snapshot["rows"]
                    ]
                    save(bridge.allowed_url, rows, datetime.now(UTC).isoformat())

        def check():
            receiver.check_connection()
            automatic = None
            if self.simulation:
                from ..learning_store import LearningStore

                store = LearningStore(self.repository)
                if not self._setting("configured", False, bool):
                    store.set_automatic(True)
                automatic = store.automatic()
            checked.set()
            return automatic

        def started(automatic):
            if self.simulation:
                if not bridge.status["running"] or self._closing:
                    return
                self._write_setting("configured", True)
                self.session_panel.set_automatic(automatic)
                self._sync_simulator = synchronize
                self._next_simulator_sync = monotonic()
                self.show_dashboard()
                self._set_connection("Local simulator connected", bridge.address)
            self._set_receiver_active(True)
            self._save_settings(active=True)

        def failed(message):
            self.stop_collection()
            self._start_failed(message)

        self._pending_refresh = True
        self._run_job(check, started, failed)

    def _start_failed(self, message: str):
        self.collection_status.setText(f"Could not start collection: {message}")
        self._set_connection("Start failed")
        self.session_panel.set_error("connection", self.collection_status.text())
        self._set_receiver_active(False)
        self._update_controls()

    def _set_receiver_active(self, active: bool):
        self._write_setting("active", active)
        if self._receiver_marker is not None:
            if active:
                self._receiver_marker.touch(mode=0o600, exist_ok=True)
            else:
                self._receiver_marker.unlink(missing_ok=True)
        if self._settings is not None:
            self._settings.sync()

    @Slot()
    def stop_collection(self):
        self._stop_listener()
        self._set_receiver_active(False)

    def _stop_listener(self, reason: str = "stopped"):
        self._sync_simulator = None
        if self._bridge is not None:
            self._bridge.stop()
        if self._session_id is not None and self._session_scope is not None:
            close_session(self._sessions, self._session_id, *self._session_scope, reason=reason)
            self._session_id = None
            self._session_scope = None
        self.collection_token.clear()
        self._reset_copy_button()
        suffix = (
            " An already accepted batch may finish saving."
            if self._collection_inflight.is_set()
            else ""
        )
        self.collection_status.setText(f"Stopped. No new batches will be accepted.{suffix}")
        self._interrupted = False
        self.session_panel.set_error("connection", "")
        self._set_connection("Stopped")
        self.collection_contact.setText("Browser contact —")
        self._update_controls()

    def _display_sync(self, synchronization):
        last = synchronization["last_sync"]
        error = synchronization["last_error"]
        if synchronization["game_id"] and not self.collection_game.text().strip():
            self.collection_game.setText(synchronization["game_id"])
        if last:
            stamp = datetime.fromisoformat(last["synchronized_at"]).strftime(
                "%Y-%m-%d %H:%M:%S UTC"
            )
            self.dashboard.last_sync.setText(
                f"Last successful synchronization  {stamp} · {last['inserted']:,} new"
            )
            self.dashboard.last_sync.setToolTip(
                f"Source {last['source_id']} · {last['duplicates']:,} duplicates · "
                f"{last['conflicts']:,} conflicts · {last['invalid_rows']:,} invalid rows"
            )
        if error:
            self.dashboard.sync_error.setText(f"Last collection error  {error['message']}")
        self.sync_errors.setVisible(bool(synchronization["recent_errors"]))
        _fill(
            self.sync_errors,
            (
                (
                    datetime.fromisoformat(row["occurred_at"]).strftime("%Y-%m-%d %H:%M:%S"),
                    row["source_id"],
                    row["message"],
                )
                for row in synchronization["recent_errors"]
            ),
        )

    @Slot(object)
    def _show_collection_issues(self, report):
        _fill(
            self.issues,
            ((issue.row_number or "—", issue.field, issue.message) for issue in report.issues),
        )

    @Slot(object)
    def _collection_arrived(self, outcome):
        if outcome.validation.invalid_rows:
            self._show_collection_issues(outcome.validation)
        if not outcome.replayed:
            self._session_inserted += outcome.insertion.inserted
            self._session_duplicates += outcome.insertion.duplicates
        self._show_session_counts()
        running = self._bridge is not None and self._bridge.status["running"]
        message = (
            "Batch already synchronized."
            if outcome.replayed
            else (
                f"Saved batch: {outcome.insertion.inserted:,} new, "
                f"{outcome.insertion.duplicates:,} duplicates, "
                f"{outcome.insertion.conflicts:,} conflicts, "
                f"{outcome.validation.invalid_rows:,} invalid."
            )
        )
        self.collection_status.setText(("" if running else "Stopped. ") + message)
        self.session_panel.set_error("connection", "")
        if outcome.backup_warning:
            self.backup_status.setText(outcome.backup_warning)
            self.session_panel.set_error("backup", outcome.backup_warning)
        if outcome.feature_warning or outcome.learning_warning:
            self.notice.setText(outcome.feature_warning or outcome.learning_warning)
        self.dashboard.import_result.setText(message)
        label = "Local simulator connected" if self.simulation else "Paired"
        self._set_connection(label if running else "Stopped", message)
        self._refresh_floating_dashboard()
        if self._busy:
            self._pending_refresh = True
        else:
            self.refresh()

    @Slot(str)
    def _collection_failed(self, message):
        running = self._bridge is not None and self._bridge.status["running"]
        self.collection_status.setText(message)
        self.dashboard.sync_error.setText(f"Last collection error  {message}")
        self._set_connection("Needs attention" if running else "Stopped")
        self.session_panel.set_error("connection", f"Collection: {message}")
        if self._busy:
            self._pending_refresh = True
        else:
            self._run_job(
                self.repository.integration_status, self._display_sync, self._database_failed
            )

    def _record_session_activity(self, contact: str | None) -> None:
        """Save the session's heartbeat off the UI thread; the database can be busy for seconds."""
        if self._heartbeat_job is not None:
            return
        sessions, session_id, scope = self._sessions, self._session_id, self._session_scope
        fresh = contact is not None and contact != self._last_heartbeat_contact
        # Stamped now, so an event saved after Stop still sorts before the session's end.
        moment = datetime.now(UTC)

        def record():
            if fresh:
                record_heartbeat(
                    sessions,
                    session_id,
                    *scope,
                    idempotency_key=f"{session_id}:{contact}",
                    when=moment,
                )
            reconcile_interruptions(sessions, *scope, when=moment)

        def saved(_):
            if fresh and self._session_id == session_id:
                self._last_heartbeat_contact = contact

        job = _Job(record)
        self._heartbeat_job = job
        job.signals.succeeded.connect(saved)
        job.signals.finished.connect(self._heartbeat_finished)  # A failure retries next poll.
        self._floating_pool.start(job)

    @Slot()
    def _heartbeat_finished(self):
        self._heartbeat_job = None

    @Slot()
    def _poll_collection(self):
        self._update_controls()
        if self._closing and not self._busy and not self._collection_inflight.is_set():
            if self._training_job is None:
                self.close()
            return
        if self._bridge is None:
            return
        status = self._bridge.status
        if self._sync_simulator and not self._busy and monotonic() >= self._next_simulator_sync:
            self._next_simulator_sync = monotonic() + SYNC_SECONDS
            self._run_job(self._sync_simulator, lambda _: None, self._collection_failed)
        if not status["running"]:
            return
        if not status.get("listening", True):
            self._restore_listener()
            return
        contact = status["last_contact"]
        if self._session_id is not None and self._session_scope is not None:
            self._record_session_activity(contact)
        label = (
            ("Chrome paired" if contact else "Local simulator connected")
            if self.simulation
            else ("Paired" if contact else "Listening for Chrome")
        )
        if contact and not status["batches"]:
            label = "Receiver reachable · no collection yet"
        elif status.get("collection_state") == "stale":
            label = "Receiver reachable · collection stale"
        detail = ""
        if contact:
            stamp = datetime.fromisoformat(contact).astimezone(UTC).strftime("%H:%M:%S UTC")
            self.collection_contact.setText(f"Last authenticated browser contact {stamp}")
            detail = f"last contact {stamp}"
        silence = self._contact.silent_for(contact, monotonic()) if not self.simulation else None
        if silence is None and self._interrupted:
            self.session_panel.set_error("connection", "")
        self._interrupted = silence is not None
        if self._interrupted:
            label = "Interrupted"
            self.session_panel.set_error(
                "connection",
                f"No browser contact for {silence / 60:.0f} min. Chrome keeps unsent results and "
                "sends them when it reconnects. Reopen the authorized tab or pair it again.",
            )
        elif self._collection_inflight.is_set():
            label = "Synchronizing"
        elif status["last_error"]:
            self.collection_status.setText(status["last_error"])
            label = (
                "Waiting for browser retry" if status.get("retryable_error") else "Needs attention"
            )
        self._set_connection(label, detail)

    def _restore_listener(self):
        """Continue the same authorized pairing; Chrome's queue is sent to the same address."""
        try:
            self._bridge.restart()
        except OSError as exc:
            if self.simulation and exc.errno == EADDRINUSE:
                self._stop_listener()
                self.start_when_ready()
            else:
                self.stop_collection()
                self._start_failed(f"the local listener ended and could not restart: {exc}")
            return
        self.collection_status.setText(
            f"The local listener was interrupted and is listening again at {self._bridge.address}."
        )
        self._set_connection("Listening again", self._bridge.address)

    @Slot()
    def _maintain_backup(self):
        self._backup_pending = self._busy
        if self._busy or self._closing:
            return

        def failed(message):
            self.backup_status.setText(f"Automatic backup needs attention: {message}")
            self.session_panel.set_error("backup", self.backup_status.text())

        def saved(path):
            self.backup_status.setText(f"Automatic backups checked: {path or 'current'}")
            self.session_panel.set_error("backup", "")

        self._run_job(self.service.backup_changes, saved, failed)

    # --- settings ---------------------------------------------------------------------------

    def _setting_key(self, name: str, path: Path | None = None) -> str:
        workspace = sha256(str((path or self.repository.path).resolve()).encode()).hexdigest()
        return f"research-session/{workspace}/{name}"

    def _setting(self, name, default, value_type, path: Path | None = None):
        if self._settings is None:
            return default
        return self._settings.value(self._setting_key(name, path), default, type=value_type)

    def _write_setting(self, name: str, value) -> None:
        if self._settings is None:
            return
        key = self._setting_key(name)
        if value or self._settings.contains(key):
            self._settings.setValue(key, value)

    def _save_settings(self, *, active: bool) -> None:
        """Never stores the pairing token, the permission, or an address with credentials."""
        if self._settings is None:
            return
        from ..collection import storable_page_url

        self._write_setting("active", active)
        self._write_setting("port", self.collection_port.text().strip())
        self._write_setting("timezone", self.timezone.currentText().strip())
        if not self.simulation:
            self._write_setting("game", self.collection_game.text().strip())
            self._write_setting("source", self.collection_source.text().strip())
            try:
                stored, complete = storable_page_url(self.authorized_url.text().strip())
            except ValueError:
                stored = ""
            if stored:
                self._write_setting("page", stored)
                self._write_setting("page-complete", complete)
        self._write_setting("geometry", self.saveGeometry())
        self._write_setting("dashboard", self.dashboard.isVisible())
        self._settings.sync()

    def _restore_settings(self) -> None:
        self.collection_port.setText(self._setting("port", "8765", str))
        self.timezone.setCurrentText(self._setting("timezone", "UTC", str))
        geometry = self._setting("geometry", QByteArray(), QByteArray)
        if geometry:
            self.restoreGeometry(geometry)
        if self._settings is not None:
            self.set_app_theme(self._settings.value("app/theme", "dark"))
        if self.simulation:
            return
        self.collection_game.setText(self._setting("game", "", str))
        self.collection_source.setText(self._setting("source", "", str))
        page = self._setting("page", "", str)
        if self._setting("page-complete", False, bool):
            self.authorized_url.setText(page)
        elif page:
            self.authorized_url.setPlaceholderText(f"Enter the full address again: {page}…")
        if self._setting("active", False, bool):
            self.session_panel.set_error(
                "session",
                "The last session was still collecting when the app closed. Confirm permission and "
                "start the session to reconnect. Chrome keeps its unsent results.",
            )
        elif self._setting("active", False, bool, simulation_database(self.repository.path)):
            self.session_panel.set_error(
                "session",
                "The local simulation was still running when the app closed. "
                "Start research session continues it.",
            )

    def restore_dashboard(self) -> None:
        if self._setting("dashboard", False, bool):
            self.show_dashboard()

    def closeEvent(self, event):
        running = self._bridge is not None and self._bridge.status["running"]
        if self.isVisible() and not self._closing:
            managed_active = self._receiver_marker is not None and self._receiver_marker.is_file()
            self._save_settings(active=running or managed_active)
        if self._collection_inflight.is_set() or self._busy or self._training_job is not None:
            self._closing = True
        if self._bridge is not None:
            self._stop_listener(reason="window_closed")
        if self._collection_inflight.is_set():
            self.notice.setText("Saving an accepted batch. The window closes by itself.")
            event.ignore()
            return
        if self._busy:
            self.notice.setText("Finishing the current operation. The window closes by itself.")
            event.ignore()
            return
        if self._training_job is not None:
            self._training_stop.set()
            self.notice.setText("Saving training progress. The window closes by itself.")
            event.ignore()
            return
        for timer in self._timers:
            timer.stop()
        self.dashboard.close()
        self.features.close()
        self.learning.close()
        event.accept()

    @Slot()
    def shut_down(self):
        """Last step before the process ends, also when the system closes the app."""
        self._training_stop.set()
        for pool in (self.training_pool, self.thread_pool, self._floating_pool):
            pool.waitForDone()
        if self._bridge is not None:
            self._bridge.stop()


class Workspaces(QObject):
    """Show one database at a time: the recorded history or the separate local simulation."""

    failed = Signal(str)

    def __init__(self, database_path: Path, settings: QSettings | None = None):
        super().__init__()
        self.history = Path(database_path)
        self.settings = settings or QSettings("WinGo AI Research", "WinGo AI Research")
        self.window: MainWindow | None = None
        self._windows: list[MainWindow] = []  # a replaced window may still be saving its work
        self.failed.connect(self._show_error)

    @Slot(bool, bool)
    def open(self, simulation: bool = False, start: bool = False) -> MainWindow:
        previous = self.window
        window = self.window = MainWindow(
            simulation_database(self.history) if simulation else self.history,
            simulation=simulation,
            settings=self.settings,
        )
        self._windows.append(window)
        window.workspace_requested.connect(self.open)
        window.show()
        window.restore_dashboard()
        if start:
            window.start_when_ready()
        if previous is not None:
            previous.close()  # saves training progress first if a job is running
        QApplication.instance().aboutToQuit.connect(window.shut_down)
        return window

    @Slot(str)
    def _show_error(self, message: str):
        if self.window is not None:
            self.window.session_panel.set_error("application", f"Unexpected error: {message}")


def _report_errors(workspaces: Workspaces) -> None:
    """Log unexpected errors beside the database and show them instead of failing silently."""
    import logging
    import sys
    from logging.handlers import RotatingFileHandler

    log = logging.getLogger("wingo_ai_research")
    log.setLevel(logging.INFO)
    handler = RotatingFileHandler(
        workspaces.history.with_suffix(".log"),
        maxBytes=512 * 1024,
        backupCount=1,
        encoding="utf-8",
        delay=True,
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)

    def report(kind, error, trace):
        if issubclass(kind, KeyboardInterrupt):
            sys.__excepthook__(kind, error, trace)
            return
        log.error("Unexpected error", exc_info=(kind, error, trace))
        workspaces.failed.emit(f"{kind.__name__}: {error}")

    sys.excepthook = report


def launch(database_path: Path, *, start_simulator: bool = False) -> int:
    app = QApplication.instance() or QApplication([])
    app.setApplicationName("WinGo AI Research")
    app.setOrganizationName("WinGo AI Research")
    app.setStyle("Fusion")
    from . import theme as _theme

    saved_theme = QSettings("WinGo AI Research", "WinGo AI Research").value("app/theme", "dark")
    app.setStyleSheet(_theme.stylesheet(saved_theme != "light"))
    database_path = database_path.expanduser().resolve()
    database_path.parent.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(database_path) + ".lock")
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        if lock.error() == QLockFile.LockError.LockFailedError:
            return 0
        raise OSError("Could not lock the research workspace.")
    workspaces = Workspaces(database_path)
    _report_errors(workspaces)
    simulation_path = simulation_database(database_path)
    key = f"research-session/{sha256(str(simulation_path).encode()).hexdigest()}/active"
    resume = start_simulator or workspaces.settings.value(key, False, type=bool)
    marker = _receiver_marker(simulation_path)
    previous_term_handler = None
    try:
        if marker is not None:
            if resume:
                marker.touch(mode=0o600, exist_ok=True)
            else:
                marker.unlink(missing_ok=True)

            def request_shutdown(_signal, _frame):
                QTimer.singleShot(0, app.closeAllWindows)

            previous_term_handler = signal.signal(signal.SIGTERM, request_shutdown)
        workspaces.open(simulation=resume, start=resume)
        return app.exec()
    finally:
        if previous_term_handler is not None:
            signal.signal(signal.SIGTERM, previous_term_handler)
        lock.unlock()

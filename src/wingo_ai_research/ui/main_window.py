"""Historical imports, local collection controls, and floating dashboard."""

import os
import signal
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
from PySide6.QtGui import QDesktopServices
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
from ..service import ImportOutcome, ImportService, ValidationFailed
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
from .research_session import ResearchSessionPanel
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
    table.setRowCount(len(rows))
    for row_index, values in enumerate(rows):
        for column, value in enumerate(values):
            table.setItem(row_index, column, QTableWidgetItem(str(value)))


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
        self.resize(1120, 860)
        self._settings = settings  # the launcher passes one; without it nothing is remembered
        self._database_seen = False
        self._start_pending = False
        self._backup_pending = False
        # Stop research session holds background training until the next start.
        self._training_held = False
        self._contact = ContactMonitor()
        self._interrupted = False
        self.repository = HistoryRepository(database_path)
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
        self._floating_timer = QTimer(self)
        self._floating_timer.setInterval(2000)
        self._floating_timer.timeout.connect(self._refresh_floating_dashboard)
        self._floating_timer.start()
        self._build_ui(database_path)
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
        layout.setContentsMargins(28, 22, 28, 22)
        layout.setSpacing(14)
        heading = QHBoxLayout()
        titles = QVBoxLayout()
        titles.addWidget(_label("WinGo AI Research", "title"))
        titles.addWidget(_label("Historical collection and offline research", "muted"))
        heading.addLayout(titles, 1)
        self.features_button = QPushButton("Feature research")
        self.features_button.clicked.connect(self.show_features)
        self.learning_button = QPushButton("AI dashboard")
        self.learning_button.clicked.connect(self.show_learning)
        heading.addWidget(self.learning_button)
        heading.addWidget(self.features_button)
        layout.addLayout(heading)
        self._build_session_panel()
        layout.addWidget(self.session_panel)

        self.workspace = QWidget()
        workspace = QVBoxLayout(self.workspace)
        workspace.setContentsMargins(0, 0, 0, 0)
        workspace.setSpacing(layout.spacing())
        layout.addWidget(self.workspace)
        cards = QHBoxLayout()
        self.record_count = _label("—", "metric")
        self.gap_count = _label("—", "metric")
        self.database_state = _label("Connecting", "metric")
        for title, metric in (
            ("STORED RECORDS", self.record_count),
            ("POTENTIAL MISSING PERIODS", self.gap_count),
            ("SQLITE STATUS", self.database_state),
        ):
            card = QFrame()
            card.setObjectName("card")
            card_layout = QVBoxLayout(card)
            card_layout.addWidget(_label(title, "eyebrow"))
            card_layout.addWidget(metric)
            cards.addWidget(card)
        workspace.addLayout(cards)
        collection_cards = QHBoxLayout()
        self.new_record_count = _label("0", "metric")
        self.duplicate_count = _label("0", "metric")
        self.latest_period = _label("—", "metric")
        self.latest_period.setStyleSheet("font-size: 19px;")
        for title, metric in (
            ("NEW RECORDS · THIS SESSION", self.new_record_count),
            ("DUPLICATES REJECTED · THIS SESSION", self.duplicate_count),
            ("LATEST COMPLETED PERIOD", self.latest_period),
        ):
            card = QFrame()
            card.setObjectName("card")
            card_layout = QVBoxLayout(card)
            card_layout.addWidget(_label(title, "eyebrow"))
            card_layout.addWidget(metric)
            collection_cards.addWidget(card)
        workspace.addLayout(collection_cards)
        workspace.addWidget(_label(f"Database: {database_path.resolve()}", "muted"))

        controls = QHBoxLayout()
        self.choose_button = QPushButton("Import Data")
        self.choose_button.setObjectName("primary")
        self.choose_button.clicked.connect(self.choose_csv)
        controls.addWidget(self.choose_button)
        controls.addWidget(_label("Naive timestamp zone:"))
        self.timezone = QComboBox()
        self.timezone.setEditable(True)
        self.timezone.addItems(["UTC", "Asia/Kolkata", "Europe/London", "America/New_York"])
        self.timezone.setToolTip("Only affects CSV timestamps without a UTC offset")
        controls.addWidget(self.timezone)
        self.refresh_button = QPushButton("Refresh database")
        self.refresh_button.clicked.connect(self.refresh)
        controls.addWidget(self.refresh_button)
        self.export_button = QPushButton("Export CSV")
        self.export_button.clicked.connect(self.choose_export)
        controls.addWidget(self.export_button)
        workspace.addLayout(controls)

        self.preview_summary = _label(
            "Import CSV, JSON, a saved HTML history table, or a screenshot for review."
        )
        workspace.addWidget(self.preview_summary)
        commit_controls = QHBoxLayout()
        self.partial = QCheckBox("Import valid rows even if other rows are invalid")
        self.partial.toggled.connect(self._update_controls)
        self.commit_button = QPushButton("Import validated records")
        self.commit_button.setEnabled(False)
        self.commit_button.clicked.connect(self.commit)
        commit_controls.addWidget(self.partial)
        commit_controls.addStretch()
        commit_controls.addWidget(self.commit_button)
        workspace.addLayout(commit_controls)

        self.tabs = QTabWidget()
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
        self.tabs.addTab(self.history, "Stored history · up to 500")
        self.tabs.addTab(self.issues, "Validation issues")
        self.tabs.addTab(self.gaps, "Potential missing periods · up to 500 ranges")
        self.conflicts = _table(
            ["Period ID", "Detected at (UTC)", "Data source", "Incoming result"]
        )
        self.tabs.addTab(self.conflicts, "Conflicts")
        self._build_collection_tab()
        self._build_analysis_tab()
        self._build_pattern_tab()
        self._build_feature_window()
        self._build_learning_window()
        layout.addWidget(self.tabs, 1)
        layout.addWidget(
            _label(
                "Gap checks assume one consecutive numeric period sequence with step 1. "
                "Date/session resets can create large apparent gaps; "
                "review them against your source.",
                "muted",
            )
        )
        self.notice = _label("Local files only. Import data you are authorized to use.")
        layout.addWidget(self.notice)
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
        panel.history_button.clicked.connect(self.return_to_history)
        panel.history_button.setVisible(self.simulation)

    def _build_collection_tab(self):
        panel = QWidget()
        form = QVBoxLayout(panel)
        form.addWidget(
            _label(
                "Chrome collection reads displayed, completed history rows only. "
                "Use it on pages where the website permits collection and you are authorized. "
                "It does not navigate, place bets, or read authentication data."
            )
        )
        fields = QGridLayout()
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
        fields.addWidget(_label("Authorized history URL"), 0, 0)
        fields.addWidget(self.authorized_url, 0, 1)
        fields.addWidget(_label("Local bridge port"), 1, 0)
        fields.addWidget(self.collection_port, 1, 1)
        fields.addWidget(_label("Session pairing token"), 2, 0)
        fields.addWidget(self.collection_token, 2, 1)
        self.copy_token_button = QPushButton("Copy pairing token")
        self.copy_token_button.clicked.connect(
            lambda: QApplication.clipboard().setText(self.collection_token.text())
        )
        fields.addWidget(self.copy_token_button, 2, 2)
        fields.addWidget(_label("Game ID"), 3, 0)
        fields.addWidget(self.collection_game, 3, 1)
        fields.addWidget(_label("Source ID"), 4, 0)
        fields.addWidget(self.collection_source, 4, 1)
        form.addLayout(fields)
        self.permission = QCheckBox(
            "I am authorized to collect displayed history from this page, "
            "and it belongs to the game stored in this database."
        )
        self.permission.toggled.connect(self._update_controls)
        form.addWidget(self.permission)
        buttons = QHBoxLayout()
        self.start_button = QPushButton("Start Collection")
        self.start_button.clicked.connect(self.start_session)
        self.stop_button = QPushButton("Stop Collection")
        self.stop_button.clicked.connect(self.stop_collection)
        buttons.addWidget(self.start_button)
        buttons.addWidget(self.stop_button)
        buttons.addStretch()
        form.addLayout(buttons)
        self.collection_status = _label("Stopped. No Chrome connection is active.")
        form.addWidget(self.collection_status)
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
        form.addWidget(
            _label(
                "Load the extension folder shown above in Chrome's extension developer mode. "
                "After starting here, pair the extension with the local bridge port and token, "
                "then authorize the current tab and choose a sync interval in the Chrome popup. "
                "Keep the history table visible. Temporary interruptions retry automatically. "
                "After a desktop restart, start the listener and pair again "
                "to resume queued batches.",
                "muted",
            )
        )
        self.backup_status = _label("Automatic backups: checking on startup…", "muted")
        form.addWidget(self.backup_status)
        form.addStretch()
        # Its natural height would otherwise become the minimum height of the window.
        self.collection_panel = QScrollArea()
        self.collection_panel.setFrameShape(QFrame.Shape.NoFrame)
        self.collection_panel.setWidgetResizable(True)
        self.collection_panel.setWidget(panel)
        self.tabs.addTab(self.collection_panel, "Chrome collection")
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
        # Its tables need the height; every other tab keeps the full import area.
        self.tabs.currentChanged.connect(
            lambda _: self.workspace.setVisible(self.tabs.currentWidget() is not self.patterns)
        )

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

    @Slot()
    def load_learning(self):
        self._pending_learning = self._busy
        if self._busy:
            return
        from ..learning_report import dashboard

        self._run_job(lambda: dashboard(self.repository), self.learning.show_report)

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

        self._run_job(execute, self.learning.show_report)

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
        self._run_job(execute, self.learning.show_report)

    @Slot(int)
    def set_retraining_interval(self, rounds: int):
        from ..learning_report import dashboard
        from ..learning_store import LearningStore

        def execute():
            LearningStore(self.repository).set_retrain_every(rounds)
            return dashboard(self.repository)

        self._pending_refresh = True
        self._run_job(execute, self.learning.show_report)

    @Slot(object)
    def set_training_resources(self, values: dict):
        from dataclasses import asdict

        from ..learning_report import dashboard
        from ..learning_store import LearningStore
        from ..training_jobs import Resources

        def execute():
            LearningStore(self.repository).set_resources(asdict(Resources(**values)))
            return dashboard(self.repository)

        self._run_job(execute, self.learning.show_report)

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
        if self._floating_job is not None or not self.dashboard.isVisible():
            return
        if self.dashboard.isMinimized():
            return
        job = _Job(self._floating_reader.read)
        self._floating_job = job
        job.signals.succeeded.connect(self.dashboard.display)
        job.signals.failed.connect(self.dashboard.set_refresh_error)
        job.signals.finished.connect(self._floating_read_finished)
        self._floating_pool.start(job)

    @Slot()
    def _floating_read_finished(self):
        self._floating_job = None

    def _update_controls(self, *_):
        for widget in (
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
        if self.simulation:
            source = "Local simulator · separate database, your recorded history is unchanged"
            self.open_page_button.setEnabled(running)
        elif self.permission.isChecked():
            source = "Authorized page in Chrome"
        else:
            source = "Website permission not confirmed · Start opens the local simulator"
        panel.source.setText(source)

    def _set_connection(self, status: str, detail: str = ""):
        self.dashboard.collection.setText(f"Data connection  {status}")
        self.session_panel.connection.setText(" · ".join(filter(None, (status, detail))))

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
            self.repository.fetch_records(limit=500),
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
                    r.timestamp.isoformat(),
                    r.timestamp_kind,
                    r.collection_timestamp.isoformat(),
                    r.data_source,
                )
                for r in records
            ),
        )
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
        self._pending_learning = self.learning.isVisible()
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
            receiver = HistoryReceiver(
                self.repository, SourceAuthorization(source_id, name, True, game_id)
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
                            "period_id": period, "number": number, "colour": colour,
                            "size": size, "game_id": game,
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

    def _stop_listener(self):
        self._sync_simulator = None
        if self._bridge is not None:
            self._bridge.stop()
        self.collection_token.clear()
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
        label = (
            "Chrome paired" if contact else "Local simulator connected"
        ) if self.simulation else ("Paired" if contact else "Listening for Chrome")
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
            self._stop_listener()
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


STYLE = """
QWidget { background: #101923; color: #e3edf4; font-family: 'Segoe UI'; font-size: 13px; }
QLabel#title { font-size: 26px; font-weight: 650; }
QLabel#metric { font-size: 25px; font-weight: 650; color: #63e2c6; }
QLabel#eyebrow { color: #9aafbf; font-size: 11px; font-weight: 600; }
QLabel#muted { color: #9aafbf; font-size: 12px; }
QLabel#windowStatus { color: #63e2c6; font-weight: 600; }
QLabel#windowStatus[warning="true"], QLabel#staleNotice { color: #f2c166; font-weight: 600; }
QFrame#card { background: #192633; border: 1px solid #2c4052; border-radius: 10px; }
QFrame#card QLabel { background: transparent; }
QPushButton { background: #23384a; border: 1px solid #38566b; padding: 9px 14px;
              border-radius: 6px; font-weight: 600; }
QPushButton:hover { background: #2b4a60; }
QPushButton#primary { background: #196e60; border-color: #36b99c; }
QPushButton:disabled { color: #6b8191; background: #1a2631; border-color: #253644; }
QComboBox { background: #192633; padding: 7px; border: 1px solid #38566b; border-radius: 4px; }
QTableWidget { background: #14202c; alternate-background-color: #192835; gridline-color: #293d4e;
               border: 1px solid #293d4e; selection-background-color: #235b64; }
QHeaderView::section { background: #223444; padding: 9px; border: 0; font-weight: 600; }
QTabWidget::pane { border: 0; }
QTabBar::tab { background: #172431; color: #9aafbf; padding: 10px 14px; }
QTabBar::tab:selected { background: #223747; color: #63e2c6; }
QCheckBox { spacing: 7px; }
QProgressBar { border: 0; background: #192633; }
QProgressBar::chunk { background: #36b99c; }
"""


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
    app.setStyleSheet(STYLE)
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

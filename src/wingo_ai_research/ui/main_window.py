"""Historical imports, local collection controls, and floating dashboard."""

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from threading import Event

from PySide6.QtCore import QObject, Qt, QThreadPool, QTimer, Signal, Slot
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
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..backup import BackupError
from ..csv_import import CSVValidationReport
from ..database import HistoryRepository
from ..service import ImportOutcome, ImportService
from .tasks import Job as _Job


class _CollectionSignals(QObject):
    collected = Signal(object)
    failed = Signal(str)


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


class FloatingDashboard(QDialog):
    def __init__(self, parent: QWidget):
        super().__init__(parent, Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint)
        self.setWindowTitle("WinGo · Research dashboard")
        self.resize(360, 330)
        layout = QVBoxLayout(self)
        layout.addWidget(_label("LOCAL RESEARCH", "eyebrow"))
        self.state = _label("Connecting to local database…", "title")
        self.count = _label("Stored records  —")
        self.gaps = _label("Potential missing periods  —")
        self.import_result = _label("Last import  —")
        self.new_records = _label("New records this session  0")
        self.duplicates = _label("Duplicates rejected this session  0")
        self.latest = _label("Latest completed period  —")
        self.collection = _label("Collection  Stopped")
        for label in (
            self.state,
            self.count,
            self.new_records,
            self.duplicates,
            self.gaps,
            self.latest,
            self.collection,
            self.import_result,
        ):
            layout.addWidget(label)
        layout.addStretch()
        layout.addWidget(
            _label("Historical collection only · Models are not yet evaluated.", "muted")
        )


class MainWindow(QMainWindow):
    def __init__(self, database_path: Path):
        super().__init__()
        self.setWindowTitle("WinGo AI Research")
        self.resize(1120, 780)
        self.repository = HistoryRepository(database_path)
        self.service = ImportService(self.repository)
        self.thread_pool = QThreadPool(self)
        self.thread_pool.setMaxThreadCount(1)
        self._active_job = None
        self._job_callback = None
        self._busy = False
        self._report: CSVValidationReport | None = None
        self._source_name = ""
        self._bridge = None
        self._collection_inflight = Event()
        self._pending_refresh = False
        self._session_inserted = 0
        self._session_duplicates = 0
        self._collection_signals = _CollectionSignals(self)
        self._collection_signals.collected.connect(self._collection_arrived)
        self._collection_signals.failed.connect(self._collection_failed)
        self.dashboard = FloatingDashboard(self)
        self._build_ui(database_path)
        self.collection_timer = QTimer(self)
        self.collection_timer.setInterval(1000)
        self.collection_timer.timeout.connect(self._poll_collection)
        self.collection_timer.start()
        self.backup_timer = QTimer(self)
        self.backup_timer.setInterval(15 * 60 * 1000)
        self.backup_timer.timeout.connect(self._maintain_backup)
        self.backup_timer.start()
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
        titles.addWidget(_label("Historical collection workspace · Phase 2", "muted"))
        heading.addLayout(titles)
        heading.addStretch()
        self.dashboard_button = QPushButton("Floating dashboard")
        self.dashboard_button.clicked.connect(self.show_dashboard)
        heading.addWidget(self.dashboard_button)
        layout.addLayout(heading)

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
        layout.addLayout(cards)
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
        layout.addLayout(collection_cards)
        layout.addWidget(_label(f"Database: {database_path.resolve()}", "muted"))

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
        layout.addLayout(controls)

        self.preview_summary = _label(
            "Import CSV, JSON, a saved HTML history table, or a screenshot for review."
        )
        layout.addWidget(self.preview_summary)
        commit_controls = QHBoxLayout()
        self.partial = QCheckBox("Import valid rows even if other rows are invalid")
        self.partial.toggled.connect(self._update_controls)
        self.commit_button = QPushButton("Import validated records")
        self.commit_button.setEnabled(False)
        self.commit_button.clicked.connect(self.commit)
        commit_controls.addWidget(self.partial)
        commit_controls.addStretch()
        commit_controls.addWidget(self.commit_button)
        layout.addLayout(commit_controls)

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
        form.addLayout(fields)
        self.permission = QCheckBox(
            "I am authorized to collect displayed history from this page, "
            "and its permissions allow it."
        )
        self.permission.toggled.connect(self._update_controls)
        form.addWidget(self.permission)
        buttons = QHBoxLayout()
        self.start_button = QPushButton("Start Collection")
        self.start_button.clicked.connect(self.start_collection)
        self.stop_button = QPushButton("Stop Collection")
        self.stop_button.clicked.connect(self.stop_collection)
        buttons.addWidget(self.start_button)
        buttons.addWidget(self.stop_button)
        buttons.addStretch()
        form.addLayout(buttons)
        self.collection_status = _label("Stopped. No Chrome connection is active.")
        form.addWidget(self.collection_status)
        form.addWidget(
            _label(
                "Load the bundled chrome_extension folder in Chrome's extension developer mode. "
                "After starting here, pair the extension with the local bridge port and token, "
                "then authorize the current tab. Keep the history table visible. "
                "The extension stops if the page URL changes or the application disconnects.",
                "muted",
            )
        )
        self.backup_status = _label("Automatic backups: checking on startup…", "muted")
        form.addWidget(self.backup_status)
        form.addStretch()
        self.tabs.addTab(panel, "Chrome collection")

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

    @Slot()
    def show_dashboard(self):
        self.dashboard.show()
        self.dashboard.raise_()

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
        running = self._bridge is not None and self._bridge.status["running"]
        self.start_button.setEnabled(
            not self._busy
            and not running
            and not self._collection_inflight.is_set()
            and self.permission.isChecked()
        )
        self.stop_button.setEnabled(running)
        self.authorized_url.setEnabled(not running)
        self.collection_port.setEnabled(not running)
        self.permission.setEnabled(not running)
        self.copy_token_button.setEnabled(running)
        can_commit = (
            self._report is not None
            and self._report.valid_rows > 0
            and (self._report.is_valid or self.partial.isChecked())
        )
        self.commit_button.setEnabled(not self._busy and can_commit)

    def _run_job(self, function: Callable, callback: Callable):
        if self._busy:
            return
        self._busy = True
        self.progress.show()
        self._update_controls()
        self._job_callback = callback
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
        self.notice.setText(message)
        if self._report is None:
            self.preview_summary.setText("Operation failed. Review the error details below.")
        self.dashboard.state.setText("Last operation failed · refresh to check database")
        QMessageBox.warning(self, "Operation failed", message)

    @Slot()
    def _job_finished(self):
        self._busy = False
        self._active_job = None
        self._job_callback = None
        self.progress.hide()
        self._update_controls()
        if self._pending_refresh:
            self._pending_refresh = False
            QTimer.singleShot(0, self.refresh)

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

    def _snapshot(self):
        self.repository.initialize()
        backup = None
        backup_warning = None
        try:
            backup = self.service.ensure_daily_backup()
        except (BackupError, OSError) as exc:
            backup_warning = str(exc)
        return (
            self.repository.status(),
            self.repository.fetch_records(limit=500),
            self.repository.detect_missing_periods(),
            self.repository.metrics(),
            backup,
            self.repository.fetch_conflicts(limit=100),
            backup_warning,
        )

    @Slot()
    def refresh(self):
        self._run_job(self._snapshot, self._show_snapshot)

    def _show_snapshot(self, snapshot):
        status, records, gaps, metrics, backup, conflicts, backup_warning = snapshot
        self.record_count.setText(f"{status.records:,}")
        self.gap_count.setText(f"{gaps.total_missing:,}")
        self.database_state.setText("Ready")
        self.latest_period.setText(status.latest_completed_period or "—")
        self.latest_period.setToolTip("Highest stored numeric period ID, not a live game status.")
        self.dashboard.latest.setText(
            f"Latest completed period  {status.latest_completed_period or '—'}"
        )
        self.dashboard.state.setText("SQLite ready · local")
        self.dashboard.count.setText(f"Stored records  {status.records:,}")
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
        if gaps.ambiguous_numeric_ids:
            self.notice.setText(
                f"{len(gaps.ambiguous_numeric_ids)} numeric period aliases have different leading "
                "zeros. They are stored separately; review before analysis."
            )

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
        self.dashboard.duplicates.setText(
            f"Duplicates rejected this session  {self._session_duplicates:,}"
        )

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
    def start_collection(self):
        if self._busy or self._collection_inflight.is_set() or not self.permission.isChecked():
            return
        from ..collection import CollectionBridge

        try:
            if self._bridge is not None and self._bridge.status["running"]:
                return
            zone = self.timezone.currentText().strip()
            from ..validation import resolve_timezone

            resolve_timezone(zone)

            def collect(source_url, rows, collected_at):
                self._collection_inflight.set()
                try:
                    # Browser provenance comes from the paired bridge, never row-supplied metadata.
                    core = {"period_id", "number", "colour", "size", "timestamp", "completed"}
                    clean_rows = [{k: v for k, v in row.items() if k in core} for row in rows]
                    outcome = self.service.collect_rows(
                        clean_rows,
                        source_name=source_url,
                        collection_timestamp=datetime.fromisoformat(
                            collected_at.replace("Z", "+00:00")
                        ),
                        naive_timezone=zone,
                    )
                    self._collection_signals.collected.emit(outcome)
                    return {
                        "inserted": outcome.insertion.inserted,
                        "duplicates": outcome.insertion.duplicates,
                        "conflicts": outcome.insertion.conflicts,
                        "invalid_rows": outcome.validation.invalid_rows,
                        "total_rows": outcome.validation.total_rows,
                    }
                except Exception as exc:
                    self._collection_signals.failed.emit(str(exc))
                    raise
                finally:
                    self._collection_inflight.clear()

            bridge = CollectionBridge(
                collect,
                allowed_url=self.authorized_url.text().strip(),
                port=int(self.collection_port.text().strip()),
            )
            bridge.start()
            self._bridge = bridge
            self.collection_token.setText(bridge.token)
            self.collection_status.setText(
                f"Listening at {bridge.address}. "
                "Pair Chrome and authorize the displayed history tab."
            )
            self.dashboard.collection.setText("Collection  Waiting for Chrome")
        except (OSError, ValueError, RuntimeError) as exc:
            self.collection_status.setText(f"Could not start collection: {exc}")
        self._update_controls()

    @Slot()
    def stop_collection(self):
        if self._bridge is not None:
            self._bridge.stop()
        self.collection_token.clear()
        suffix = (
            " An already accepted batch may finish saving."
            if self._collection_inflight.is_set()
            else ""
        )
        self.collection_status.setText(f"Stopped. No new batches will be accepted.{suffix}")
        self.dashboard.collection.setText("Collection  Stopped")
        self._update_controls()

    @Slot(object)
    def _collection_arrived(self, outcome):
        self._session_inserted += outcome.insertion.inserted
        self._session_duplicates += outcome.insertion.duplicates
        self._show_session_counts()
        running = self._bridge is not None and self._bridge.status["running"]
        self.collection_status.setText(
            ("" if running else "Stopped. Accepted batch finished. ")
            + (
                f"Saved batch: {outcome.insertion.inserted:,} new, "
                f"{outcome.insertion.duplicates:,} duplicates, "
                f"{outcome.insertion.conflicts:,} conflicts."
            )
        )
        if outcome.backup_warning:
            self.backup_status.setText(outcome.backup_warning)
        self.dashboard.collection.setText(
            "Collection  Receiving displayed history" if running else "Collection  Stopped"
        )
        if self._busy:
            self._pending_refresh = True
        else:
            self.refresh()

    @Slot(str)
    def _collection_failed(self, message):
        running = self._bridge is not None and self._bridge.status["running"]
        prefix = "Collection needs attention" if running else "Stopped; accepted batch failed"
        self.collection_status.setText(f"{prefix}: {message}")
        self.dashboard.collection.setText(
            "Collection  Batch rejected; review source" if running else "Collection  Stopped"
        )

    @Slot()
    def _poll_collection(self):
        self._update_controls()
        if self._bridge is not None:
            status = self._bridge.status
            if status["running"] and status["last_error"]:
                self.collection_status.setText(
                    f"Collection connection issue: {status['last_error']}"
                )

    @Slot()
    def _maintain_backup(self):
        if not self._busy:
            self._run_job(
                self.service.ensure_daily_backup,
                lambda path: self.backup_status.setText(
                    f"Automatic backups checked: {path or 'current'}"
                ),
            )

    def closeEvent(self, event):
        if self._bridge is not None:
            self.stop_collection()
        if self._collection_inflight.is_set():
            self.notice.setText(
                "Finishing an accepted collection batch. Close after saving finishes."
            )
            event.ignore()
            return
        if self._busy:
            self.notice.setText("An operation is running. Close the window after it finishes.")
            event.ignore()
            return
        self.dashboard.close()
        event.accept()


STYLE = """
QWidget { background: #101923; color: #e3edf4; font-family: 'Segoe UI'; font-size: 13px; }
QLabel#title { font-size: 26px; font-weight: 650; }
QLabel#metric { font-size: 25px; font-weight: 650; color: #63e2c6; }
QLabel#eyebrow { color: #9aafbf; font-size: 11px; font-weight: 600; }
QLabel#muted { color: #9aafbf; font-size: 12px; }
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


def launch(database_path: Path) -> int:
    app = QApplication.instance() or QApplication([])
    app.setApplicationName("WinGo AI Research")
    app.setOrganizationName("WinGo AI Research")
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    window = MainWindow(database_path)
    app.aboutToQuit.connect(window.thread_pool.waitForDone)
    app.aboutToQuit.connect(window.stop_collection)
    window.show()
    return app.exec()

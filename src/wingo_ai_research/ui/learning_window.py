"""Error analysis window: shows prepared results and never computes any itself."""

from __future__ import annotations

import re

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from ..feature_report import interval_text, percent
from ..learning_metrics import WINDOWS
from ..learning_report import TARGET_TITLES
from ..model_streaks import FULL
from ..pattern_report import number_text
from ..training_jobs import job_state
from .main_window import _fill, _label, _table

_INK, _MUTED = QColor("#e3edf4"), QColor("#9aafbf")
_SURFACE, _GRID, _LINE = QColor("#14202c"), QColor("#293d4e"), QColor("#63e2c6")


class HistoryChart(QWidget):
    """Accuracy through time for each target, beside the level chance alone gives.

    Three panels share one 0 to 100% scale. Whiskers are 95% intervals.
    """

    def __init__(self):
        super().__init__()
        self.blocks: list[dict] = []
        self._points: list[tuple[QPointF, str]] = []
        self.setMinimumHeight(210)
        self.setMouseTracking(True)

    def show_blocks(self, blocks: list[dict]) -> None:
        self.blocks = blocks
        self.setAccessibleDescription(f"Accuracy in {len(blocks)} blocks; see the table below.")
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), _SURFACE)
        self._points = []
        if not self.blocks:
            painter.setPen(_MUTED)
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "No evaluated rounds yet")
            return
        width = self.width() / len(TARGET_TITLES)
        for index, (target, title) in enumerate(TARGET_TITLES.items()):
            area = QRectF(index * width + 46, 34, width - 62, self.height() - 60)
            self._panel(painter, area, target, title)

    def _panel(self, painter: QPainter, area: QRectF, target: str, title: str) -> None:
        def y(share: float) -> float:
            return area.bottom() - share * area.height()

        painter.setPen(_INK)
        painter.drawText(QPointF(area.left(), 20), title)
        for share in (0, 0.5, 1):
            painter.setPen(QPen(_GRID, 1))
            painter.drawLine(QPointF(area.left(), y(share)), QPointF(area.right(), y(share)))
            painter.setPen(_MUTED)
            painter.drawText(
                QRectF(area.left() - 44, y(share) - 9, 38, 18),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                f"{share:.0%}",
            )
        step = area.width() / len(self.blocks)
        centres = [area.left() + step * (index + 0.5) for index in range(len(self.blocks))]
        # Chance depends slightly on which labels were named, so it is drawn per block.
        painter.setPen(QPen(_MUTED, 1.5, Qt.PenStyle.DashLine))
        for centre, block in zip(centres, self.blocks, strict=True):
            level = y(block[target]["chance_rate"])
            painter.drawLine(QPointF(centre - step / 2, level), QPointF(centre + step / 2, level))
        points = []
        for centre, block in zip(centres, self.blocks, strict=True):
            scores = block[target]
            low, high = scores["interval_95"]
            painter.setPen(QPen(_LINE.darker(170), 1.5))
            painter.drawLine(QPointF(centre, y(low)), QPointF(centre, y(high)))
            points.append(QPointF(centre, y(scores["accuracy"])))
            self._points.append(
                (
                    points[-1],
                    f"{title}, periods {block['first_period']} to {block['last_period']}\n"
                    f"{block['rounds']} rounds{'' if block['complete'] else ' (incomplete block)'}"
                    f"\nAccuracy {percent(scores['accuracy'])} ({interval_text((low, high))})"
                    f"\nChance {percent(scores['chance_rate'])}",
                )
            )
        painter.setPen(QPen(_LINE, 2))
        painter.drawPolyline(points)
        painter.setPen(QPen(_SURFACE, 2))
        painter.setBrush(_LINE)
        for point in points:
            painter.drawEllipse(point, 5, 5)
        painter.setPen(_MUTED)
        painter.drawText(
            QRectF(area.left(), area.bottom() + 6, area.width(), 18),
            Qt.AlignmentFlag.AlignCenter,
            f"oldest to newest, {self.blocks[0]['rounds']} rounds per point",
        )

    def mouseMoveEvent(self, event) -> None:
        position = event.position()
        near = min(
            self._points,
            key=lambda item: (item[0] - position).manhattanLength(),
            default=None,
        )
        if near and (near[0] - position).manhattanLength() < 40:
            QToolTip.showText(event.globalPosition().toPoint(), near[1], self)
        else:
            QToolTip.hideText()


class LearningWindow(QDialog):
    opened = Signal()
    resources_changed = Signal(object)
    interval_changed = Signal(int)

    def __init__(self, parent: QWidget):
        super().__init__(parent, Qt.WindowType.Window)
        self.setWindowTitle("WinGo · AI training and performance")
        self.resize(1120, 760)
        self.report: dict | None = None
        self._busy = self._training = False
        self.work_state = "idle"
        self.last_job = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(12)

        controls = QHBoxLayout()
        controls.addWidget(_label("Show"))
        self.view_choice = QComboBox()
        self.view_choice.setMinimumContentsLength(26)
        self.view_choice.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.view_choice.currentIndexChanged.connect(self._show_view)
        controls.addWidget(self.view_choice)
        controls.addStretch()
        self.automatic = QCheckBox("Train automatically when due")
        self.train_button = QPushButton("Train now")
        self.train_button.setObjectName("primary")
        self.pause_button = QPushButton("Pause")
        self.rollback_button = QPushButton("Restore previous champion")
        self.export_button = QPushButton("Export report")
        for widget in (
            self.automatic,
            self.train_button,
            self.pause_button,
            self.rollback_button,
            self.export_button,
        ):
            controls.addWidget(widget)
        layout.addLayout(controls)

        self.status = _label("Loading…", "windowStatus")
        self.outcome = _label("", "muted")
        layout.addWidget(self.status)
        layout.addWidget(self.outcome)

        cards = QHBoxLayout()
        self.cards = {}
        for key, title in (
            ("all", "Evaluated simulations"),
            ("rounds", "Rounds for this model"),
            *TARGET_TITLES.items(),
        ):
            card = QFrame()
            card.setObjectName("card")
            inside = QVBoxLayout(card)
            inside.setContentsMargins(14, 10, 14, 10)
            inside.addWidget(_label(title, "eyebrow"))
            value, note = _label("—", "metric"), _label("", "muted")
            inside.addWidget(value)
            inside.addWidget(note)
            self.cards[key] = (value, note)
            cards.addWidget(card, 1)
        layout.addLayout(cards)

        self.views = QTabWidget()
        self._build_overview()
        self._build_streaks()
        self._build_health()
        self._build_accuracy()
        self._build_comparison()
        self._build_history()
        self._build_errors()
        self._build_confusion()
        self._build_membership()
        self._build_training()
        self._build_models()
        self._build_optimization()
        self._build_recommendations()
        layout.addWidget(self.views, 1)
        self.disclaimer = _label("", "muted")
        layout.addWidget(self.disclaimer)
        self.set_busy(False)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not event.spontaneous():
            self.opened.emit()

    def _page(self, title: str) -> QVBoxLayout:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 10, 0, 0)
        self.views.addTab(page, title)
        return layout

    def _build_overview(self) -> None:
        layout = self._page("Training dashboard")
        row = QHBoxLayout()
        self.training_cards = {}
        for key, title in (
            ("record_count", "Historical records"),
            ("training_rounds", "Usable training rounds"),
            ("total_models", "Available models"),
            ("active_models", "Eligible models"),
            ("inactive_models", "Inactive models"),
        ):
            card = QFrame()
            card.setObjectName("card")
            inside = QVBoxLayout(card)
            inside.setContentsMargins(14, 10, 14, 10)
            inside.addWidget(_label(title, "eyebrow"))
            self.training_cards[key] = value = _label("—", "metric")
            inside.addWidget(value)
            row.addWidget(card, 1)
        layout.addLayout(row)

        self.training_details = _table(["Training", "Current value"])
        self.train_progress = QProgressBar()
        self.train_progress.setRange(0, 1)
        self.train_progress.setValue(0)
        self.train_progress.setFormat("Idle")
        layout.addWidget(self.train_progress)
        layout.addWidget(self.training_details, 3)
        self.job_table = _table(
            ["Started (UTC)", "Mode", "Status", "Last stage", "Rounds evaluated"]
        )
        layout.addWidget(_label("Recent training jobs"))
        layout.addWidget(self.job_table, 2)

    def _build_streaks(self):
        layout = self._page("Model streaks")
        self.streak_scope = QComboBox()
        self.streak_scope.currentIndexChanged.connect(self._show_streaks)
        layout.addWidget(self.streak_scope)
        self.streak_note = _label("")
        self.streak_note.setWordWrap(True)
        layout.addWidget(self.streak_note)
        self.streak_table = _table(
            [
                "Evidence",
                "Source / game",
                "Checkpoint or family",
                "Target",
                "Rounds",
                "Comparable",
                "Right",
                "Wrong",
                "Accuracy",
                "Current at last result",
                "Last period",
                "Right min / max / mean",
                "Wrong min / max / mean",
                "Correct lengths × counts",
                "Incorrect lengths × counts",
            ]
        )
        layout.addWidget(self.streak_table)
        layout.addWidget(
            _label(
                "Runs reset at gaps and checkpoint changes. Counts include the final observed run."
            )
        )

    def _choose_streaks(self):
        report = self.report["streaks"]
        key = self.view_choice.currentData()
        previous = self.streak_scope.currentData()
        self.streak_scope.blockSignals(True)
        self.streak_scope.clear()
        self.streak_scope.addItem(FULL, "")
        models = {m["model_id"] for m in self.report["models"] if m["model_name"] == key}
        if key == "champion" and self.report["champion"]:
            models.add(self.report["champion"]["model_id"])
        for cohort, peers in report["cohorts"].items():
            if key in peers or models.intersection(peers):
                self.streak_scope.addItem(
                    f"{cohort} · identical unseen periods · {len(peers)} checkpoints", cohort
                )
        self.streak_scope.setCurrentIndex(max(self.streak_scope.findData(previous), 0))
        self.streak_scope.blockSignals(False)
        self._show_streaks()

    def _show_streaks(self, *_):
        if self.report is None:
            return
        cohort = self.streak_scope.currentData()
        model = self.view_choice.currentData()
        rows = [
            r
            for r in self.report["streaks"]["rows"]
            if r["cohort"] == cohort and (cohort or r["model"] == model)
        ]
        note = (
            "Every checkpoint below scored the same original periods in this evidence stream."
            if cohort
            else "Full histories include disputed records. Comparable rounds pass evidence checks."
        )
        self.streak_note.setText(note if rows else "No resolved predictions for this selection.")

        def lengths(r, side):
            mean = r[side + "_average"]
            return (
                "—"
                if mean is None
                else f"{r[side + '_shortest']} / {r[side + '_longest']} / {mean:.2f}"
            )

        def distribution(r, side):
            return (
                ", ".join(
                    f"{length} × {count}" for length, count in r[side + "_distribution"].items()
                )
                or "—"
            )

        _fill(
            self.streak_table,
            (
                (
                    r["evidence"],
                    f"{r['source']} / {r['game']}",
                    r["model"],
                    TARGET_TITLES[r["target"]],
                    r["evaluated"],
                    r["comparable_rounds"],
                    r["correct"],
                    r["incorrect"],
                    percent(r["accuracy"]),
                    f"{r['current']} {r['current_length']}",
                    r["last_period"],
                    lengths(r, "correct"),
                    lengths(r, "incorrect"),
                    distribution(r, "correct"),
                    distribution(r, "incorrect"),
                )
                for r in rows
            ),
        )

    def _build_health(self) -> None:
        layout = self._page("Health and reliability")
        top = QHBoxLayout()
        self.health_status = _label("Health: checking…", "windowStatus")
        top.addWidget(self.health_status, 1)
        self.diagnostics_button = QPushButton("Export diagnostics")
        self.diagnostics_button.setEnabled(False)
        top.addWidget(self.diagnostics_button)
        layout.addLayout(top)
        row = QHBoxLayout()
        self.health_cards = {}
        for key, title in (
            ("database", "Database integrity"),
            ("backup", "Backups"),
            ("resources", "Resources"),
            ("features", "Feature verification"),
            ("verification", "Feedback verification"),
            ("budget", "Error budget"),
        ):
            card = QFrame()
            card.setObjectName("card")
            inside = QVBoxLayout(card)
            inside.setContentsMargins(14, 10, 14, 10)
            inside.addWidget(_label(title, "eyebrow"))
            value, note = _label("—", "metric"), _label("", "muted")
            inside.addWidget(value)
            inside.addWidget(note)
            self.health_cards[key] = (value, note)
            row.addWidget(card, 1)
        layout.addLayout(row)
        layout.addWidget(_label("Notifications"))
        self.notice_table = _table(["Level", "Source", "Message"])
        self.notice_table.setWordWrap(True)
        layout.addWidget(self.notice_table, 1)
        layout.addWidget(_label("Model health · verified rounds only"))
        self.health_table = _table(
            [
                "Model type",
                "Status",
                "Latest version",
                "Evaluated",
                "Number accuracy",
                "Log loss / chance",
                "Calibration",
                "Verdict",
            ]
        )
        layout.addWidget(self.health_table, 2)
        layout.addWidget(
            _label("Shared error budget of the champion · at most 5% false alarms in all")
        )
        self.budget_table = _table(["Check", "Share", "Spent", "Checks run", "Next level"])
        layout.addWidget(self.budget_table, 1)

    def _show_health(self, health: dict | None) -> None:
        if not health:
            return
        self.health_status.setText(
            f"Health: {health['status']}  ·  checked {_time(health['checked_at'])} UTC"
        )
        cards = self.health_cards
        database = health["database"]
        integrity = database.get("integrity") or {}
        cards["database"][0].setText(
            "Passed" if integrity.get("ok") else ("Failed" if integrity else "Missing")
        )
        cards["database"][1].setText(
            f"{database.get('records', 0):,} records · {database['size_mib']:,.1f} MiB · "
            f"checked {_time(integrity['checked_at'])}"
            if integrity
            else database["path"]
        )
        backup = health["backup"]
        cards["backup"][0].setText(
            "None yet" if not backup["latest"] else f"{backup['age_hours']:,.1f} h old"
        )
        cards["backup"][1].setText(
            f"{backup['count']:,} kept · "
            + ("changes since the newest" if backup["outdated"] else "current")
        )
        resources = health["resources"]
        cards["resources"][0].setText(f"{resources['disk_free_mib'] / 1024:,.1f} GiB free")
        memory = resources["memory_total_mib"]
        cards["resources"][1].setText(
            f"{resources['cpu_count'] or '—'} CPUs · "
            + (f"{memory / 1024:,.0f} GiB RAM · " if memory else "")
            + f"app {number_text(resources['app_memory_mib'], 0)} MiB · "
            + ("GPU ready" if resources["gpu_available"] else "no GPU")
        )
        features = health["features"]
        snapshots = features["snapshots"]
        if snapshots:
            cards["features"][0].setText(f"{snapshots.get('reproduced', 0):,} reproduced")
            cards["features"][1].setText(
                f"{snapshots.get('differs', 0):,} differ · "
                f"{snapshots.get('unverifiable', 0):,} unverifiable · review "
                f"#{features['snapshot_review']}"
            )
        else:
            cards["features"][0].setText("—")
            cards["features"][1].setText("Checked with the next review of all 618 inputs")
        verification = health["verification"]
        problems = verification["problems"]
        cards["verification"][0].setText(
            f"{sum(problems.values()):,} failed" if problems else "Passed"
        )
        cards["verification"][1].setText(_verification(verification))
        budget = health["budget"]["budget"]
        cards["budget"][0].setText(f"{budget['spent']:.2%} of 5%" if budget else "—")
        cards["budget"][1].setText(
            f"Champion {budget['champion']} · at most {budget['bound']:.2%} in all"
            if budget
            else "Starts with the first champion"
        )
        _fill(
            self.notice_table,
            (
                (notice["level"].capitalize(), notice["source"].capitalize(), notice["message"])
                for notice in health["notifications"]
            )
            if health["notifications"]
            else [("OK", "All", "No problems found.")],
        )
        self.notice_table.resizeRowsToContents()
        _fill(
            self.health_table,
            (
                (
                    row["title"] + (" · champion" if row["champion"] else ""),
                    row["status"].capitalize(),
                    row["latest_version"] or "—",
                    f"{row['evaluated']:,}",
                    percent(row["number_accuracy"]),
                    f"{number_text(row['number_log_loss'], 4)} / "
                    f"{number_text(row['chance_log_loss'], 4)}",
                    "Poor: " + ", ".join(TARGET_TITLES[key] for key in row["poorly_calibrated"])
                    if row["poorly_calibrated"]
                    else ("No problem found" if row["evaluated"] else "—"),
                    row["verdict"],
                )
                for row in health["models"]["models"]
            ),
        )
        _fill(
            self.budget_table,
            (
                (
                    part["title"],
                    f"{part['share']:.0%}",
                    f"{part['spent']:.3%}",
                    "every round" if part["checks"] is None else f"{part['checks']:,}",
                    "—" if part["next_level"] is None else f"{part['next_level']:.4%}",
                )
                for part in (budget["parts"] if budget else ())
            ),
        )

    def _build_comparison(self) -> None:
        layout = self._page("Model comparison")
        self.compare_table = _table(
            ["Model or family", "Evaluated", "Number", "Colour", "Big/Small", "Log loss", "Brier"]
        )
        layout.addWidget(_label("Number log loss and Brier score are shown for each model."))
        layout.addWidget(self.compare_table, 2)
        row = QHBoxLayout()
        row.addWidget(_label("Recent results for the selected model"))
        self.results_choice = QComboBox()
        for count in WINDOWS:
            self.results_choice.addItem(f"Last {count:,}", count)
        self.results_choice.currentIndexChanged.connect(self._show_recent_evaluations)
        row.addWidget(self.results_choice)
        row.addStretch()
        layout.addLayout(row)
        self.recent_evaluations = _table(
            [
                "Period",
                "Model version",
                "Number · predicted / actual",
                "Colour · predicted / actual",
                "Big/Small · predicted / actual",
            ]
        )
        layout.addWidget(self.recent_evaluations, 3)

    def _show_recent_evaluations(self, *_):
        view = self._view()
        limit = self.results_choice.currentData()

        def outcome(row, target):
            predicted, actual = row[f"predicted_{target}"], row[f"actual_{target}"]
            verdict = "correct" if predicted == actual else "incorrect"
            return f"{predicted} / {actual} ({verdict})"

        _fill(
            self.recent_evaluations,
            (
                (
                    row["period_id"],
                    row["model_id"],
                    *(outcome(row, target) for target in TARGET_TITLES),
                )
                for row in (view["recent_evaluations"][:limit] if view else [])
            ),
        )

    def _build_accuracy(self) -> None:
        layout = self._page("Accuracy")
        self.reliability_text = _label("")
        self.score_table = _table(
            ["Target", "Right", "Wrong", "Accuracy", "95% interval", "Chance", "p, this row"]
            + ["Log loss", "Chance log loss", "Brier", "Chance Brier"]
        )
        self.rolling_table = _table(
            [
                "Target",
                "Last",
                "Evaluated",
                "Accuracy",
                "Log loss",
                "Brier",
                "Note",
                "Right",
                "Wrong",
            ]
        )
        layout.addWidget(self.reliability_text)
        layout.addWidget(self.score_table, 2)
        layout.addWidget(self.rolling_table, 3)

    def _build_history(self) -> None:
        layout = self._page("Performance history")
        layout.addWidget(
            _label(
                "Simulation accuracy with 95% intervals. Dashes show chance."
            )
        )
        self.chart = HistoryChart()
        self.history_table = _table(
            ["First period", "Last period", "Rounds", "Number", "Colour", "Big/Small"]
            + ["Number log loss", "Chance log loss"]
        )
        layout.addWidget(self.chart, 3)
        layout.addWidget(self.history_table, 2)

    def _build_errors(self) -> None:
        layout = self._page("Why it missed")
        self.error_text = _label("")
        self.finding_table = _table(["Possible cause", "Verdict", "Adjusted p", "Evidence"])
        self.finding_table.setWordWrap(True)
        self.miss_table = _table(["Target", "Actual label", "Came up", "Missed", "Times predicted"])
        layout.addWidget(self.error_text)
        layout.addWidget(self.finding_table, 3)
        layout.addWidget(self.miss_table, 2)

    def _build_confusion(self) -> None:
        layout = self._page("Confusion && calibration")
        row = QHBoxLayout()
        row.addWidget(_label("Target"))
        self.target_choice = QComboBox()
        for target, title in TARGET_TITLES.items():
            self.target_choice.addItem(title, target)
        self.target_choice.currentIndexChanged.connect(self._show_target)
        row.addWidget(self.target_choice)
        row.addStretch()
        layout.addLayout(row)
        self.confusion_table = _table([])
        self.calibration_text = _label("")
        self.calibration_table = _table(["Rounds", "Stated probability", "Happened"])
        layout.addWidget(self.confusion_table, 3)
        layout.addWidget(self.calibration_text)
        layout.addWidget(self.calibration_table, 1)

    def _build_membership(self) -> None:
        layout = self._page("Colour overlap")
        self.member_text = _label("")
        self.member_table = _table(
            ["Includes", "Came up", "Average stated", "Chance", "Brier", "Log loss"]
            + ["Said yes: right / wrong", "Said no: right / wrong", "Calibration"]
        )
        layout.addWidget(self.member_text)
        layout.addWidget(self.member_table, 1)

    def _build_training(self) -> None:
        layout = self._page("Training")
        self.champion_text = _label("")
        self.event_table = _table(["Time (UTC)", "Event", "Model", "Details"])
        self.event_table.setWordWrap(True)
        self.model_table = _table(
            ["Model", "Trained on", "Adjustable values", "Training log loss", "Tuning log loss"]
            + ["Settings", "Dataset version"]
        )
        layout.addWidget(self.champion_text)
        layout.addWidget(self.event_table, 1)
        self.improvement_table = _table(
            [
                "Cycle",
                "Decision",
                "Old number accuracy",
                "Candidate",
                "Updated accuracy",
                "Old log loss",
                "Candidate log loss",
                "Completed (UTC)",
            ]
        )
        layout.addWidget(self.improvement_table, 1)
        layout.addWidget(self.model_table, 1)

    def _build_models(self) -> None:
        layout = self._page("Models")
        row = QHBoxLayout()
        row.addWidget(_label("Computer use"))
        self.profile_choice = QComboBox()
        self.profile_choice.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.gpu_choice = QCheckBox("Use the graphics card")
        for widget in (self.profile_choice, self.gpu_choice):
            row.addWidget(widget)
        row.addStretch()
        row.addWidget(_label("Retrain after"))
        self.interval_choice = QComboBox()
        self.interval_choice.setToolTip("Counts new rounds eligible for independent validation.")
        self.interval_choice.activated.connect(self._change_interval)
        row.addWidget(self.interval_choice)
        self.profile_choice.activated.connect(self._change_resources)
        self.gpu_choice.clicked.connect(self._change_resources)
        custom = QHBoxLayout()
        self.custom_limits = {}
        for key, label, low, high in (
            ("cpu_threads", "Threads", 1, 64),
            ("trial_limit", "Trials per model", 1, 500),
            ("time_limit", "Search seconds", 1, 86400),
            ("ram_mib", "RAM guard (MiB)", 0, 262144),
        ):
            custom.addWidget(_label(label))
            self.custom_limits[key] = spin = QSpinBox()
            spin.setRange(low, high)
            if key == "ram_mib":
                spin.setSpecialValueText("Off")
            custom.addWidget(spin)
        self.save_limits = QPushButton("Apply custom limits")
        self.save_limits.clicked.connect(self._change_resources)
        custom.addWidget(self.save_limits)
        custom.addStretch()
        self.resource_summary = _label("", "muted")
        self.resource_summary.setWordWrap(True)
        self.registry_text = _label("")
        self.registry_table = _table(["Model type", "Group", "Needs", "Status", "Note"])
        layout.addLayout(row)
        layout.addLayout(custom)
        layout.addWidget(self.resource_summary)
        layout.addWidget(self.registry_text)
        layout.addWidget(self.registry_table, 1)

    def _change_interval(self, *_):
        value = self.interval_choice.currentData()
        if value == "custom":
            previous = self.report["training"]["retrain_every"]
            value, confirmed = QInputDialog.getInt(
                self,
                "Retraining interval",
                "New evaluable rounds",
                previous or 100,
                50,
                1000,
            )
            if not confirmed:
                self.interval_choice.setCurrentIndex(self.interval_choice.findData(previous))
                return
        self.interval_changed.emit(value)

    def _change_resources(self, *_) -> None:
        profile = self.profile_choice.currentData()
        if profile is not None:
            self.resources_changed.emit(
                {
                    "profile": profile,
                    "gpu": self.gpu_choice.isChecked(),
                    **{key: spin.value() for key, spin in self.custom_limits.items()},
                }
            )

    def _build_optimization(self) -> None:
        layout = self._page("Optimization")
        self.optimization_status = _label("")
        self.optimization_status.setWordWrap(True)
        self.optimization_scores = _table(
            ["Number evaluation", "Model", "Accuracy", "Log loss", "Brier score"]
        )
        self.optimization_models = _table(
            ["Model version", "Selected features", "Ensemble weights", "Elapsed (s)"]
        )
        self.optimization_trials = _table(
            ["Model", "Trial", "Status", "Log loss", "Brier", "Wall (s)", "CPU (s)", "Settings"]
        )
        layout.addWidget(self.optimization_status)
        layout.addWidget(self.optimization_scores, 1)
        layout.addWidget(self.optimization_models, 1)
        layout.addWidget(self.optimization_trials, 2)

    def _show_optimization(self, report: dict) -> None:
        registry = report["registry"]
        job = next(iter(registry["jobs"]), None)
        cycle = report["latest_cycle"] or {}
        resources = cycle.get("details", {}).get("resources", {})
        text = (
            f"{job['state'].capitalize()} · {job['stage']}"
            if job
            else "Waiting for optimization to start"
        )
        if resources.get("device"):
            text += (
                f" · Last cycle's limit was {resources['threads']} threads "
                f"on {resources['device'].upper()}"
                f" · {resources['elapsed_model_seconds']:.1f} s across models"
            )
        for event in report["events"]:
            if event["run_id"] == cycle.get("run_id") and event["event"] in (
                "Champion kept",
                "Challenger promoted",
            ):
                text += "\n" + event["details"]
                break
        self.optimization_status.setText(text)

        scores, decision = cycle.get("validation", {}), cycle.get("decision", {})
        champion = decision.get("champion_id")
        challenger = decision.get("challenger_id")
        winner = challenger if decision.get("improved") else champion
        _fill(
            self.optimization_scores,
            (
                (
                    label,
                    model_id,
                    percent(scores[model_id]["scores"]["number"]["accuracy"]),
                    number_text(scores[model_id]["scores"]["number"]["log_loss"], 4),
                    number_text(scores[model_id]["scores"]["number"]["brier"], 4),
                )
                for label, model_id in (
                    ("Previous champion", champion),
                    ("Candidate", challenger),
                    ("Updated champion", winner),
                )
                if model_id in scores
            ),
        )

        latest_models = [
            model
            for model in report["models"]
            if model["model_id"] in cycle.get("details", {}).get("models", [])
        ]
        _fill(
            self.optimization_models,
            (
                (
                    model["title"],
                    f"{len(model['features'])} selected" if model["features"] else "—",
                    ", ".join(
                        f"{member} {weight:.3f}"
                        for member, weight in model.get("members", {}).items()
                    )
                    or "—",
                    number_text(model.get("seconds"), 2),
                )
                for model in latest_models
            ),
        )
        for index, model in enumerate(latest_models):
            self.optimization_models.item(index, 1).setToolTip("\n".join(model["features"] or []))

        trials = registry["optimization_trials"]
        titles = {row["name"]: row["title"] for row in registry["models"]}
        _fill(
            self.optimization_trials,
            (
                (
                    titles.get(row["model"], row["model"]),
                    row["number"],
                    row["status"].capitalize(),
                    number_text(row["log_loss"], 4),
                    number_text(row["brier"], 4),
                    number_text(row["seconds"], 2),
                    number_text(row["cpu_seconds"], 2),
                    ", ".join(f"{key} {value}" for key, value in row["settings"].items()),
                )
                for row in trials
            ),
        )
        for index, row in enumerate(trials):
            explanation = row.get("reason") or row["search"]
            self.optimization_trials.item(index, 2).setToolTip(explanation)

    def _build_recommendations(self) -> None:
        layout = self._page("Recommendations")
        self.advice_table = _table(["Recommended next step", "Why"])
        self.advice_table.setWordWrap(True)
        layout.addWidget(self.advice_table, 1)

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.automatic.setEnabled(not busy)
        self.interval_choice.setEnabled(not busy and self.report is not None)
        resources = self.report["registry"]["resources"] if self.report else None
        self.profile_choice.setEnabled(not busy and resources is not None)
        self.gpu_choice.setEnabled(not busy and resources is not None)
        custom = bool(resources and resources["profile"] == "custom")
        for spin in self.custom_limits.values():
            spin.setEnabled(not busy and custom)
        self.save_limits.setEnabled(not busy and custom)
        self._training_buttons()
        self.export_button.setEnabled(not busy and self.report is not None)
        self.diagnostics_button.setEnabled(not busy and self.report is not None)

    def _training_buttons(self) -> None:
        moving = self.work_state in {"running", "pausing", "stopping", "saving", "limiting"}
        pending = self.work_state in {"pausing", "stopping", "saving", "limiting"}
        paused = self.work_state == "paused"
        self.train_button.setText(
            "Stop training" if moving or paused or self._training else "Train now"
        )
        self.train_button.setEnabled(not pending and (moving or not self._busy))
        self.pause_button.setText("Resume" if paused else "Pause")
        self.pause_button.setEnabled(
            not self._busy and (self.work_state == "running" or (paused and not self._training))
        )
        champion = (self.report or {}).get("champion")
        self.rollback_button.setEnabled(
            not self._busy
            and not moving
            and not self._training
            and bool(champion and champion["previous"])
        )

    def set_training(self, training: bool) -> None:
        self._training = training
        if training:
            self.work_state = "running"
            self.outcome.setText("Training: preparing the historical dataset…")
        self._training_buttons()

    def set_control_pending(self, action: str) -> None:
        self.work_state = "pausing" if action == "pause" else "stopping"
        self._training_buttons()
        self.outcome.setText("Saving progress at the next checkpoint…")

    def show_stage(self, text: str) -> None:
        if self._training:
            self.outcome.setText(f"Training: {text}…")
            self.optimization_status.setText(text)

    def show_progress(self, done: int, total: int) -> None:
        if self._training:
            self.outcome.setText(f"Training: simulated {done:,} of {total:,} unseen rounds…")

    def show_job(self, job: dict | None) -> None:
        self.last_job = job
        self.work_state = job_state(job)
        self._training_buttons()
        if self.work_state in {"paused", "stopped", "limited"}:
            result = (job or {}).get("result") or {}
            if result.get("message"):
                self.outcome.setText(result["message"])
        self._overview_details()

    def _overview_details(self) -> None:
        job = self.last_job or {}
        stage = job.get("stage", "—")
        algorithm, separator, _ = stage.partition(":")
        trial = re.search(r"trial (\d+) of up to (\d+)", stage)
        usage = job.get("usage") or {}
        active = self.work_state in {"running", "pausing", "stopping", "saving", "limiting"}
        done, total = job.get("done", 0), job.get("total", 0)
        if total:
            self.train_progress.setRange(0, total)
            self.train_progress.setValue(done)
            self.train_progress.setFormat(f"{done:,} / {total:,} validation rounds")
        else:
            self.train_progress.setRange(0, 0 if active else 1)
            self.train_progress.setValue(0)
            self.train_progress.setFormat(self.work_state.capitalize())

        def measurement(key: str, unit: str) -> str:
            value = usage.get(key)
            return f"{value:,.1f} {unit}" if value is not None else "Unavailable"

        report = self.report or {}
        training = report.get("training", {})
        trigger = training.get("message", "Waiting for training information")
        if self.work_state == "paused":
            trigger = "Paused until resumed"
        elif self.work_state in {"stopped", "limited"}:
            trigger = "Waiting for a manual start"
        elif active:
            trigger = "Rechecked after the current cycle"
        elif not training.get("automatic") and not active:
            trigger = "Automatic training is off"
        settings = job.get("resources") or report.get("registry", {}).get("resources", {})
        memory = settings.get("memory_mib")
        gpu = job.get("device", "").upper() if job.get("device") else "—"
        sample = "" if active else " (last sample)"
        _fill(
            self.training_details,
            [
                ("Status", self.work_state.capitalize()),
                (
                    "Current champion",
                    (report.get("champion") or {}).get("title", "Equal-chance reference pending"),
                ),
                ("Current stage", stage),
                ("Current algorithm", algorithm if separator else "—"),
                (
                    "Hyperparameter search",
                    f"Trial {trial[1]} of up to {trial[2]}" if trial else "—",
                ),
                (f"CPU usage{sample} · one logical core = 100%", measurement("cpu_percent", "%")),
                (f"RAM usage{sample}", measurement("ram_mib", "MiB")),
                ("Peak RAM", measurement("peak_ram_mib", "MiB")),
                (
                    f"GPU utilization{sample} · highest visible device",
                    measurement("gpu_device_percent", "%"),
                ),
                (f"Training process GPU memory{sample}", measurement("gpu_process_mib", "MiB")),
                ("Mode and device", f"{settings.get('profile', '—').capitalize()} · {gpu}"),
                ("RAM guard", f"{memory:,} MiB" if memory else "Off"),
                ("Device note", job.get("device_note") or "—"),
                (
                    "Last completed training (UTC)",
                    _time(training["last_trained_at"]) if training.get("last_trained_at") else "—",
                ),
                ("Next automatic retraining trigger", trigger),
                ("Feedback verification", _verification(report.get("verification"))),
                ("Latest error review", _review(next(iter(report.get("reviews") or []), None))),
                ("Learning from errors", _learning(report.get("adaptation"))),
            ],
        )

    def show_report(self, report: dict) -> None:
        self.report = report
        champion, training = report["champion"], report["training"]
        self.status.setText(
            f"Champion: {champion['title'] if champion else 'none yet'}  ·  {training['message']}"
        )
        self.automatic.setChecked(training["automatic"])
        every = training["retrain_every"]
        self.interval_choice.clear()
        self.interval_choice.addItem("Adaptive", 0)
        for count in sorted({50, 100, 250, 500, 1000, every} - {0}):
            self.interval_choice.addItem(f"{count:,} new rounds", count)
        self.interval_choice.addItem("Custom interval…", "custom")
        self.interval_choice.setCurrentIndex(self.interval_choice.findData(every))
        self.disclaimer.setText(report["disclaimer"])
        totals = report["totals"]
        self.cards["all"][0].setText(f"{totals['predictions']:,}")
        self.cards["all"][1].setText(f"{totals['rounds']:,} rounds, all models together")
        self.champion_text.setText(
            f"Finished training cycles: {training['finished_cycles']}. "
            + (
                f"{champion['title']} has been champion since {_time(champion['since'])} UTC. "
                if champion
                else ""
            )
        )
        registry = report["registry"]
        self._show_registry(registry, report["latest_cycle"])
        fields = {**training, "record_count": report["record_count"], **registry}
        for key, value in self.training_cards.items():
            value.setText(f"{fields[key]:,}")
        if not self._training:
            self.show_job(training["job"])
        else:
            self._overview_details()
        _fill(
            self.job_table,
            (
                (
                    _time(job["created_at"]),
                    job["resources"]["profile"].capitalize(),
                    job_state(job).capitalize(),
                    job["stage"],
                    f"{job['done']:,} / {job['total']:,}" if job["total"] else "—",
                )
                for job in registry["jobs"]
            ),
        )
        _fill(
            self.improvement_table,
            (
                (
                    row["cycle"],
                    row["result"],
                    percent(row["accuracy"].get("number", {}).get("previous")),
                    row["challenger"],
                    percent(row["accuracy"].get("number", {}).get("updated")),
                    number_text(row["previous_number_log_loss"], 4),
                    number_text(row["candidate_number_log_loss"], 4),
                    _time(row["created_at"]),
                )
                for row in report["improvement_history"]
            ),
        )
        for index, row in enumerate(report["improvement_history"]):
            self.improvement_table.item(index, 1).setToolTip(row["reason"])
        cycle = report["latest_cycle"] or {}
        titles = {model["model_id"]: model["title"] for model in report["models"]}
        cycle_rows = [
            (
                titles.get(model_id, model_id),
                f"{entry['scores']['number']['evaluated']:,} in last cycle",
                *(percent(entry["scores"][target]["accuracy"]) for target in TARGET_TITLES),
                number_text(entry["scores"]["number"]["log_loss"], 4),
                number_text(entry["scores"]["number"]["brier"], 4),
            )
            for model_id, entry in cycle.get("validation", {}).items()
        ]
        family_rows = (
            (
                view["title"],
                f"{view['performance']['evaluated']:,}",
                *(
                    percent(view["performance"]["targets"][target]["accuracy"])
                    for target in TARGET_TITLES
                ),
                number_text(view["performance"]["targets"]["number"]["log_loss"], 4),
                number_text(view["performance"]["targets"]["number"]["brier"], 4),
            )
            for view in report["views"]
        )
        _fill(self.compare_table, [*cycle_rows, *family_rows])
        self._show_optimization(report)
        _fill(
            self.event_table,
            (
                (_time(event["created_at"]), event["event"], event["model"], event["details"])
                for event in report["events"]
            ),
        )
        self.event_table.resizeRowsToContents()
        _fill(
            self.model_table,
            (
                (
                    model["title"],
                    f"{model['training_records']:,} rounds",
                    model["parameters"],
                    number_text(model["training_log_loss"], 4),
                    number_text(model["tuning_log_loss"], 4),
                    ", ".join(f"{key} {value}" for key, value in model["settings"].items()),
                    model["training_dataset_version"][:12],
                )
                for model in reversed(report["models"])
            ),
        )
        _fill(
            self.advice_table,
            ((item["recommendation"], item["reason"]) for item in report["recommendations"]),
        )
        self.advice_table.resizeRowsToContents()
        chosen = self.view_choice.currentData()
        self.view_choice.blockSignals(True)
        self.view_choice.clear()
        for item in report["selector"]:
            title = f"{item['title']} · {item['status']}"
            self.view_choice.addItem(title, item["key"])
            self.view_choice.setItemData(
                self.view_choice.count() - 1,
                title + "  " + item.get("note", ""),
                Qt.ItemDataRole.ToolTipRole,
            )
        self.view_choice.setCurrentIndex(max(self.view_choice.findData(chosen), 0))
        self.view_choice.blockSignals(False)
        self._show_view()
        self._show_health(report.get("health"))
        self.set_busy(self._busy)

    def _show_registry(self, registry: dict, latest: dict | None) -> None:
        resources = registry["resources"]
        self.profile_choice.clear()
        for key, text in resources["profiles"].items():
            self.profile_choice.addItem(text, key)
        self.profile_choice.setCurrentIndex(self.profile_choice.findData(resources["profile"]))
        self.gpu_choice.setChecked(resources["gpu"])
        self.gpu_choice.setToolTip(
            "Use CUDA when a compatible model and device are available."
            if resources["gpu_available"]
            else "CUDA is unavailable. Training will use the CPU."
        )
        for key, spin in self.custom_limits.items():
            spin.setValue(resources[key])
        self.resource_summary.setText(
            f"{resources['threads']} CPU threads · {resources['trials']} trials and "
            f"{resources['seconds']} s per model · "
            + (
                f"{resources['memory_mib']:,} MiB RAM guard"
                if resources["memory_mib"]
                else "RAM guard off"
            )
        )
        waiting = [row for row in registry["models"] if row["status"] != "active"]
        text = (
            f"{registry['training_rounds']:,} rounds can be used for the next training. "
            f"{len(registry['models']) - len(waiting)} of {len(registry['models'])} model types "
            "have enough. Enough rounds only allow a model to be tried; the test on unseen rounds "
            "decides whether it is used."
        )
        details = latest["details"] if latest else {}
        for key, label in (
            ("overfitted_models", "Overfitted in the last cycle, so not chosen"),
            ("failed_models", "Could not be trained"),
        ):
            names = [
                row["title"] for row in registry["models"] if row["name"] in details.get(key, ())
            ]
            if names:
                text += f" {label}: {', '.join(names)}."
        drift = details.get("drift")
        if drift and drift["changed"]:
            text += (
                f" The number shares changed {drift['rounds_since_change']:,} rounds before the "
                "end of the last training data."
            )
        self.registry_text.setText(text)
        _fill(
            self.registry_table,
            (
                (
                    row["title"],
                    row["group"],
                    f"{row['minimum_rounds']:,} rounds" if row["minimum_rounds"] else "—",
                    row["status"].capitalize(),
                    row["note"],
                )
                for row in registry["models"]
            ),
        )

    def _view(self) -> dict | None:
        if self.report:
            key = self.view_choice.currentData()
            return next((v for v in self.report["views"] if v["key"] == key), None)
        return None

    def _show_view(self, *_) -> None:
        view = self._view()
        self._show_recent_evaluations()
        if self.report:
            self._choose_streaks()
        if view is None:
            for table in (
                self.score_table,
                self.history_table,
                self.finding_table,
                self.miss_table,
                self.rolling_table,
                self.calibration_table,
                self.confusion_table,
                self.member_table,
            ):
                table.setRowCount(0)
            self.chart.show_blocks([])
            for key in ("rounds", *TARGET_TITLES):
                value, note = self.cards[key]
                value.setText("0" if key == "rounds" else "—")
                note.setText("No historical simulation results")
            for label in (self.error_text, self.calibration_text, self.member_text):
                label.clear()
            self.reliability_text.setText("No historical simulations for this selection.")
            return
        result, reliability = view["performance"], view["reliability"]
        self.reliability_text.setText(f"{reliability['verdict']}. {reliability['detail']}")
        self.cards["rounds"][0].setText(f"{result['evaluated']:,}")
        self.cards["rounds"][1].setText(view["title"])
        for target, scores in result["targets"].items():
            value, note = self.cards[target]
            value.setText(percent(scores["accuracy"]))
            note.setText(
                f"{scores['correct']:,} right, {scores['incorrect']:,} wrong. "
                f"Chance {percent(scores['chance_rate'])}"
            )
        _fill(
            self.score_table,
            (
                (
                    TARGET_TITLES[target],
                    scores["correct"],
                    scores["incorrect"],
                    percent(scores["accuracy"]),
                    interval_text(scores["interval_95"]),
                    percent(scores["chance_rate"]),
                    number_text(scores["p_value"]),
                    number_text(scores["log_loss"], 4),
                    number_text(scores["chance_log_loss"], 4),
                    number_text(scores["brier"], 4),
                    number_text(scores["chance_brier"], 4),
                )
                for target, scores in result["targets"].items()
            ),
        )
        _fill(
            self.rolling_table,
            (
                (
                    TARGET_TITLES[target],
                    f"{item['window']:,}",
                    item["evaluated"],
                    percent(item["accuracy"]),
                    number_text(item["log_loss"], 4),
                    number_text(item["brier"], 4),
                    ""
                    if item["complete"]
                    else f"Incomplete: {item['evaluated']:,} of {item['window']:,}",
                    item["correct"],
                    item["incorrect"],
                )
                for target, items in result["rolling"].items()
                for item in items
            ),
        )
        self.chart.show_blocks(result["history"])
        _fill(
            self.history_table,
            (
                (
                    block["first_period"],
                    block["last_period"],
                    f"{block['rounds']}{'' if block['complete'] else ' (incomplete)'}",
                    *(percent(block[target]["accuracy"]) for target in TARGET_TITLES),
                    number_text(block["number"]["log_loss"], 4),
                    number_text(block["number"]["chance_log_loss"], 4),
                )
                for block in result["history"]
            ),
        )
        errors = view["errors"]
        self.error_text.setText(
            f"{errors['model']}, latest training cycle. {errors['conclusion']}"
            if errors
            else "The error analysis appears after the next finished training."
        )
        _fill(
            self.finding_table,
            (
                (
                    finding["title"],
                    finding["status"].capitalize(),
                    number_text(finding["adjusted_p_value"]),
                    finding["evidence"],
                )
                for finding in (errors["findings"] if errors else ())
            ),
        )
        self.finding_table.resizeRowsToContents()
        _fill(
            self.miss_table,
            (
                (
                    TARGET_TITLES[target],
                    item["label"],
                    item["came_up"],
                    f"{item['missed']} "
                    f"({percent(item['missed'] / item['came_up'] if item['came_up'] else None)})",
                    item["predicted"],
                )
                for target, items in result["misses"].items()
                for item in items
                if item["came_up"] or item["predicted"]
            ),
        )
        self._show_target()

    def _show_target(self, *_) -> None:
        view = self._view()
        if view is None:
            return
        result, target = view["performance"], self.target_choice.currentData()
        labels = result["confusion"][target]["labels"]
        self.confusion_table.setColumnCount(len(labels) + 1)
        self.confusion_table.setHorizontalHeaderLabels(
            ["Actual", *(f"Said {label}" for label in labels)]
        )
        _fill(
            self.confusion_table,
            (
                (label, *cells)
                for label, cells in zip(
                    labels, result["confusion"][target]["actual_by_predicted"], strict=True
                )
            ),
        )
        calibration = result["calibration"][target]
        self.calibration_text.setText(
            f"Calibration of the predicted label: {calibration['verdict']}."
            + (
                f" Average gap {percent(calibration['error'])}; a perfect model would show "
                f"{percent(calibration['error_if_perfect'])} in this many rounds."
                if calibration["error"] is not None
                else ""
            )
        )
        _fill(
            self.calibration_table,
            (
                (item["rounds"], percent(item["stated"]), percent(item["happened"]))
                for item in calibration["bins"]
            ),
        )
        members = result["membership"]
        self.member_text.setText(
            "Colours overlap: 0 includes red and violet, 5 includes green and violet. Each colour "
            f"is a separate yes/no question. The predicted colour was part of the result in "
            f"{members['predicted_colour_included']:,} of {members['evaluated']:,} rounds."
        )
        _fill(
            self.member_table,
            (
                (
                    colour,
                    item["included"],
                    percent(item["average_probability"]),
                    percent(item["chance_rate"]),
                    number_text(item["brier"], 4),
                    number_text(item["log_loss"], 4),
                    f"{item['confusion']['said_yes_was_yes']} / "
                    f"{item['confusion']['said_yes_was_no']}",
                    f"{item['confusion']['said_no_was_no']} / "
                    f"{item['confusion']['said_no_was_yes']}",
                    item["calibration"]["verdict"],
                )
                for colour, item in members["colours"].items()
            ),
        )


def _verification(result: dict | None) -> str:
    if not result:
        return "—"
    text = f"{result['evaluated']:,} evaluations · {result['waiting']:,} waiting"
    problems = result["problems"]
    return f"{text} · {sum(problems.values()):,} failed checks" if problems else f"{text} · passed"


def _review(review: dict | None) -> str:
    if not review:
        return "None yet · one every 50 verified rounds"
    return (
        f"#{review['checkpoint']} through period {review['last_period']} · {review['conclusion']}"
    )


def _learning(summary: dict | None) -> str:
    errors = (summary or {}).get("error_learning")
    if not errors:
        return "Recorded from the next training cycle"
    return f"Cycle {summary['cycle']} · {errors['conclusion']}"


def _time(value: str) -> str:
    return value[:19].replace("T", " ")

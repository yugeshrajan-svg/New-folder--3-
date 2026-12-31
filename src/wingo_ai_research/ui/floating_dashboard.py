"""Floating monitor for local history, training, and recorded offline simulations."""

from __future__ import annotations

from datetime import UTC, datetime
from hashlib import sha256
from typing import TYPE_CHECKING

from PySide6.QtCore import QByteArray, QSettings, QSize, Qt
from PySide6.QtGui import QActionGroup, QColor
from PySide6.QtWidgets import (
    QBoxLayout,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..learning_report import model_title
from .prediction_cards import ModelCards, PredictionCards
from .preview_details import PANE_TITLES, PreviewDetails, PreviewModeControl
from .round_summary import WARNING, app_icon, estimate_text, result_colours

if TYPE_CHECKING:
    from pathlib import Path

    from ..floating_research import FloatingSnapshot


TARGETS = {"number": "Number", "colour": "Exact colour", "size": "Big/Small"}
DEFAULT_SIZES = {False: QSize(540, 760), True: QSize(420, 760)}
MINIMUM_SIZES = {False: QSize(460, 360), True: QSize(370, 320)}


def _label(text: str = "", style: str = "body") -> QLabel:
    label = QLabel(text)
    label.setObjectName(style)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    return label


def _card(title: str | None = None) -> tuple[QFrame, QVBoxLayout]:
    card = QFrame()
    card.setObjectName("monitorCard")
    layout = QVBoxLayout(card)
    layout.setContentsMargins(16, 13, 16, 13)
    layout.setSpacing(5)
    if title:
        layout.addWidget(_label(title, "monitorSection"))
    return card, layout


def _table(*columns: str) -> QTableWidget:
    table = QTableWidget(0, len(columns))
    table.setHorizontalHeaderLabels(columns)
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
    table.setAlternatingRowColors(True)
    table.setShowGrid(False)
    table.setWordWrap(False)
    table.verticalHeader().setVisible(False)
    table.verticalHeader().setDefaultSectionSize(25)
    table.horizontalHeader().setDefaultAlignment(
        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
    )
    table.horizontalHeader().setResizeContentsPrecision(20)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    table.horizontalHeader().setStretchLastSection(True)
    return table


def _fill(table: QTableWidget, rows, *, collapse: bool = True) -> None:
    rows = tuple(rows)
    if table.rowCount() != len(rows):
        table.setRowCount(len(rows))
    for row_index, row in enumerate(rows):
        for column, value in enumerate(row):
            value = str(value)
            current = table.item(row_index, column)
            if current and current.text() == value:
                continue
            item = QTableWidgetItem(value)
            item.setToolTip(value)
            table.setItem(row_index, column, item)
    if collapse:
        table.setFixedHeight(31 + table.verticalHeader().defaultSectionSize() * len(rows))
        table.setVisible(bool(rows))


def _stamp(value: str | None) -> str:
    if not value:
        return "—"
    return datetime.fromisoformat(value).astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def _percent(value: float | None) -> str:
    return f"{value:.1%}" if value is not None else "—"


def _score(value: float | None) -> str:
    return f"{value:.4f}" if value is not None else "—"


def _verification(result: dict) -> str:
    if not result:
        return "Verification  —"
    text = (
        f"Verification  {result['evaluated']:,} evaluations of all models · "
        f"{result['waiting']:,} waiting"
    )
    problems = sum(result["problems"].values())
    return f"{text} · {problems:,} failed checks" if problems else f"{text} · checks passed"


def _review(review: dict | None) -> str:
    if not review:
        return "Latest error review  none yet · one every 50 verified rounds"
    verdict = (
        "within random variation"
        if review["random_variation"]
        else f"systematic: {'; '.join(review['systematic'])}"
    )
    return (
        f"Latest error review  #{review['checkpoint']} · {review['rounds']:,} rounds through "
        f"{review['last_period']} · {verdict}"
    )


def _result(number, colour, size) -> str:
    return f"{number} · {colour} · {size.title()}" if number is not None else "—"


class FloatingResearchDashboard(QWidget):
    """Display prepared measurements and leave database and training work to the app."""

    def __init__(
        self,
        database_path: Path,
        parent: QWidget | None = None,
        *,
        settings: QSettings | None = None,
    ):
        super().__init__(parent, Qt.WindowType.Window)
        self.setObjectName("floatingResearch")
        self.setWindowIcon(app_icon())
        self.setWindowTitle("WinGo · Floating round monitor")
        # The app passes its settings; without them, like the main window, it remembers nothing.
        self._settings = settings
        workspace = sha256(str(database_path.resolve()).encode()).hexdigest()
        self._group = f"floating-research/{workspace}"
        self._compact = self._setting("compact", False, bool)
        self._advanced = self._setting("advanced", False, bool)
        self._theme = self._setting("theme", "dark", str)
        self._opacity = self._setting("opacity", 100, int)
        self._on_top = self._setting("always-on-top", True, bool)
        self._sizes = {
            compact: self._setting(f"size-{compact}", size, QSize)
            for compact, size in DEFAULT_SIZES.items()
        }
        self._snapshot: FloatingSnapshot | None = None
        self._build()
        self._apply_view()
        self.set_theme(self._theme)
        self.set_transparency(self._opacity)
        self.set_always_on_top(self._on_top)
        self.resize(self._sizes[self._compact])
        geometry = self._setting("geometry", QByteArray(), QByteArray)
        if geometry:
            self.restoreGeometry(geometry)

    def _setting(self, name, default, value_type):
        if self._settings is None:
            return default
        return self._settings.value(f"{self._group}/{name}", default, type=value_type)

    def _write(self, name, value):
        if self._settings is not None:
            self._settings.setValue(f"{self._group}/{name}", value)

    @property
    def compact(self) -> bool:
        return self._compact

    @property
    def theme(self) -> str:
        return self._theme

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(17, 15, 17, 10)
        layout.setSpacing(10)
        header = QHBoxLayout()
        icon = QLabel()
        icon.setPixmap(self.windowIcon().pixmap(28, 28))
        header.addWidget(icon)
        header.addWidget(_label("WinGo", "monitorTitle"), 1)
        self.view_button = QPushButton()
        self.view_button.clicked.connect(lambda: self.set_advanced(not self._advanced))
        header.addWidget(self.view_button)
        header.addWidget(self._window_settings())
        layout.addLayout(header)

        # Keep the next round visible while the history and research details scroll.
        layout.addWidget(self._simple_view())
        self.refresh_error = _label(style="monitorWarning")
        self.refresh_error.hide()
        layout.addWidget(self.refresh_error)

        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        body = QWidget()
        body.setObjectName("monitorBody")
        inside = QVBoxLayout(body)
        inside.setContentsMargins(0, 0, 0, 0)
        inside.setSpacing(10)
        self.history_tabs = QTabWidget()
        self.history_tabs.setObjectName("monitorTabs")
        self.history_tabs.addTab(self._recent_history(), "Last 10 periods")
        self.history_tabs.addTab(self._estimate_results(), "Prediction history")
        self.preview_details = PreviewDetails()
        self.history_tabs.addTab(self.preview_details, "Research Preview")
        self._displayed_preview_mode = False
        inside.addWidget(self.history_tabs)
        self.overview = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.overview.setSpacing(10)
        self.overview.addWidget(self._history_summary(), 1)
        self.overview.addWidget(self._training_summary(), 1)
        self.overview_widget = QWidget()
        self.overview_widget.setLayout(self.overview)
        inside.addWidget(self.overview_widget)

        self.details = QWidget()
        details = QHBoxLayout(self.details)
        details.setContentsMargins(0, 0, 0, 0)
        details.setSpacing(10)
        details.addWidget(self._history_details(), 1)
        details.addWidget(self._research_details(), 1)
        inside.addWidget(self.details)
        inside.addStretch()
        scroll.setWidget(body)
        layout.addWidget(scroll, 1)
        footer = QHBoxLayout()
        self.collection = _label("Data connection  Stopped", "monitorChip")
        footer.addWidget(self.collection, 2)
        self.sync_caption = _label("No sync yet", "monitorMuted")
        self.sync_caption.setWordWrap(False)
        self.sync_caption.setAlignment(Qt.AlignmentFlag.AlignRight)
        footer.addWidget(self.sync_caption, 1)
        layout.addLayout(footer)
        footer_note = _label(WARNING, "monitorMuted")
        footer_note.setToolTip("Period IDs assume consecutive rounds. The game can reset them.")
        layout.addWidget(footer_note)

    def _window_settings(self) -> QToolButton:
        button = QToolButton()
        button.setText("Window")
        button.setToolTip("Window settings")
        button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(button)
        self._pin_action = menu.addAction("Always on top")
        self._pin_action.setCheckable(True)
        self._pin_action.triggered.connect(self.set_always_on_top)
        self._compact_action = menu.addAction("Compact layout")
        self._compact_action.setCheckable(True)
        self._compact_action.triggered.connect(self.set_compact)
        theme = menu.addMenu("Appearance")
        group = QActionGroup(theme)
        self._theme_actions = {}
        for name in ("dark", "light"):
            action = theme.addAction(name.title())
            action.setCheckable(True)
            group.addAction(action)
            action.triggered.connect(lambda _=False, value=name: self.set_theme(value))
            self._theme_actions[name] = action
        opacity = menu.addMenu("Opacity")
        group = QActionGroup(opacity)
        self._opacity_actions = {}
        for value in (100, 90, 80, 70, 60, 50):
            action = opacity.addAction(f"{value}%")
            action.setCheckable(True)
            group.addAction(action)
            action.triggered.connect(lambda _=False, amount=value: self.set_transparency(amount))
            self._opacity_actions[value] = action
        button.setMenu(menu)
        return button

    def _simple_view(self) -> QFrame:
        card, layout = _card()
        card.setObjectName("monitorPrediction")
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(4)
        self.mode_control = PreviewModeControl()
        layout.addWidget(self.mode_control)
        heading = QHBoxLayout()
        heading.addWidget(_label("NEXT PREDICTION", "monitorCaption"), 1)
        self.estimate_state = _label("Waiting", "monitorChip")
        heading.addWidget(self.estimate_state)
        layout.addLayout(heading)
        self.simple_round = _label(style="monitorMuted")
        self.simple_round.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.simple_round)
        self.simple_latest = _label("Waiting for history", "monitorMuted")
        self.prediction_cards = PredictionCards(dark=self._theme != "light")
        self.simple_estimate = self.prediction_cards.values["number"]
        self.prediction_cards.expired.connect(self._estimate_expired)
        # In the "both" view each model's cards sit under that model's name.
        self.first_title = _label(PANE_TITLES["selected_features"], "monitorCaption")
        self.first_title.hide()
        self.second = ModelCards(
            dark=self._theme != "light", style="monitorCaption", status_style="monitorMuted"
        )
        self.second.hide()
        self.simple_model = _label(style="monitorMuted")
        self.simple_status = _label("Waiting for a completed round.")
        self.simple_warning = _label(WARNING, "monitorWarning")
        layout.addWidget(self.first_title)
        layout.addWidget(self.prediction_cards)
        layout.addWidget(self.simple_status)
        layout.addWidget(self.simple_model)
        # Below the first model's status and name, so those read as the first model's.
        layout.addWidget(self.second)
        layout.addWidget(self.simple_warning)
        self.simple_warning.hide()  # The warning is always visible in the window footer.
        layout.addSpacing(4)
        layout.addWidget(self.simple_latest)
        return card

    def _estimate_expired(self) -> None:
        if self._snapshot and self._snapshot.preview_mode:
            self.estimate_state.setText("Expired preview")
            self.simple_status.setText("Estimate expired · awaiting a fresh original result.")
            return
        self.estimate_state.setText("Waiting")
        self.simple_status.setText("Estimate expired. Waiting for a fresh result.")

    def _recent_history(self) -> QFrame:
        card, layout = _card()
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        heading = QHBoxLayout()
        heading.addWidget(_label("Newest first", "monitorSection"), 1)
        self.history_count = _label("0 / 10", "monitorChip")
        self.history_count.setWordWrap(False)
        heading.addWidget(self.history_count)
        layout.addLayout(heading)
        self.history = _table("Period", "Number", "Colour", "Size")
        self.history.setObjectName("recentHistory")
        self.history.setAccessibleName("Last ten completed periods, newest first")
        self.history.verticalHeader().setDefaultSectionSize(25)
        self.history.horizontalHeader().setStretchLastSection(False)
        self.history.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.history.setTextElideMode(Qt.TextElideMode.ElideLeft)
        self.history.hide()
        self.no_history = _label(
            "No completed periods yet. Start collection to see the latest 10 results here.",
            "monitorMuted",
        )
        layout.addWidget(self.history)
        layout.addWidget(self.no_history)
        return card

    def _estimate_results(self) -> QFrame:
        card, layout = _card()
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.simple_summary = _label("Last 10 completed estimates", "monitorSection")
        layout.addWidget(self.simple_summary)
        self.simple_predictions = _table("Round", "Model", "Predicted", "Actual", "Result", "Data")
        self.simple_predictions.setObjectName("simplePredictions")
        header = self.simple_predictions.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.simple_predictions.hide()
        layout.addWidget(self.simple_predictions)
        self.simple_detail = _label("", "monitorMuted")
        self.simple_detail.hide()
        self.simple_predictions.itemSelectionChanged.connect(self._selected_estimate)
        layout.addWidget(self.simple_detail)
        self.simple_no_predictions = _label(
            "No completed estimates yet. Skipped rounds do not count.", "monitorMuted"
        )
        layout.addWidget(self.simple_no_predictions)
        return card

    def _selected_estimate(self) -> None:
        table = self.simple_predictions
        row = table.currentRow()
        if row < 0 or not table.item(row, 5):
            self.simple_detail.hide()
            return
        self.simple_detail.setText(
            f"{table.item(row, 1).text()}  ·  {table.item(row, 5).text()} rounds"
        )
        self.simple_detail.setVisible(table.isColumnHidden(1))

    def _history_summary(self) -> QFrame:
        card, layout = _card()
        layout.addWidget(_label("Historical data", "monitorSection"))

        self.state = _label("Connecting to local database…", "monitorMuted")
        self.latest = _label("Latest completed period  —", "monitorHighlight")
        self.latest_result = _label("Latest recorded result  —")
        self.count = _label("Stored records  —")
        self.new_records = _label("New records this session  0")
        self.last_sync = _label("Last successful synchronization  —", "monitorMuted")
        self.sync_error = _label("Last collection error  —", "monitorMuted")
        for label in (
            self.latest,
            self.latest_result,
            self.count,
            self.new_records,
            self.last_sync,
            self.sync_error,
        ):
            layout.addWidget(label)
        return card

    def _training_summary(self) -> QFrame:
        card, layout = _card("Training monitor")
        self.champion = _label("Champion  —", "monitorHighlight")
        self.model_version = _label("Model version  —", "monitorMuted")
        self.training_status = _label("Training status  —")
        self.model_count = _label("Models  — registered · — available · — eligible")
        self.model_count.setToolTip(
            "Available models have their local dependencies installed. "
            "Eligible models also have enough usable historical data."
        )
        self.last_training = _label("Last training  —", "monitorMuted")
        self.next_trigger = _label("Next retraining  —", "monitorMuted")
        self.health = _label("Health  —", "monitorMuted")
        for label in (
            self.champion,
            self.model_version,
            self.training_status,
            self.model_count,
            self.last_training,
            self.next_trigger,
            self.health,
        ):
            layout.addWidget(label)
        return card

    def _history_details(self) -> QFrame:
        card, layout = _card("Collection details")
        self.gaps = _label("Potential missing periods  —", "monitorMuted")
        self.duplicates = _label("Duplicates rejected this session  0", "monitorMuted")
        self.conflicts = _label("Conflicts detected  —", "monitorMuted")
        self.import_result = _label("Last import  —", "monitorMuted")
        for label in (self.state, self.gaps, self.duplicates, self.conflicts, self.import_result):
            layout.addWidget(label)
        layout.addStretch()
        return card

    def _research_details(self) -> QFrame:
        card, layout = _card("Historical offline evaluation")
        self.accuracy_scope = _label(
            "Champion at the time of each stored simulation", "monitorMuted"
        )
        layout.addWidget(self.accuracy_scope)
        self.accuracy_table = _table(
            "Target", "Accuracy", "Correct", "Incorrect", "Log loss", "Brier"
        )
        self.accuracy_table.setFixedHeight(106)
        # Six columns share the card's width instead of scrolling sideways.
        self.accuracy_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.accuracy_table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.ResizeToContents
        )
        self.accuracy_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.accuracy_table.setToolTip(
            "Lower log loss and Brier score are better. Hover a value for equal chances."
        )
        layout.addWidget(self.accuracy_table)
        self.verification = _label("Verification  —", "monitorMuted")
        self.review = _label("Latest error review  —", "monitorMuted")
        layout.addWidget(self.verification)
        layout.addWidget(self.review)
        layout.addWidget(_label("Probability calibration", "monitorSection"))
        self.calibration_table = _table("Target", "Calibration error", "Assessment")
        self.calibration_table.setFixedHeight(106)
        layout.addWidget(self.calibration_table)
        self.theory = _label("", "monitorMuted")
        layout.addWidget(self.theory)
        self.eligibility = _label("Training eligibility  —", "monitorMuted")
        self.retraining = _label("Automatic retraining  —", "monitorMuted")
        layout.addWidget(self.eligibility)
        layout.addWidget(self.retraining)
        self.output_button = QPushButton("View simulated outputs")
        self.output_button.setEnabled(False)
        self.output_button.clicked.connect(self._show_outputs)
        layout.addWidget(self.output_button, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addStretch()
        return card

    def _display_estimates(self, snapshot: FloatingSnapshot) -> None:
        latest = snapshot.latest_result
        self.simple_latest.setText(
            f"Last collected  {latest.period_id}  ·  Number {latest.number}"
            if latest
            else "Waiting for history"
        )
        view = estimate_text(snapshot)
        self.mode_control.sync(snapshot.preview.get("view", snapshot.preview_mode))
        self.simple_round.setText(f"Period  {view.period}")
        panes = snapshot.preview.get("panes") if snapshot.preview_mode else None
        self.first_title.setVisible(bool(panes))
        self.second.setVisible(bool(panes))
        if panes:
            self.second.display(PANE_TITLES["per_category"], panes["per_category"])
        if snapshot.preview_mode:
            self.prediction_cards.display_payload(
                panes["selected_features"] if panes else snapshot.preview
            )
            self.estimate_state.setText(
                snapshot.preview.get("state", "waiting").title() + " preview"
            )
            self.preview_details.render(snapshot.preview)
        else:
            self.prediction_cards.display_champion(snapshot)
            self.estimate_state.setText(
                "Equal chances" if snapshot.shows_equal_chances
                else "Awaiting result" if view.value != "No estimate" else "Waiting"
            )
        self.history_tabs.setTabVisible(2, snapshot.preview_mode)
        if snapshot.preview_mode != self._displayed_preview_mode:
            self.history_tabs.setCurrentIndex(2 if snapshot.preview_mode else 0)
        self._displayed_preview_mode = snapshot.preview_mode
        self.simple_model.setText(f"Model  {view.model}")
        self.simple_model.setVisible(snapshot.preview_mode or self._advanced)
        self.simple_status.setText(view.status)
        rows = snapshot.estimate_history
        correct = sum(row["predicted_number"] == row["actual_number"] for row in rows)
        self.simple_summary.setText(
            f"Last {len(rows)} estimates  ·  {correct} correct  ·  {len(rows) - correct} wrong"
            if rows
            else "Last 10 completed estimates"
        )
        _fill(
            self.simple_predictions,
            (
                (
                    row["period_id"],
                    model_title(row["model_id"]),
                    row["predicted_number"],
                    row["actual_number"],
                    "Correct" if row["predicted_number"] == row["actual_number"] else "Wrong",
                    row["past_results"],
                )
                for row in rows
            ),
        )
        self.simple_no_predictions.setVisible(not rows)
        for index, row in enumerate(rows):
            correct = row["predicted_number"] == row["actual_number"]
            colour = "green" if correct else "red"
            ink, _ = result_colours(colour, self._theme == "dark")
            self.simple_predictions.item(index, 4).setForeground(QColor(ink))
        self._selected_estimate()

    def _display_history(self, snapshot: FloatingSnapshot) -> None:
        records = snapshot.recent_results[:10]
        _fill(
            self.history,
            (
                (
                    row.period_id,
                    row.number,
                    row.colour.title().replace("+", " + "),
                    row.size.title(),
                )
                for row in records
            ),
        )
        self.history_count.setText(f"{len(records)} / 10")
        self.no_history.setVisible(not records)
        for index, row in enumerate(records):
            ink, _ = result_colours(row.colour, self._theme == "dark")
            for column in (1, 2):
                self.history.item(index, column).setForeground(QColor(ink))
            number = self.history.item(index, 1)
            font = number.font()
            font.setBold(True)
            number.setFont(font)
            number.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

    def display(self, snapshot: FloatingSnapshot) -> None:
        self._snapshot = snapshot
        self.set_refresh_error("")
        self._display_estimates(snapshot)
        latest = snapshot.latest_result
        self.latest.setText(f"Latest completed period  {latest.period_id if latest else '—'}")
        result = _result(latest.number, latest.colour, latest.size) if latest else "—"
        self.latest_result.setText(f"Latest recorded result  {result}")
        self.count.setText(f"Stored records  {snapshot.record_count:,}")
        if snapshot.last_sync:
            stamp = _stamp(snapshot.last_sync)
            local = datetime.fromisoformat(snapshot.last_sync).astimezone()
            self.sync_caption.setText(f"Synced {local:%H:%M:%S}")
            self.sync_caption.setToolTip(stamp)
            self.last_sync.setText(
                f"Last successful synchronization  {stamp} · {snapshot.newly_collected:,} new"
            )
        else:
            self.sync_caption.setText("No sync yet")
            self.sync_caption.setToolTip("")
            self.last_sync.setText("Last successful synchronization  —")
        errors = snapshot.collection_errors
        if errors:
            self.sync_error.setText(f"Last collection error  {errors[0]}")
            self.sync_error.setToolTip("\n".join(errors))
        version = snapshot.model_version if snapshot.model_version is not None else "—"
        champion = (snapshot.champion or "—").removesuffix(f" v{version}")
        self.champion.setText(f"Champion  {champion}")
        self.model_version.setText(f"Model version  {version}")
        status = snapshot.training_status.replace("_", " ").capitalize()
        self.training_status.setText(f"Training status  {status}")
        self.training_status.setToolTip(snapshot.training_detail)
        self.model_count.setText(
            f"Models  {snapshot.registered_models:,} registered · "
            f"{snapshot.available_models:,} available · {snapshot.eligible_models:,} eligible"
        )
        self.last_training.setText(f"Last training  {_stamp(snapshot.last_training)}")
        self.next_trigger.setText(f"Next retraining  {snapshot.next_trigger}")

        self._display_history(snapshot)
        accuracy = []
        calibration = []
        evaluated = snapshot.accuracy.get("number", {}).get("evaluated", 0)
        self.accuracy_scope.setText(
            f"{evaluated:,} evaluated predictions · Champion at the time of each simulation"
        )
        for target, name in TARGETS.items():
            scores = snapshot.accuracy.get(target, {})
            accuracy.append(
                (
                    name,
                    _percent(scores.get("accuracy")),
                    f"{scores.get('correct', 0):,}",
                    f"{scores.get('incorrect', 0):,}",
                    _score(scores.get("log_loss")),
                    _score(scores.get("brier")),
                )
            )
            assessed = snapshot.calibration.get(target, {})
            verdict = assessed.get("verdict") or "No evaluations"
            calibration.append(
                (
                    name,
                    _percent(assessed.get("error")),
                    verdict.capitalize(),
                )
            )
        _fill(self.accuracy_table, accuracy)
        for row, target in enumerate(TARGETS):
            scores = snapshot.accuracy.get(target, {})
            for column, key in ((4, "chance_log_loss"), (5, "chance_brier")):
                item = self.accuracy_table.item(row, column)
                if item is not None:
                    item.setToolTip(f"Equal chances: {_score(scores.get(key))}")
        _fill(self.calibration_table, calibration)
        self.verification.setText(_verification(snapshot.verification))
        self.verification.setToolTip(
            "Each evaluation must predict a stored round its model never trained on, with the "
            "result added after the prediction was saved."
        )
        self.review.setText(_review(snapshot.review))
        self.review.setToolTip(snapshot.review["conclusion"] if snapshot.review else "")
        self.theory.setText(_theory(snapshot.theoretical_chances))
        self.output_button.setEnabled(bool(snapshot.recent_evaluations))

    def show_health(self, health: dict | None) -> None:
        """The app's latest health check; details are in the AI dashboard."""
        if not health:
            return
        self.health.setText(f"Health  {health['status']}")
        notices = [
            f"{notice['level'].capitalize()}: {notice['message']}"
            for notice in health["notifications"]
        ]
        self.health.setToolTip("\n".join(notices) or "No problems found.")

    def set_refresh_error(self, message: str) -> None:
        if message:
            if not (self._snapshot and self._snapshot.preview_mode):
                self.prediction_cards.clear()
            self.estimate_state.setText("Refreshing")
            self.simple_status.setText("Waiting for the database to refresh.")
        self.refresh_error.setText("Showing the last data read from SQLite. Refresh will retry.")
        self.refresh_error.setToolTip(message)
        self.refresh_error.setVisible(bool(message))

    def _show_outputs(self) -> None:
        if not self._snapshot or not self._snapshot.recent_evaluations:
            return
        records = self._snapshot.recent_evaluations
        chances = self._snapshot.theoretical_chances
        dialog = QDialog(self)
        dialog.setObjectName("floatingResearch")
        dialog.setWindowTitle("Recorded offline simulations")
        dialog.setStyleSheet(self.styleSheet())
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.resize(840, 490)
        layout = QVBoxLayout(dialog)
        layout.addWidget(_label("Recorded offline simulations", "monitorTitle"))
        layout.addWidget(
            _label(
                "Experimental model scores describe each stored simulation. "
                "Recorded outcomes show retrospective matches.",
                "monitorMuted",
            )
        )
        table = _table("Period", "Model", "Simulated result", "Recorded outcome")
        _fill(
            table,
            (
                (
                    row["period_id"],
                    row.get("title") or f"{row['model_id']} · v{row['model_version']}",
                    _result(
                        row["predicted_number"], row["predicted_colour"], row["predicted_size"]
                    ),
                    _result(
                        row.get("actual_number"), row.get("actual_colour"), row.get("actual_size")
                    ),
                )
                for row in records
            ),
            collapse=False,
        )
        layout.addWidget(table, 1)
        layout.addWidget(
            _label("Experimental model scores for selected simulation", "monitorSection")
        )
        distributions = [_label(style="monitorMuted") for _ in TARGETS]
        for field in distributions:
            layout.addWidget(field)

        def show_scores(index, *_):
            if index < 0:
                return
            row = records[index]
            for (target, name), field in zip(TARGETS.items(), distributions, strict=True):
                labels = chances[target]
                scores = row[f"{target}_probabilities"]
                values = [
                    f"{label} {_percent(value)}"
                    for label, value in zip(labels, scores, strict=True)
                ]
                field.setText(f"{name}  " + " · ".join(values))

        table.currentCellChanged.connect(show_scores)
        table.setCurrentCell(0, 0)
        close = QPushButton("Close")
        close.clicked.connect(dialog.close)
        layout.addWidget(close, alignment=Qt.AlignmentFlag.AlignRight)
        dialog.open()

    def _apply_view(self) -> None:
        direction = (
            QBoxLayout.Direction.TopToBottom if self._compact else QBoxLayout.Direction.LeftToRight
        )
        self.overview.setDirection(direction)
        self.overview_widget.setVisible(self._advanced)
        self.details.setVisible(self._advanced and not self._compact)
        self.simple_model.setVisible(self._advanced)
        self.simple_latest.setVisible(self._advanced)
        self.view_button.setText("Simple view" if self._advanced else "Advanced view")
        self._compact_action.setChecked(self._compact)
        self.setMinimumSize(MINIMUM_SIZES[self._compact])

    def resizeEvent(self, event):
        super().resizeEvent(event)
        narrow = event.size().width() < 600
        self.history.horizontalHeaderItem(1).setText(
            "No." if event.size().width() < 480 else "Number"
        )
        for column in (1, 5):
            self.simple_predictions.setColumnHidden(column, narrow)
        self.simple_predictions.horizontalHeader().setStretchLastSection(narrow)
        self._selected_estimate()

    def set_advanced(self, advanced: bool) -> None:
        self._advanced = bool(advanced)
        self._write("advanced", self._advanced)
        self._apply_view()

    def set_compact(self, compact: bool) -> None:
        if compact == self._compact:
            return
        self._sizes[self._compact] = (
            self.normalGeometry().size() if self.isMaximized() else self.size()
        )
        self._write(f"size-{self._compact}", self._sizes[self._compact])
        if self.isMaximized():
            self.showNormal()
        self._compact = compact
        self._apply_view()
        self.resize(self._sizes[compact])
        self._write("compact", compact)

    def set_always_on_top(self, enabled: bool) -> None:
        self._on_top = enabled
        self._pin_action.setChecked(enabled)
        flag = Qt.WindowType.WindowStaysOnTopHint
        if bool(self.windowFlags() & flag) != enabled:
            visible = self.isVisible()
            state = self.windowState()
            geometry = self.saveGeometry()
            self.setWindowFlag(flag, enabled)
            self.restoreGeometry(geometry)
            if visible:
                self.setWindowState(state)
                self.show()
        self._write("always-on-top", enabled)

    def set_theme(self, theme: str) -> None:
        self._theme = "light" if theme == "light" else "dark"
        self._theme_actions[self._theme].setChecked(True)
        self.setStyleSheet(_style(self._theme == "dark"))
        self.prediction_cards.set_theme(self._theme == "dark")
        self.second.set_theme(self._theme == "dark")
        if self._snapshot:
            self._display_estimates(self._snapshot)
            self._display_history(self._snapshot)
        self._write("theme", self._theme)

    def set_transparency(self, percent: int) -> None:
        self._opacity = max(50, min(100, percent))
        if self._opacity in self._opacity_actions:
            self._opacity_actions[self._opacity].setChecked(True)
        self.setWindowOpacity(self._opacity / 100)
        self._write("opacity", self._opacity)

    def closeEvent(self, event) -> None:
        self._write("geometry", self.saveGeometry())
        self._write(f"size-{self._compact}", self.normalGeometry().size())
        if self._settings is not None:
            self._settings.sync()
        super().closeEvent(event)


def _theory(chances: dict[str, dict[str, float]]) -> str:
    if not chances:
        return ""
    number, colour, size = (chances[target] for target in TARGETS)
    exact = " · ".join(f"{name} {_percent(value)}" for name, value in colour.items() if value > 0)
    return (
        "Theoretical reference under equal number chances\n"
        f"Each number {_percent(next(iter(number.values())))} · "
        f"Big or Small {_percent(next(iter(size.values())))} each\nExact colour  {exact}"
    )


def _style(dark: bool) -> str:
    if dark:
        bg, card, raised, border = "#0c111b", "#131c2a", "#1b293c", "#2a3a50"
        ink, dim, accent, warning = "#f0f4ff", "#a1b1c8", "#7de0ce", "#ffd081"
        prediction, prediction_border = "#102b30", "#285854"
    else:
        bg, card, raised, border = "#eef2f8", "#ffffff", "#e7edf8", "#ccd6e6"
        ink, dim, accent, warning = "#182640", "#536482", "#087969", "#805016"
        prediction, prediction_border = "#e5f6f0", "#98cabb"
    return f"""
        QWidget#floatingResearch, QWidget#monitorBody, QScrollArea {{
            background: {bg}; color: {ink}; }}
        QWidget#floatingResearch {{
            font-family: 'Segoe UI', 'Helvetica Neue', sans-serif; font-size: 13px; }}
        QFrame#monitorCard {{
            background: {card}; border: 1px solid {border}; border-radius: 12px; }}
        QFrame#monitorPrediction {{ background: {prediction};
            border: 1px solid {prediction_border}; border-radius: 14px; }}
        QLabel {{ background: transparent; color: {ink}; font-size: 13px; }}
        QLabel#monitorTitle {{ font-size: 20px; font-weight: 700; }}
        QLabel#monitorCaption {{ font-size: 11px; font-weight: 700; color: {dim}; }}
        QLabel#monitorSection {{ font-size: 14px; font-weight: 700; }}
        QWidget#recentNumbers {{ background: transparent; }}
        QLabel#monitorHighlight {{ font-size: 16px; font-weight: 700; color: {accent}; }}
        QLabel#monitorChip {{
            color: {accent}; background: {raised}; border-radius: 8px; padding: 4px 8px; }}
        QLabel#monitorMuted {{ color: {dim}; }}
        QLabel#monitorWarning {{ color: {warning}; font-size: 12px; }}
        QPushButton, QToolButton {{ color: {ink}; background: {raised}; border: 1px solid {border};
            border-radius: 7px; padding: 6px 11px; font-weight: 600; }}
        QToolButton {{ padding-right: 18px; }}
        QPushButton:hover, QToolButton:hover, QPushButton:focus, QToolButton:focus {{
            border-color: {accent}; }}
        QPushButton:disabled {{ color: {dim}; }}
        QMenu {{ background: {card}; color: {ink}; border: 1px solid {border}; }}
        QMenu::item {{ padding: 6px 25px; }}
        QMenu::item:selected {{ background: {raised}; }}
        QTableWidget {{ background: {card}; alternate-background-color: {raised}; color: {ink};
            border: 1px solid {border}; border-radius: 5px; selection-background-color: {border};
            selection-color: {ink}; }}
        QTableWidget::item {{ padding: 0 6px; }}
        QHeaderView, QHeaderView::section {{ background: {raised}; color: {dim}; }}
        QHeaderView::section {{ border: none; padding: 4px 6px; font-weight: 600; }}
        QTabWidget#monitorTabs, QTabBar, QStackedWidget {{ background: {bg}; color: {ink}; }}
        QTabWidget#monitorTabs::pane {{ border: none; padding-top: 8px; background: {bg}; }}
        QTabBar::tab {{ background: transparent; color: {dim}; padding: 9px 12px;
            border-bottom: 2px solid {border}; font-weight: 600; }}
        QTabBar::tab:selected {{ color: {accent}; border-bottom-color: {accent}; }}
        QTabBar::tab:hover {{ color: {ink}; background: {raised}; }}
        QScrollBar:vertical {{ width: 10px; padding: 1px; background: {bg}; }}
        QScrollBar:horizontal {{ height: 10px; padding: 1px; background: {bg}; }}
        QScrollBar::handle {{ background: {border}; border-radius: 4px; min-height: 17px; }}
        QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
        QScrollBar::add-page, QScrollBar::sub-page {{ background: {bg}; }}
    """

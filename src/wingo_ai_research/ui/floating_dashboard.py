"""Floating monitor for local history, training, and recorded offline simulations."""

from __future__ import annotations

from datetime import UTC, datetime
from hashlib import sha256
from typing import TYPE_CHECKING

from PySide6.QtCore import QByteArray, QSettings, QSize, Qt
from PySide6.QtGui import QActionGroup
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
    QToolButton,
    QVBoxLayout,
    QWidget,
)

if TYPE_CHECKING:
    from pathlib import Path

    from ..floating_research import FloatingSnapshot


TARGETS = {"number": "Number", "colour": "Exact colour", "size": "Big/Small"}
DEFAULT_SIZES = {False: QSize(1060, 810), True: QSize(456, 505)}
MINIMUM_SIZES = {False: QSize(760, 560), True: QSize(390, 330)}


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
        table.setFixedHeight(31 + 25 * len(rows))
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
        self.setWindowTitle("WinGo · Research monitor")
        # The app passes its settings; without them, like the main window, it remembers nothing.
        self._settings = settings
        workspace = sha256(str(database_path.resolve()).encode()).hexdigest()
        self._group = f"floating-research/{workspace}"
        self._compact = self._setting("compact", False, bool)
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
        header.addWidget(_label("Research monitor", "monitorTitle"), 1)
        self.view_button = QPushButton()
        self.view_button.clicked.connect(lambda: self.set_compact(not self._compact))
        header.addWidget(self.view_button)
        header.addWidget(self._window_settings())
        layout.addLayout(header)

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
        self.overview = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.overview.setSpacing(10)
        self.overview.addWidget(self._history_summary(), 1)
        self.overview.addWidget(self._training_summary(), 1)
        inside.addLayout(self.overview)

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
        layout.addWidget(
            _label("Offline research · Historical accuracy measures past results.", "monitorMuted")
        )

    def _window_settings(self) -> QToolButton:
        button = QToolButton()
        button.setText("Window")
        button.setToolTip("Window settings")
        button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(button)
        self._pin_action = menu.addAction("Always on top")
        self._pin_action.setCheckable(True)
        self._pin_action.triggered.connect(self.set_always_on_top)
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

    def _history_summary(self) -> QFrame:
        card, layout = _card()
        heading = QHBoxLayout()
        heading.addWidget(_label("Historical data", "monitorSection"), 1)
        self.collection = _label("Data connection  Stopped", "monitorChip")
        self.collection.setWordWrap(False)
        heading.addWidget(self.collection)
        layout.addLayout(heading)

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
        card, layout = _card("Last 10 completed results")
        self.history = _table("Period", "Number", "Colour", "Big/Small")
        self.history.setObjectName("recentHistory")
        self.history.hide()
        self.no_history = _label("No completed results imported.", "monitorMuted")
        layout.addWidget(self.history)
        layout.addWidget(self.no_history)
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

    def display(self, snapshot: FloatingSnapshot) -> None:
        self._snapshot = snapshot
        self.set_refresh_error("")
        latest = snapshot.latest_result
        self.latest.setText(f"Latest completed period  {latest.period_id if latest else '—'}")
        result = _result(latest.number, latest.colour, latest.size) if latest else "—"
        self.latest_result.setText(f"Latest recorded result  {result}")
        self.count.setText(f"Stored records  {snapshot.record_count:,}")
        if snapshot.last_sync:
            stamp = _stamp(snapshot.last_sync)
            self.last_sync.setText(
                f"Last successful synchronization  {stamp} · {snapshot.newly_collected:,} new"
            )
        elif self.last_sync.text() != "Last successful synchronization  —":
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

        history = tuple(
            (row.period_id, row.number, row.colour, row.size.title())
            for row in snapshot.recent_results
        )
        _fill(self.history, history)
        self.no_history.setVisible(not history)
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
        self.details.setVisible(not self._compact)
        self.setMinimumSize(MINIMUM_SIZES[self._compact])
        self.view_button.setText("Expand" if self._compact else "Compact")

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
        bg, card, raised, border = "#101827", "#1a2435", "#222f44", "#30415a"
        ink, dim, accent, warning = "#f0f4ff", "#b8c6dc", "#7de0ce", "#ffd081"
    else:
        bg, card, raised, border = "#eef2f8", "#ffffff", "#e7edf8", "#ccd6e6"
        ink, dim, accent, warning = "#182640", "#536482", "#087969", "#805016"
    return f"""
        QWidget#floatingResearch, QWidget#monitorBody, QScrollArea {{
            background: {bg}; color: {ink}; }}
        QWidget#floatingResearch {{
            font-family: 'Segoe UI', 'Helvetica Neue', sans-serif; font-size: 13px; }}
        QFrame#monitorCard {{
            background: {card}; border: 1px solid {border}; border-radius: 12px; }}
        QLabel {{ background: transparent; color: {ink}; font-size: 13px; }}
        QLabel#monitorTitle {{ font-size: 24px; font-weight: 700; }}
        QLabel#monitorSection {{ font-size: 14px; font-weight: 700; }}
        QLabel#monitorHighlight {{ font-size: 16px; font-weight: 700; color: {accent}; }}
        QLabel#monitorChip {{
            color: {accent}; background: {raised}; border-radius: 8px; padding: 4px 8px; }}
        QLabel#monitorMuted {{ color: {dim}; }}
        QLabel#monitorWarning {{ color: {warning}; }}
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
        QScrollBar:vertical {{ width: 10px; padding: 1px; background: {bg}; }}
        QScrollBar:horizontal {{ height: 10px; padding: 1px; background: {bg}; }}
        QScrollBar::handle {{ background: {border}; border-radius: 4px; min-height: 17px; }}
        QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
        QScrollBar::add-page, QScrollBar::sub-page {{ background: {bg}; }}
    """

"""Shared presentation for the recording workspace and its floating monitor."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ..learning_report import model_title
from ..prediction_view import prediction_payload, waiting_reason
from ..round_estimates import next_period
from .prediction_cards import ModelCards, PredictionCards
from .preview_details import PANE_TITLES, PreviewModeControl

if TYPE_CHECKING:
    from ..domain import ResultRecord
    from ..floating_research import FloatingSnapshot


WARNING = "Research estimate only—not guaranteed."
COLOURS = {
    "green": ("#66e2b2", "#143e38", "#096748", "#d5f5e9"),
    "red": ("#ff939d", "#462533", "#a2273b", "#ffe1e5"),
    "violet": ("#c6acff", "#352e55", "#66419a", "#ece3ff"),
}


def result_colours(colour: str, dark: bool = True) -> tuple[str, str]:
    palette = COLOURS["violet" if "+" in colour else colour]
    return palette[:2] if dark else palette[2:]


def app_icon() -> QIcon:
    """The same small signal mark appears in the header and window switcher."""
    image = QPixmap(64, 64)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#54dec4"))
    painter.drawRoundedRect(0, 0, 64, 64, 17, 17)
    painter.setBrush(QColor("#092d32"))
    for x, height in ((13, 18), (27, 36), (41, 26)):
        painter.drawRoundedRect(x, (64 - height) // 2, 10, height, 5, 5)
    painter.end()
    return QIcon(image)


def label(text: str, style: str) -> QLabel:
    field = QLabel(text)
    field.setTextFormat(Qt.TextFormat.PlainText)
    field.setObjectName(style)
    field.setWordWrap(True)
    return field


@dataclass(frozen=True)
class EstimateText:
    value: str
    period: str
    model: str
    status: str


def estimate_text(snapshot: FloatingSnapshot) -> EstimateText:
    if snapshot.preview_mode:
        preview = snapshot.preview
        number = preview.get("number")
        return EstimateText(
            str(number) if number is not None else "Waiting",
            preview.get("period_id") or "—",
            f"{preview.get('title', 'Research Preview')} · Unvalidated Research Preview",
            preview.get("reason", "Waiting for a fresh original result."),
        )
    latest = snapshot.latest_result
    target = next_period(latest.period_id) if latest else None
    current = snapshot.current_estimate
    if snapshot.shows_equal_chances:
        return EstimateText(
            "Equal chances",
            target or "—",
            snapshot.champion,
            f"{snapshot.champion} gives every number the same chance. "
            "Colour and size show the corresponding probabilities under standard game rules.",
        )
    if prediction_payload(latest.period_id if latest else None, current)["state"] == "ready":
        return EstimateText(
            str(current["predicted_number"]),
            current["period_id"],
            f"{model_title(current['model_id'])}  ·  {current['past_results']} rounds",
            "Waiting for the matching result.",
        )
    return EstimateText(
        "No estimate",
        target or "—",
        f"{snapshot.champion or '—'}  ·  {snapshot.consecutive:,} consecutive rounds",
        waiting_reason(snapshot),
    )


class RecentNumbers(QWidget):
    """Newest first, with the exact period and both labels available on hover."""

    def __init__(self):
        super().__init__()
        self.setObjectName("recentNumbers")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.cells = []
        for _ in range(10):
            item = QLabel("–")
            item.setAlignment(Qt.AlignmentFlag.AlignCenter)
            item.setFixedHeight(30)
            item.setMinimumWidth(17)
            layout.addWidget(item, 1)
            self.cells.append(item)
        self._last = None
        self.display(())

    def display(self, records: tuple[ResultRecord, ...], dark: bool = True) -> None:
        records = tuple(records[:10])
        if self._last == (records, dark):
            return
        self._last = (records, dark)
        for index, cell in enumerate(self.cells):
            if index < len(records):
                row = records[index]
                ink, background = result_colours(row.colour, dark)
                text = str(row.number)
                tip = f"{row.period_id}  ·  {row.number}  ·  {row.colour}  ·  {row.size.title()}"
            else:
                ink, background = ("#8293aa", "#233046") if dark else ("#536482", "#e7edf8")
                text, tip = "–", "No recorded result"
            cell.setText(text)
            cell.setToolTip(tip)
            cell.setAccessibleName(tip)
            cell.setStyleSheet(
                f"color: {ink}; background: {background}; border-radius: 6px;"
                "font-size: 15px; font-weight: 700;"
            )


class RoundSummary(QWidget):
    def __init__(self):
        super().__init__()
        self._latest = None
        self._records: tuple[ResultRecord, ...] = ()
        self._dark = True
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.mode_control = PreviewModeControl()
        layout.addWidget(self.mode_control)
        # In the "both" view each model's cards sit under that model's name.
        self.first_title = label(PANE_TITLES["selected_features"], "eyebrow")
        self.first_title.hide()
        layout.addWidget(self.first_title)
        self.predictions = PredictionCards()
        self.predictions.expired.connect(self.clear_estimate)
        layout.addWidget(self.predictions)
        self.estimate = self.predictions.values["number"]
        self.explanation = label("Reading saved rounds…", "muted")
        layout.addWidget(self.explanation)
        # Below the first model's status line, so that line reads as the first model's.
        self.second = ModelCards(style="eyebrow", status_style="muted")
        self.second.hide()
        layout.addWidget(self.second)
        self.context = QWidget()
        context = QHBoxLayout(self.context)
        context.setContentsMargins(0, 0, 0, 0)
        context.setSpacing(8)
        layout.addWidget(self.context)

        def card(title: str, weight: int, style: str = "card") -> QVBoxLayout:
            frame = QFrame()
            frame.setObjectName(style)
            box = QVBoxLayout(frame)
            box.setContentsMargins(12, 8, 12, 8)
            box.setSpacing(4)
            box.addWidget(label(title, "eyebrow"))
            context.addWidget(frame, weight)
            return box

        result = card("LATEST RESULT", 9)
        number = QHBoxLayout()
        self.number = label("—", "resultDetail")
        self.labels = label("Waiting for history", "resultDetail")
        number.addWidget(self.number)
        number.addSpacing(6)
        number.addWidget(self.labels, 1)
        result.addLayout(number, 1)
        self.period = label("Period  —", "muted")
        self.period.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        result.addWidget(self.period)

        recent = card("RECENT ROUNDS   /   NEWEST FIRST", 12)
        self.numbers = RecentNumbers()
        recent.addWidget(self.numbers, 1)
        self.sync = label("No collection yet", "muted")
        recent.addWidget(self.sync)

    def show_history(self, records, last_sync) -> None:
        latest = records[0].period_id if records else None
        if latest != self._latest:
            self._latest = latest
            self.predictions.clear(latest)
        self._records = tuple(records)
        self.numbers.display(records, self._dark)
        if records:
            row = records[0]
            self.number.setText(str(row.number))
            self.number.setStyleSheet(f"color: {result_colours(row.colour, self._dark)[0]};")
            self.labels.setText(f"{row.size.title()}  ·  {row.colour.title().replace('+', ' + ')}")
            self.period.setText(f"Period  {row.period_id}")
        else:
            self.number.setText("—")
            self.labels.setText("Waiting for history")
            self.period.setText("Period  —")
        if last_sync:
            local = datetime.fromisoformat(last_sync["synchronized_at"]).astimezone()
            self.sync.setText(f"Last sync  {local:%d %b, %H:%M:%S}  ·  Local time")
        else:
            self.sync.setText("No collection yet")

    def show_estimate(self, snapshot: FloatingSnapshot) -> None:
        view = estimate_text(snapshot)
        self._latest = snapshot.latest_result.period_id if snapshot.latest_result else None
        self.mode_control.sync(snapshot.preview.get("view", snapshot.preview_mode))
        self.context.setVisible(not snapshot.preview_mode)
        panes = snapshot.preview.get("panes") if snapshot.preview_mode else None
        self.first_title.setVisible(bool(panes))
        self.second.setVisible(bool(panes))
        if panes:
            self.second.display(PANE_TITLES["per_category"], panes["per_category"])
        if snapshot.preview_mode:
            self.predictions.display_payload(
                panes["selected_features"] if panes else snapshot.preview
            )
            self.explanation.setText(f"{view.model} · {view.status}")
            return
        self.predictions.display_champion(snapshot)
        self.explanation.setText(
            "Colour and size follow the number estimate."
            if view.value != "No estimate" and not snapshot.shows_equal_chances
            else view.status
        )
        self.estimate.setToolTip(f"Period {view.period}\n{view.model}\n{WARNING}")
        self.explanation.setToolTip(self.estimate.toolTip())

    def set_theme(self, dark: bool) -> None:
        self._dark = dark
        self.predictions.set_theme(dark)
        self.second.set_theme(dark)
        self.numbers.display(self._records, dark)
        if self._records:
            self.number.setStyleSheet(f"color: {result_colours(self._records[0].colour, dark)[0]};")

    def clear_estimate(self):
        if self.mode_control.choice.currentIndex() > 0 and self.predictions._payload is not None:
            self.explanation.setText(
                "Research Preview · Last stored estimate shown during delayed refresh or expiry."
            )
            return
        self.predictions.clear()
        self.explanation.setText("Waiting for updated history.")
        self.estimate.setToolTip("")
        self.explanation.setToolTip("")

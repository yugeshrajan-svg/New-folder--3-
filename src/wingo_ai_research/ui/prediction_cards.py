"""Compact prediction cards shared by the workspace and floating dashboard."""

from datetime import UTC, datetime

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from ..prediction_view import prediction_payload

_KEEP_PERIOD = object()


class PeriodLabel(QLabel):
    def __init__(self):
        super().__init__()
        self._period = "—"
        self.setObjectName("predictionPeriod")
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

    def set_period(self, period):
        self._period = period or "—"
        self.setToolTip(f"Upcoming period {self._period}")
        self.setAccessibleName(self.toolTip())
        self._fit()

    def _fit(self):
        self.setText(
            self.fontMetrics().elidedText(
                self._period, Qt.TextElideMode.ElideLeft, max(0, self.width())
            )
        )

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()


class PredictionCards(QWidget):
    expired = Signal()

    def __init__(self, *, dark=True):
        super().__init__()
        self.setObjectName("predictionCards")
        self.values = {}
        self.periods = {}
        self.probabilities = {}
        self.models = {}
        self._payload = None
        self._latest = None
        self._estimate = None
        self._ready = False
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        for target, title in (("colour", "COLOUR"), ("size", "SIZE"), ("number", "NUMBER")):
            card = QFrame()
            card.setObjectName("predictionCard")
            card.setMinimumWidth(0)
            box = QVBoxLayout(card)
            box.setContentsMargins(12, 12, 12, 12)
            box.setSpacing(5)
            heading = QLabel(title)
            heading.setObjectName("predictionHeading")
            box.addWidget(heading)
            value = QLabel("No estimate")
            value.setObjectName("predictionValue")
            value.setTextFormat(Qt.TextFormat.PlainText)
            value.setWordWrap(True)
            value.setMinimumWidth(0)
            value.setMinimumHeight(48)
            value.setAccessibleName(f"Next predicted {target}")
            box.addWidget(value, 1)
            model = QLabel()
            model.setObjectName("predictionCaption")
            model.setTextFormat(Qt.TextFormat.PlainText)
            model.setWordWrap(True)
            model.hide()
            box.addWidget(model)
            self.models[target] = model
            probability = QLabel()
            probability.setObjectName("predictionCaption")
            probability.setWordWrap(True)
            probability.hide()
            box.addWidget(probability)
            self.probabilities[target] = probability
            caption = QLabel("Upcoming period")
            caption.setObjectName("predictionCaption")
            caption.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            box.addWidget(caption)
            period = PeriodLabel()
            box.addWidget(period)
            self.values[target] = value
            self.periods[target] = period
            layout.addWidget(card, 1)
        self.set_theme(dark)
        self.clear()
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self._check_expiry)
        self._timer.start()

    def display(self, latest, estimate):
        self._payload = None
        self._latest, self._estimate = latest, estimate
        self._render()

    def display_payload(self, payload):
        self._payload = payload
        self._render()

    def display_champion(self, snapshot):
        latest = snapshot.latest_result
        estimate = None if snapshot.shows_equal_chances else snapshot.current_estimate
        self.display(latest.period_id if latest else None, estimate)
        if not snapshot.shows_equal_chances:
            return
        chances = snapshot.theoretical_chances
        for target, field in self.values.items():
            if target == "number":
                text = f"0–9 · {chances[target]['0']:.0%} each"
            else:
                text = " · ".join(
                    f"{label.title().replace('+', ' + ')} {share:.0%}"
                    for label, share in chances[target].items() if share > 0
                )
            field.setText(text)
            field.setToolTip("Equal Chances baseline under the standard game rules.")

    def clear(self, latest=_KEEP_PERIOD):
        self.display(self._latest if latest is _KEEP_PERIOD else latest, None)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        for field in self.values.values():
            field.setProperty("compact", event.size().width() < 480)
            field.style().unpolish(field)
            field.style().polish(field)

    def _check_expiry(self):
        if self._payload is not None:
            expiry = self._payload.get("expires_at")
            if (
                self._payload.get("state") == "ready"
                and expiry
                and datetime.fromisoformat(expiry) <= datetime.now(UTC)
            ):
                self._payload = {**self._payload, "state": "expired"}
                self.expired.emit()
            self._render()
            return
        if self._ready and prediction_payload(self._latest, self._estimate)["state"] != "ready":
            self.clear()
            self.expired.emit()

    def _render(self):
        view = (
            self._payload
            if self._payload is not None
            else prediction_payload(self._latest, self._estimate)
        )
        self._ready = view["state"] == "ready" and view.get("number") is not None
        for target, field in self.values.items():
            value = view[target]
            text = (
                "No estimate"
                if view["state"] == "expired"
                else str(value).title().replace("+", " + ")
                if value is not None
                else ("Waiting" if self._payload is not None else "No estimate")
            )
            field.setText(text)
            field.setToolTip(
                "Unvalidated model probability; not verified accuracy."
                if self._payload is not None
                else "Colour and size follow the number estimate under standard 0–9 rules."
            )
            field.setProperty("ready", self._ready)
            field.setProperty("tone", view["colour"] if target == "colour" else target)
            field.style().unpolish(field)
            field.style().polish(field)
            self.periods[target].set_period(view["period_id"])
            name = view.get("models", {}).get(target)
            record = view.get("track", {}).get(target, {})
            # A model with no per-card name (v4) still shows its own track record.
            self.models[target].setVisible(bool(name) or bool(record.get("evaluated")))
            lines = [name] if name else []
            if record.get("evaluated"):
                lost, won = record["longest_loss"] or 0, record["longest_win"] or 0
                lines += [
                    f"Right {record['accuracy']:.1%} · guessing {record['chance']:.0%}",
                    f"Lost in a row: {record['current_loss']} now, {lost} worst",
                    f"Won in a row: {record['current_win']} now, {won} best",
                ]
            self.models[target].setText("\n".join(lines))
            score = view.get("probabilities", {}).get(target)
            self.probabilities[target].setVisible(self._payload is not None)
            self.probabilities[target].setText(
                (
                    "Estimated p: "
                    + view.get("probability_text", {}).get(target, f"{score:.2%}")
                    + (" · tied" if view.get("tied", {}).get(target) else "")
                )
                if score is not None
                else "Estimated p: —"
            )

    def set_theme(self, dark):
        bg, border, ink, muted = (
            ("#142436", "#2b4259", "#edf6ff", "#a5b8ce")
            if dark
            else ("#ffffff", "#cbd9e7", "#172b43", "#536981")
        )
        green, red, violet = (
            ("#75e7bd", "#ffa0ac", "#c8afff") if dark else ("#08704e", "#ae263f", "#7044a5")
        )
        self.setStyleSheet(f"""
            QWidget#predictionCards {{ background: transparent; }}
            QFrame#predictionCard {{ background: {bg}; border: 1px solid {border};
                border-radius: 12px; }}
            QLabel {{ background: transparent; color: {ink}; }}
            QLabel#predictionHeading {{ font-size: 11px; font-weight: 700; color: {muted}; }}
            QLabel#predictionCaption, QLabel#predictionPeriod {{ font-size: 11px; color: {muted}; }}
            QLabel#predictionValue {{ font-size: 15px; font-weight: 600; color: {muted}; }}
            QLabel#predictionValue[ready="true"] {{ font-size: 26px; color: {green}; }}
            QLabel#predictionValue[compact="true"] {{ font-size: 13px; }}
            QLabel#predictionValue[compact="true"][ready="true"] {{ font-size: 20px; }}
            QLabel#predictionValue[tone="red"] {{ color: {red}; }}
            QLabel#predictionValue[tone="violet"],
            QLabel#predictionValue[tone="red+violet"],
            QLabel#predictionValue[tone="green+violet"] {{ color: {violet}; }}
        """)


class ModelCards(QWidget):
    """Another model's three cards under that model's name, with its own state and reason."""

    def __init__(self, *, dark=True, style="predictionHeading", status_style="predictionCaption"):
        super().__init__()
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(4)
        self.title = QLabel()
        self.title.setObjectName(style)
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        box.addWidget(self.title)
        self.cards = PredictionCards(dark=dark)
        self.cards.expired.connect(
            lambda: self.status.setText("Expired preview · awaiting a fresh original result.")
        )
        box.addWidget(self.cards)
        self.status = QLabel()
        self.status.setObjectName(status_style)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        box.addWidget(self.status)

    def display(self, title, payload):
        self.title.setText(title)
        self.cards.display_payload(payload)
        self.status.setText(
            f"{payload.get('state', 'waiting').title()} preview · "
            + payload.get("reason", "Waiting for a fresh original result.")
        )

    def set_theme(self, dark):
        self.cards.set_theme(dark)

"""Mode selection and transparent prospective result reporting."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..method_comparison import METHODS

VIEWS = (
    ("champion", "Validated champion"),
    ("selected_features", "Research Preview · Selected Features v4"),
    ("per_category", "Bayesian + number model · one model per category"),
    ("both", "Both research models · v4 + Bayesian"),
)
PANE_TITLES = {"selected_features": "Selected Features v4", "per_category": "Bayesian + number"}
TARGETS = (("colour", "Exact colour"), ("size", "Big/Small"), ("number", "Number"))


def display(value):
    return "—" if value is None else str(value).title().replace("+", " + ")


def share(value):
    return "—" if value is None else f"{value:.1%}"


class PreviewModeControl(QWidget):
    requested = Signal(str)

    def __init__(self):
        super().__init__()
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        row.addWidget(QLabel("Display mode"))
        self.choice = QComboBox()
        self.choice.setAccessibleName("Prediction display mode")
        self.choice.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.choice.setMinimumContentsLength(12)
        self.choice.addItems([title for _, title in VIEWS])
        self.choice.currentIndexChanged.connect(
            lambda index: self.requested.emit(VIEWS[index][0])
        )
        row.addWidget(self.choice, 1)
        box.addLayout(row)
        self.notice = QLabel()
        self.notice.setWordWrap(True)
        self.notice.setTextFormat(Qt.TextFormat.PlainText)
        box.addWidget(self.notice)
        self.sync(False)

    def sync(self, view):
        """Accept a view name, or a plain on/off for the original two modes."""
        if isinstance(view, bool):
            view = "selected_features" if view else "champion"
        enabled = view != "champion"
        self.choice.blockSignals(True)
        self.choice.setCurrentIndex([key for key, _ in VIEWS].index(view))
        self.choice.blockSignals(False)
        self.notice.setText(
            "Unvalidated research estimates · estimated probabilities are not verified accuracy."
            if enabled
            else "Champion selection and statistical validation remain active."
        )
        self.notice.setStyleSheet(
            "color: #e9b96d; font-size: 11px;" if enabled else "color: #91a8c3; font-size: 11px;"
        )


def table(headers, height):
    widget = QTableWidget(0, len(headers))
    widget.setHorizontalHeaderLabels(headers)
    widget.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    widget.setAlternatingRowColors(True)
    widget.setShowGrid(False)
    widget.verticalHeader().hide()
    widget.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    widget.setMinimumHeight(height)
    return widget


def fill(widget, rows):
    widget.setRowCount(len(rows))
    for i, row in enumerate(rows):
        for j, value in enumerate(row):
            text = str(value)
            item = widget.item(i, j)
            if item and item.text() == text:
                continue
            item = QTableWidgetItem(text)
            item.setToolTip(text)
            widget.setItem(i, j, item)


class ModelDetails(QWidget):
    """One model's last result, track record, streaks and recent predictions."""

    def __init__(self):
        super().__init__()
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        self.title = QLabel("Selected Features v4 · Research Preview (unvalidated)")
        self.title.setWordWrap(True)
        box.addWidget(self.title)
        self.issued = QLabel()
        box.addWidget(self.issued)
        self.last = QLabel("Last resolved prediction · none yet")
        box.addWidget(self.last)
        self.last_table = table(["Category", "Predicted", "Actual", "Status"], 112)
        self.last_table.setMaximumHeight(125)
        box.addWidget(self.last_table)
        box.addWidget(QLabel("Live track record · right so far beside the best constant guess"))
        self.track = table(
            ["Category", "Right", "Guessing", "Rounds", "Longest win", "Win streak now"], 112
        )
        self.track.setMaximumHeight(125)
        box.addWidget(self.track)
        self.compared = QLabel()
        box.addWidget(self.compared)
        self.comparison = table(
            ["Method", "Category", "Right", "Guessing", "Rounds", "Worst loss run", "Verdict"], 280
        )
        self.comparison.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.ResizeToContents
        )
        box.addWidget(self.comparison)
        box.addWidget(QLabel("Wrong streaks · completed nonzero runs; current shown separately"))
        self.streaks = table(["Category", "Min", "Max", "Average", "Current"], 112)
        self.streaks.setMaximumHeight(125)
        self.streaks.setToolTip(
            "Min/max/average use completed nonzero wrong streaks for this model and source. "
            "Unobserved gaps break streaks. Current is the trailing run of resolved predictions."
        )
        box.addWidget(self.streaks)
        box.addWidget(QLabel("Last 10 issued predictions · pending and expired rows stay visible"))
        self.history = table(["Period", "Colour", "Big/Small", "Number"], 220)
        self.history.verticalHeader().setDefaultSectionSize(64)
        box.addWidget(self.history, 1)
        self.empty = QLabel("No prospective preview history yet. Offline simulations are excluded.")
        self.empty.setWordWrap(True)
        box.addWidget(self.empty)
        for label in self.findChildren(QLabel):
            label.setWordWrap(True)

    def _render_comparison(self, comparison):
        counted, needed = (comparison or {}).get("counted", 0), (comparison or {}).get("needed")
        self.compared.setText(
            "Side-by-side test on the same new rounds · "
            + (f"{counted:,} of {needed:,} counted" if needed else "not started")
            + " · the verdict comes at the end"
        )
        fill(
            self.comparison,
            [
                (
                    title,
                    category,
                    share(row["accuracy"]),
                    share(row["chance"]),
                    display(row["rounds"]),
                    display(row["longest_loss"] if row["rounds"] else None),
                    row["verdict"],
                )
                for key, category in TARGETS[:2]
                for method, title in METHODS
                for row in [comparison["targets"][key][method]]
            ]
            if comparison
            else [],
        )

    def render(self, payload, *, show_comparison=True):
        self.compared.setVisible(show_comparison)
        self.comparison.setVisible(show_comparison)
        self.title.setText(
            f"{payload.get('title', 'Research Preview')} · Research Preview (unvalidated)"
        )
        track = payload.get("track", {})
        fill(
            self.track,
            [
                (
                    title,
                    share(track.get(key, {}).get("accuracy")),
                    share(track.get(key, {}).get("chance")),
                    display(track.get(key, {}).get("evaluated")),
                    display(track.get(key, {}).get("longest_win")),
                    display(track.get(key, {}).get("current_win")),
                )
                for key, title in TARGETS
            ],
        )
        self._render_comparison(payload.get("comparison"))
        rows = payload.get("results", [])
        if rows:
            newest = rows[0]
            self.issued.setText(
                f"Last issued prediction · {newest['period_id']} · "
                f"{display(newest['colour'])} · {display(newest['size'])} · "
                f"Number {display(newest['number'])}"
            )
        else:
            self.issued.setText("Last issued prediction · none yet")
        last = payload.get("last_result")
        self.last.setText(
            "Last resolved prediction · " + (last["period_id"] if last else "none yet")
        )
        fill(
            self.last_table,
            [
                (
                    title,
                    display(last[key]) if last else "—",
                    display(last["actual"][key]) if last else "—",
                    last["status"][key] if last else "—",
                )
                for key, title in TARGETS
            ],
        )
        metrics = payload.get("wrong_streaks", {})
        fill(
            self.streaks,
            [
                (
                    title,
                    display(metrics.get(key, {}).get("minimum")),
                    display(metrics.get(key, {}).get("maximum")),
                    (
                        f"{metrics[key]['average']:.2f}"
                        if metrics.get(key, {}).get("average") is not None
                        else "—"
                    ),
                    display(metrics.get(key, {}).get("current")),
                )
                for key, title in TARGETS
            ],
        )
        fill(
            self.history,
            [
                (
                    row["period_id"],
                    *(
                        f"{display(row[key])} → {display(row['actual'][key])}\n{row['status'][key]}"
                        f" · p {row.get('probability_text', {}).get(key, '—')}"
                        for key, _ in TARGETS
                    ),
                )
                for row in rows
            ],
        )
        self.empty.setVisible(not rows)
        self.history.resizeRowsToContents()


class PreviewDetails(QScrollArea):
    """The details page: one model, or both models one under the other in "both"."""

    def __init__(self):
        super().__init__()
        self.setWidgetResizable(True)
        body = QWidget()
        body.setObjectName("monitorBody")
        self.setWidget(body)
        self.page_layout = QVBoxLayout(body)
        self.page_layout.setContentsMargins(8, 8, 8, 8)
        self.page_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.details = ModelDetails()
        self.page_layout.addWidget(self.details)
        self.second = ModelDetails()
        self.second.hide()
        self.page_layout.addWidget(self.second)

    # The page's own widgets moved into ModelDetails; keep the old names pointing at the first.
    title = property(lambda self: self.details.title)
    issued = property(lambda self: self.details.issued)
    last = property(lambda self: self.details.last)
    last_table = property(lambda self: self.details.last_table)
    track = property(lambda self: self.details.track)
    compared = property(lambda self: self.details.compared)
    comparison = property(lambda self: self.details.comparison)
    streaks = property(lambda self: self.details.streaks)
    history = property(lambda self: self.details.history)
    empty = property(lambda self: self.details.empty)

    def render(self, payload):
        panes = payload.get("panes")
        if panes:
            self.details.render(panes["selected_features"])
            # The method comparison is the same for both models: show it once.
            self.second.render(panes["per_category"], show_comparison=False)
        else:
            self.details.render(payload)
        self.second.setVisible(bool(panes))

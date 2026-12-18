"""Pattern Analysis tab: displays a finished report and never computes one itself."""

from __future__ import annotations

from PySide6.QtCore import QSize
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..pattern_report import number_text, sequence_text
from .main_window import _fill, _label, _table

_ORDER_FAMILIES = ("shape", "repeat", "mirror", "streak")


def _percent(value: float | None) -> str:
    return "—" if value is None else f"{value:.1%}"


def _range(values, text) -> str:
    return "—" if values is None else f"{text(values[0])} to {text(values[1])}"


class PatternTab(QWidget):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.report: dict | None = None
        self.sequence = None
        self._busy = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 8, 0, 0)

        controls = QHBoxLayout()
        self.order_choice = QComboBox()
        self.order_choice.addItem("Order by period ID (event times unverified)", "period")
        self.order_choice.addItem("Order by event time", "event")
        # The longest label may shorten in a narrow window, so the selectors beside it fit.
        self.order_choice.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.order_choice.setMinimumContentsLength(16)
        self.order_choice.setToolTip("Order by period ID (event times unverified)")
        self.analyze_button = QPushButton("Analyze patterns")
        self.analyze_button.setObjectName("primary")
        self.export_button = QPushButton("Export CSV and report")
        self.window_choice = QComboBox()
        # Filled after an analysis; a fixed width would cut "Latest 50" down to "Latest 5".
        self.window_choice.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.window_choice.setMinimumContentsLength(len("All history"))
        self.field_choice = QComboBox()
        for text, name in (
            ("Number", "number"),
            ("Colour (exact)", "colour"),
            ("Big/Small", "size"),
        ):
            self.field_choice.addItem(text, name)
        controls.addWidget(self.order_choice, 1)
        controls.addWidget(self.analyze_button)
        controls.addWidget(self.export_button)
        controls.addWidget(_label("Window"))
        controls.addWidget(self.window_choice)
        controls.addWidget(_label("Field"))
        controls.addWidget(self.field_choice)
        layout.addLayout(controls)

        self.window_status = _label("Run an analysis to see window results.", "windowStatus")
        self.stale_notice = _label("", "staleNotice")
        self.stale_notice.hide()
        layout.addWidget(self.window_status)
        layout.addWidget(self.stale_notice)

        self.views = QTabWidget()
        self._build_frequencies()
        self._build_patterns()
        self._build_transitions()
        self._build_statistics()
        self._build_tests()
        self.views.setMinimumHeight(220)  # results stay readable at the smallest window
        layout.addWidget(self.views, 1)
        self.disclaimer = _label(
            "Historical patterns are research hypotheses, not verified prediction rules.", "muted"
        )
        layout.addWidget(self.disclaimer)

        self.window_choice.currentIndexChanged.connect(self._render)
        self.field_choice.currentIndexChanged.connect(self._render)
        self.memory_choice.currentIndexChanged.connect(self._render)
        self.set_busy(False)

    def minimumSizeHint(self) -> QSize:
        """Keep stacked tables from making the window taller on every other tab."""
        return QSize(super().minimumSizeHint().width(), 0)

    def _page(self, title: str) -> QVBoxLayout:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)
        self.views.addTab(page, title)
        return layout

    def _build_frequencies(self):
        layout = self._page("Hot/cold && frequencies")
        self.hot_cold = _label("")
        layout.addWidget(self.hot_cold)
        tables = QHBoxLayout()
        self.number_table = _table(["Number", "Count", "Share"])
        self.colour_table = _table(["Colour", "Count", "Share"])
        self.size_table = _table(["Big/Small", "Count", "Share"])
        for table in (self.number_table, self.colour_table, self.size_table):
            tables.addWidget(table)
        layout.addLayout(tables, 1)

    def _build_patterns(self):
        layout = self._page("Patterns && streaks")
        self.streak_text = _label("")
        layout.addWidget(self.streak_text)
        tables = QHBoxLayout()
        self.pattern_table = _table(
            ["Pattern", "This window", "All history", "Chance average", "Result (all history)"]
        )
        self.repeat_table = _table(["Repeated sequence", "Seen", "Expected"])
        self.dragon_table = _table(["Dragon", "Length", "From", "To"])
        tables.addWidget(self.pattern_table, 4)
        side = QVBoxLayout()
        self.dragon_table.setMinimumHeight(60)
        side.addWidget(self.dragon_table, 2)
        self.repeat_table.setMinimumHeight(60)
        side.addWidget(self.repeat_table, 3)
        tables.addLayout(side, 3)
        layout.addLayout(tables, 1)

    def _build_transitions(self):
        layout = self._page("Markov transitions")
        row = QHBoxLayout()
        self.memory_choice = QComboBox()
        self.memory_choice.addItem("After the last result (first order)", "first_order")
        self.memory_choice.addItem("After the last two results (second order)", "second_order")
        self.memory_text = _label("")
        row.addWidget(self.memory_choice)
        row.addWidget(self.memory_text, 1)
        layout.addLayout(row)
        self.matrix_table = _table(["Previous", "Seen", "Support"])
        layout.addWidget(self.matrix_table, 1)

    def _build_statistics(self):
        layout = self._page("Bayesian, entropy && drift")
        self.statistics_text = _label("")
        layout.addWidget(self.statistics_text)
        tables = QHBoxLayout()
        self.bayes_table = _table(["Label", "Estimated share", "95% interval", "Reference"])
        self.lag_table = _table(["Rounds later", "Pairs", "Link", "Chance 95%"])
        self.drift_table = _table(["Comparison", "Share difference", "Result"])
        side = QVBoxLayout()
        self.bayes_table.setMinimumHeight(60)
        side.addWidget(self.bayes_table)
        self.lag_table.setMinimumHeight(60)
        side.addWidget(self.lag_table)
        tables.addLayout(side, 3)
        tables.addWidget(self.drift_table, 4)
        layout.addLayout(tables, 1)

    def _build_tests(self):
        layout = self._page("Chance tests")
        self.test_text = _label("")
        layout.addWidget(self.test_text)
        self.test_table = _table(
            ["Field", "Pattern", "Observed", "Chance average", "Chance 95%", "Adjusted p", "Result"]
        )
        layout.addWidget(self.test_table, 1)

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.analyze_button.setEnabled(not busy)
        self.order_choice.setEnabled(not busy)
        self.export_button.setEnabled(not busy and self.report is not None)

    def history_changed(self, stored_records: int) -> None:
        stale = self.report is not None and self.report["record_count"] != stored_records
        if stale:
            self.stale_notice.setText(
                f"OUT OF DATE · this analysis used {self.report['record_count']:,} records and "
                f"{stored_records:,} are stored now. Run Analyze patterns again."
            )
        self.stale_notice.setVisible(stale)

    def show_result(self, result) -> None:
        self.report, self.sequence = result
        selected = self.window_choice.currentData() or "all"
        self.window_choice.blockSignals(True)
        self.window_choice.clear()
        for key in self.report["windows"]:
            self.window_choice.addItem("All history" if key == "all" else f"Latest {key}", key)
        self.window_choice.setCurrentIndex(self.window_choice.findData(selected))
        self.window_choice.blockSignals(False)
        self.stale_notice.hide()
        self.disclaimer.setText(self.report["interpretation"])
        self._render_tests()
        self._render()

    def _render(self, *_) -> None:
        if self.report is None:
            return
        window = self.report["windows"][self.window_choice.currentData()]
        field = self.field_choice.currentData()
        status = window["status"]
        self.window_status.setText(status["label"])
        self.window_status.setProperty("warning", not status["complete"] or status["breaks"] > 0)
        # A changed property only restyles the label after it is polished again.
        self.window_status.style().unpolish(self.window_status)
        self.window_status.style().polish(self.window_status)
        self._render_frequencies(window)
        self._render_patterns(window, field)
        self._render_transitions(field)
        self._render_statistics(window, field)

    def _render_frequencies(self, window: dict) -> None:
        hot = window["hot_cold"]
        if hot["hot_numbers"]:
            self.hot_cold.setText(
                f"Hot: {', '.join(map(str, hot['hot_numbers']))} ({hot['hot_count']} times)  ·  "
                f"Cold: {', '.join(map(str, hot['cold_numbers']))} ({hot['cold_count']} times)  ·  "
                "past counts for this window, not a forecast"
            )
        else:
            self.hot_cold.setText("No records in this window.")
        for field, table in (
            ("number", self.number_table),
            ("colour", self.colour_table),
            ("size", self.size_table),
        ):
            _fill(
                table,
                (
                    (label, value["count"], _percent(value["proportion"]))
                    for label, value in window["frequencies"][field].items()
                ),
            )

    def _render_patterns(self, window: dict, field: str) -> None:
        counts = window["order_patterns"][field]
        in_window = [
            *counts["shapes"].values(),
            *counts["block_repeats"].values(),
            *counts["mirrors"].values(),
            counts["longest_streak"],
        ]
        tests = [
            item
            for item in self.report["hypotheses"]
            if item["field"] == field and item["family"] in _ORDER_FAMILIES
        ]
        _fill(
            self.pattern_table,
            (
                (
                    item["name"].removesuffix(" count"),
                    value,
                    number_text(item["observed"]),
                    number_text(item["expected_by_chance"], 1),
                    item["verdict"],
                )
                for item, value in zip(tests, in_window, strict=True)
            ),
        )
        _fill(
            self.repeat_table,
            (
                (
                    sequence_text(row["values"]),
                    row["count"],
                    number_text(row["expected_if_independent"], 1),
                )
                for table in self.report["repeating_sequences"][field]["by_width"].values()
                for row in table["sequences"]
            ),
        )
        streaks = self.report["dragon_streaks"][field]
        _fill(
            self.dragon_table,
            (
                (run["value"], run["length"], run["start_period"], run["end_period"])
                for run in streaks["dragons"]
            ),
        )
        current = streaks["current"]
        self.streak_text.setText(
            f"Dragon streaks: {len(streaks['dragons'])} of length {streaks['min_length']} or more "
            f"in all history  ·  longest {streaks['longest']}  ·  latest streak "
            f"{current['value']} x{current['length']}. Patterns never cross a missing period."
            if current
            else "No recorded streaks."
        )

    def _render_transitions(self, field: str) -> None:
        markov = self.report["markov"][field]
        chain = markov[self.memory_choice.currentData()]
        self.matrix_table.setColumnCount(3 + len(chain["labels"]))
        self.matrix_table.setHorizontalHeaderLabels(
            ["Previous", "Seen", "Support", *(f"Next {label}" for label in chain["labels"])]
        )
        _fill(
            self.matrix_table,
            (
                (
                    sequence_text(row["context"]),
                    row["support"],
                    row["support_label"],
                    *(_percent(value) for value in row["proportions"].values()),
                )
                for row in chain["rows"]
            ),
        )
        self.memory_text.setText(
            f"All history, {chain['transitions']:,} transitions inside unbroken segments. "
            f"Memory check: {markov['memory']['evidence'] or 'not enough data'}. "
            f"'Low support' means fewer than {chain['minimum_support']} examples."
        )

    def _render_statistics(self, window: dict, field: str) -> None:
        bayes = self.report["bayesian"][field]
        _fill(
            self.bayes_table,
            (
                (
                    label,
                    _percent(row["posterior_mean"]),
                    _range(row["interval_95"], _percent),
                    _percent(row["reference"]),
                )
                for label, row in bayes["labels"].items()
            ),
        )
        _fill(
            self.lag_table,
            (
                (
                    row["lag"],
                    row["pairs"],
                    number_text(row["value"], 2),
                    _range(row["chance_range_95"], lambda value: number_text(value, 2)),
                )
                for row in self.report["autocorrelation"][field]["lags"]
            ),
        )
        tests = {item["id"]: item for item in self.report["hypotheses"]}
        drift = self.report["drift"][field]
        rows = [
            (
                f"Latest {row['window']} vs earlier",
                _percent(row["share_difference"]),
                row["reason"] or tests[f"{field}:drift:latest_{row['window']}"]["verdict"],
            )
            for row in drift["windows"]
        ]
        change = drift["change_point"]
        rows.append(
            (
                f"Strongest change, at {change['first_period_after']}"
                if change
                else "Strongest change",
                "—",
                tests[f"{field}:drift:change_point"]["verdict"],
            )
        )
        _fill(self.drift_table, rows)
        entropy = window["entropy"][field]
        self.statistics_text.setText(
            f"Entropy in this window: {number_text(entropy['entropy_bits'])} of "
            f"{number_text(entropy['maximum_bits'])} bits (reference "
            f"{number_text(entropy['reference_entropy_bits'])})  ·  Bayesian check, all history: "
            f"{bayes['evidence'] or 'no comparison available'}. Tables below use all history."
        )

    def _render_tests(self) -> None:
        totals = self.report["hypothesis_summary"]
        self.test_text.setText(
            f"{totals['tested']} patterns tested against "
            f"{self.report['settings']['random_reorderings']:,} random reorderings  ·  "
            f"{totals['unusual']} unusual after adjusting for the number of tests  ·  "
            f"{totals['not_enough_data']} without enough data"
        )
        ranked = sorted(
            self.report["hypotheses"],
            key=lambda item: (item["p_value"] is None, item["p_value"] or 0.0),
        )
        _fill(
            self.test_table,
            (
                (
                    "big/small" if item["field"] == "size" else item["field"],
                    item["name"],
                    number_text(item["observed"], 2),
                    number_text(item["expected_by_chance"], 2),
                    _range(item["chance_range_95"], lambda value: number_text(value, 2)),
                    number_text(item["holm_adjusted_p_value"]),
                    item["verdict"],
                )
                for item in ranked
            ),
        )

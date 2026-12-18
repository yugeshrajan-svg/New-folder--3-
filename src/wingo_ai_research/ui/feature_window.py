"""Feature research window: shows prepared results and never computes any itself."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..feature_engine import CONTEXT_LEVELS
from ..feature_report import interval_text, percent, screen_text, streak_summary
from ..pattern_report import number_text
from .main_window import _fill, _label, _table


class FeatureWindow(QDialog):
    opened = Signal()

    def __init__(self, parent: QWidget):
        super().__init__(parent, Qt.WindowType.Window)
        self.setWindowTitle("WinGo · Feature research")
        self.resize(1080, 720)
        self.report: dict | None = None
        self.reorderings: int | None = None
        self._busy = False
        self._stale = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(12)

        controls = QHBoxLayout()
        controls.addWidget(_label("Training set to check"))
        self.level_choice = QComboBox()
        for level in CONTEXT_LEVELS:
            self.level_choice.addItem(f"Rows with {level} past results", level)
        self.level_choice.setCurrentIndex(CONTEXT_LEVELS.index(10))
        controls.addWidget(self.level_choice)
        controls.addStretch()
        self.refresh_button = QPushButton("Refresh features")
        self.verify_button = QPushButton("Check against chance")
        self.verify_button.setObjectName("primary")
        self.export_button = QPushButton("Export CSV and report")
        for button in (self.refresh_button, self.verify_button, self.export_button):
            controls.addWidget(button)
        layout.addLayout(controls)

        self.status = _label("Loading…", "windowStatus")
        layout.addWidget(self.status)
        self.stale_notice = _label("", "staleNotice")
        self.stale_notice.hide()
        layout.addWidget(self.stale_notice)

        self.views = QTabWidget()
        self._build_sets()
        self._build_colour()
        self._build_links()
        self._build_tests()
        self._build_log()
        layout.addWidget(self.views, 1)
        self.disclaimer = _label(
            "Features and links describe past records. They are research hypotheses, "
            "not verified prediction rules.",
            "muted",
        )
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

    def _build_sets(self) -> None:
        layout = self._page("Training sets && features")
        self.set_table = _table(["Past results", "Rows", "Features", "Note"])
        self.group_table = _table(["Feature group", "Features", "Content"])
        layout.addWidget(self.set_table, 1)
        layout.addWidget(self.group_table, 1)

    def _build_colour(self) -> None:
        layout = self._page("Colour streaks")
        self.colour_text = _label("")
        layout.addWidget(self.colour_text)
        self.streak_table = _table(["Definition", "Longest streak", "Latest streak"])
        self.run_table = _table(["Definition", "Colour", "Length", "From", "To"])
        layout.addWidget(self.streak_table, 2)
        self.run_text = _label("")
        layout.addWidget(self.run_text)
        layout.addWidget(self.run_table, 3)

    def _build_links(self) -> None:
        layout = self._page("Features vs next result")
        self.screen_text = _label(
            "Run “Check against chance” to compare every feature with the next result."
        )
        layout.addWidget(self.screen_text)
        self.link_table = _table(
            ["Feature", "Next result", "Correlation", "p", "Adjusted p", "Result"]
        )
        layout.addWidget(self.link_table, 1)

    def _build_tests(self) -> None:
        layout = self._page("Tests && intervals")
        self.test_text = _label("Run “Check against chance” to fill these tables.")
        layout.addWidget(self.test_text)
        self.test_table = _table(["From", "Field", "Test", "p", "Adjusted p", "Result"])
        self.interval_table = _table(
            ["Field", "Label", "Count", "Share", "95% interval", "All labels together", "Expected"]
        )
        layout.addWidget(self.test_table, 2)
        layout.addWidget(self.interval_table, 3)

    def _build_log(self) -> None:
        layout = self._page("Update log")
        self.log_table = _table(
            [
                "Finished (UTC)",
                "Cause",
                "Status",
                "New",
                "Recalculated",
                "Duplicates rejected",
                "Details",
            ]
        )
        layout.addWidget(self.log_table, 1)

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        for widget in (self.refresh_button, self.verify_button, self.level_choice):
            widget.setEnabled(not busy)
        self.export_button.setEnabled(not busy and self.report is not None and not self._stale)

    def show_overview(self, view: dict) -> None:
        last = view["update_log"][0] if view["update_log"] else None
        self.status.setText(
            f"{view['features']['total']} features for each of {view['record_count']:,} records"
            + "  ·  "
            + ("up to date" if view["up_to_date"] else "OUT OF DATE, refresh features")
            + (f"  ·  last update: {last['message']}" if last else "")
        )
        self.status.setProperty("warning", not view["up_to_date"])
        # A changed property only restyles the label after it is polished again.
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)
        _fill(
            self.set_table,
            (
                (item["past_results"], item["rows"], item["features"], item["note"])
                for item in view["training_sets"]
            ),
        )
        _fill(
            self.group_table,
            (
                (item["group"].replace("_", " ").capitalize(), item["count"], item["description"])
                for item in view["features"]["groups"]
            ),
        )
        streaks = view["colour_streaks"]
        self.colour_text.setText(
            f"{streaks['definition']} Number 0 includes red and violet; number 5 includes green "
            "and violet. No streak crosses a missing period."
        )
        _fill(self.streak_table, streak_summary(streaks))
        runs = [
            *(("Exact colour", run) for run in streaks["exact"]["streaks"]),
            *(
                (f"Includes {member}", run)
                for member, value in streaks["membership"].items()
                for run in value["streaks"]
            ),
        ]
        self.run_text.setText(
            f"{len(runs):,} streaks of {streaks['min_length']} or more"
            + (", first 500 shown:" if len(runs) > 500 else ":" if runs else ".")
        )
        _fill(
            self.run_table,
            (
                (name, run["value"], run["length"], run["start_period"], run["end_period"])
                for name, run in runs[:500]
            ),
        )
        _fill(
            self.log_table,
            (
                (
                    entry["finished_at"].replace("T", " ").removesuffix("+00:00"),
                    entry["trigger"],
                    entry["status"],
                    entry["new_rows"],
                    entry["recalculated_rows"],
                    entry["duplicates"],
                    entry["message"],
                )
                for entry in view["update_log"]
            ),
        )
        self._stale = (
            self.report is not None
            and self.report["history_fingerprint"] != view["history_fingerprint"]
        )
        if self._stale:
            self.stale_notice.setText(
                f"The checks used {self.report['record_count']:,} records and "
                f"{view['record_count']:,} are stored now. Run “Check against chance” again."
            )
        self.stale_notice.setVisible(self._stale)
        self.set_busy(self._busy)

    def show_report(self, report: dict) -> None:
        self.report = report
        self.show_overview(report)
        verification = report["verification"]
        screen = verification["feature_screen"]
        self.screen_text.setText(screen_text(screen))
        _fill(
            self.link_table,
            (
                (
                    f"{item['feature']}{' = ' + item['label'] if item['label'] else ''}",
                    item["outcome"],
                    f"{item['correlation']:+.3f}",
                    number_text(item["p_value"]),
                    number_text(item["adjusted_p_value"]),
                    item["verdict"],
                )
                for item in screen["pairs"][:25]
            ),
        )
        baseline = "  ·  ".join(
            f"{'Big/Small' if item['target'] == 'size' else item['target']} "
            f"{percent(item['accuracy'])} (chance {percent(item['chance_rate'])})"
            for item in verification["random_baseline"]["targets"]
        )
        self.test_text.setText(
            f"Random guesses on the same rounds: {baseline}. "
            f"{verification['summary']['false_alarm_rule']}"
        )
        _fill(
            self.test_table,
            (
                (
                    item["source"],
                    "Big/Small" if item["field"] == "size" else item["field"],
                    item["name"],
                    number_text(item["p_value"]),
                    number_text(item["adjusted_p_value"]),
                    item["verdict"],
                )
                for item in verification["standard_tests"]
            ),
        )
        _fill(
            self.interval_table,
            (
                (
                    item["field"].replace("_", " ").replace("size", "Big/Small"),
                    item["label"],
                    item["count"],
                    percent(item["share"]),
                    interval_text(item["interval_95"]),
                    interval_text(item["simultaneous_95"]),
                    percent(item["reference"])
                    + (" (outside)" if item["reference_inside"] is False else ""),
                )
                for item in verification["confidence_intervals"]
            ),
        )

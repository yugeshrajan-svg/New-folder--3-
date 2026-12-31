import numpy as np
from pattern_helpers import history

from wingo_ai_research.pattern_report import EXPORT_FILES
from wingo_ai_research.ui.main_window import MainWindow


def window_with(qtbot, tmp_path, numbers, periods=None):
    window = MainWindow(tmp_path / "ui.sqlite3")
    qtbot.addWidget(window)
    idle(qtbot, window)
    if numbers:
        window.repository.import_records(history(numbers, periods=periods), source_name="test")
        window.refresh()
        idle(qtbot, window)
    return window


def idle(qtbot, window):
    qtbot.waitUntil(lambda: not window._busy, timeout=30_000)


def sample():
    numbers = np.random.default_rng(8).integers(0, 10, 60).tolist()
    return numbers, [*range(1, 31), *range(41, 71)]


def cells(table, column):
    return [table.item(row, column).text() for row in range(table.rowCount())]


def test_pattern_tab_is_added_without_removing_existing_tabs(qtbot, tmp_path):
    window = window_with(qtbot, tmp_path, [])
    titles = [window.tabs.tabText(index) for index in range(window.tabs.count())]
    assert titles[-1] == "Pattern Analysis"
    assert "Historical analysis" in titles
    assert len(titles) == 12
    assert not window.patterns.export_button.isEnabled()


def test_window_selector_relabels_incomplete_and_gapped_windows(qtbot, tmp_path):
    window = window_with(qtbot, tmp_path, *sample())
    window.analyze_patterns()
    idle(qtbot, window)
    tab = window.patterns
    choices = [tab.window_choice.itemData(index) for index in range(tab.window_choice.count())]
    assert choices == ["5", "10", "20", "50", "100", "500", "all"]

    tab.window_choice.setCurrentIndex(choices.index("20"))
    assert "Complete · 20 of 20 records · no missing periods" in tab.window_status.text()
    assert tab.window_status.property("warning") is False
    assert sum(map(int, cells(tab.number_table, 1))) == 20

    tab.window_choice.setCurrentIndex(choices.index("50"))
    assert "SPANS 10 MISSING PERIODS" in tab.window_status.text()
    assert tab.window_status.property("warning") is True

    tab.window_choice.setCurrentIndex(choices.index("500"))
    assert "INCOMPLETE · 60 of 500 records" in tab.window_status.text()
    assert tab.window_status.property("warning") is True
    assert sum(map(int, cells(tab.size_table, 1))) == 60


def test_field_and_memory_selectors_drive_every_view(qtbot, tmp_path):
    window = window_with(qtbot, tmp_path, *sample())
    window.analyze_patterns()
    idle(qtbot, window)
    tab = window.patterns
    tab.field_choice.setCurrentIndex(tab.field_choice.findData("size"))
    assert cells(tab.pattern_table, 0)[:4] == ["ABAB", "AABB", "ABB", "ABBB"]
    assert tab.matrix_table.rowCount() == 2
    tab.memory_choice.setCurrentIndex(tab.memory_choice.findData("second_order"))
    assert tab.matrix_table.rowCount() == 4
    assert cells(tab.matrix_table, 0)[1] == "small > big"
    assert tab.bayes_table.rowCount() == 2
    assert tab.lag_table.rowCount() == 10
    assert tab.drift_table.rowCount() == 7
    assert tab.test_table.rowCount() == len(tab.report["hypotheses"])
    assert "not verified prediction rules" in tab.disclaimer.text()


def test_export_writes_the_analysis_on_screen(qtbot, tmp_path):
    window = window_with(qtbot, tmp_path, *sample())
    window.analyze_patterns()
    idle(qtbot, window)
    window.export_patterns(tmp_path / "exports")
    idle(qtbot, window)
    folder = next((tmp_path / "exports").iterdir())
    assert {path.name for path in folder.iterdir()} == set(EXPORT_FILES)
    assert str(folder) in window.notice.text()


def test_new_records_mark_the_analysis_out_of_date(qtbot, tmp_path):
    window = window_with(qtbot, tmp_path, *sample())
    window.analyze_patterns()
    idle(qtbot, window)
    assert window.patterns.stale_notice.isHidden()
    window.refresh()
    idle(qtbot, window)
    assert window.patterns.stale_notice.isHidden()
    window.repository.import_records(history([3], periods=[71]), source_name="more")
    window.refresh()
    idle(qtbot, window)
    assert not window.patterns.stale_notice.isHidden()
    assert "60" in window.patterns.stale_notice.text()
    window.analyze_patterns()
    idle(qtbot, window)
    assert window.patterns.stale_notice.isHidden()


def test_empty_history_and_busy_state(qtbot, tmp_path):
    window = window_with(qtbot, tmp_path, [])
    window.analyze_patterns()
    assert not window.patterns.analyze_button.isEnabled()
    assert not window.patterns.export_button.isEnabled()
    idle(qtbot, window)
    assert window.patterns.analyze_button.isEnabled()
    assert "All history · 0 records" in window.patterns.window_status.text()
    assert "Phase 3 has not started" not in window.notice.text()


def test_import_area_gives_way_only_while_pattern_analysis_is_open(qtbot, tmp_path):
    window = window_with(qtbot, tmp_path, *sample())
    assert not window.workspace.isHidden()
    window.tabs.setCurrentWidget(window.patterns)
    assert window.workspace.isHidden()
    for index in range(window.tabs.count() - 1):
        window.tabs.setCurrentIndex(index)
        assert not window.workspace.isHidden()


def test_window_selector_is_wide_enough_for_every_choice(qtbot, tmp_path):
    window = window_with(qtbot, tmp_path, *sample())
    window.show()
    window.tabs.setCurrentWidget(window.patterns)
    window.analyze_patterns()
    idle(qtbot, window)
    choice = window.patterns.window_choice
    qtbot.waitUntil(lambda: choice.width() >= choice.sizeHint().width(), timeout=5_000)
    widest = max(
        choice.fontMetrics().horizontalAdvance(choice.itemText(index))
        for index in range(choice.count())
    )
    assert choice.width() > widest + 20


def test_pattern_tab_never_forces_a_taller_window(qtbot, tmp_path):
    window = window_with(qtbot, tmp_path, [])
    others = [window.tabs.widget(index) for index in range(window.tabs.count() - 1)]
    tallest = max(page.minimumSizeHint().height() for page in others)
    assert window.patterns.minimumSizeHint().height() <= tallest

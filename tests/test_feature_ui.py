import numpy as np
from pattern_helpers import history

from wingo_ai_research.csv_import import parse_csv
from wingo_ai_research.feature_store import FeatureStore, store_path
from wingo_ai_research.ui.main_window import MainWindow

NUMBERS = np.random.default_rng(8).integers(0, 10, 60).tolist()
PERIODS = [*range(1, 31), *range(41, 71)]


def idle(qtbot, window):
    qtbot.waitUntil(lambda: not window._busy, timeout=60_000)


def window_with(qtbot, tmp_path, numbers=(), periods=None):
    window = MainWindow(tmp_path / "ui.sqlite3")
    qtbot.addWidget(window)
    idle(qtbot, window)
    if numbers:
        window.repository.import_records(
            history(numbers, periods=periods, source="test"), source_name="test"
        )
        window.refresh()
        idle(qtbot, window)
    return window


def opened(qtbot, window):
    window.features_button.click()
    idle(qtbot, window)
    return window.features


def cells(table, column):
    return [table.item(row, column).text() for row in range(table.rowCount())]


def choose(tab, level):
    tab.level_choice.setCurrentIndex(tab.level_choice.findData(level))


def test_import_updates_features_and_says_so(qtbot, tmp_path):
    window = window_with(qtbot, tmp_path)
    path = tmp_path / "rows.csv"
    path.write_text(
        "period_id,number,colour,size,timestamp\n"
        "1,0,red+violet,small,2026-01-01T00:00:00Z\n"
        "2,5,green+violet,big,2026-01-01T00:01:00Z\n",
        encoding="utf-8",
    )
    window._source_name = path.name
    window._show_validation(parse_csv(path))
    window.commit()
    idle(qtbot, window)
    assert "Inserted 2" in window.notice.text()
    assert "Features updated: 2 new" in window.notice.text()
    log = FeatureStore(window.repository).log()
    assert [(entry["trigger"], entry["new_rows"]) for entry in log] == [("import", 2)]


def test_opening_the_app_catches_up_on_missed_records(qtbot, tmp_path):
    window = window_with(qtbot, tmp_path, NUMBERS, PERIODS)
    log = FeatureStore(window.repository).log()
    assert [(entry["trigger"], entry["new_rows"]) for entry in log] == [("app refresh", 60)]
    window.refresh()
    idle(qtbot, window)
    assert len(FeatureStore(window.repository).log()) == 1


def test_feature_failure_never_blocks_the_history(qtbot, tmp_path):
    window = window_with(qtbot, tmp_path)
    store_path(window.repository.path).write_bytes(b"not a database" * 100)
    window.repository.import_records(history([1, 2, 3]), source_name="test")
    window.refresh()
    idle(qtbot, window)
    assert window.record_count.text() == "3"
    assert window.history.rowCount() == 3
    assert "Features need attention" in window.notice.text()


def test_feature_window_shows_counts_streaks_and_log(qtbot, tmp_path):
    window = window_with(qtbot, tmp_path, NUMBERS, PERIODS)
    tab = opened(qtbot, window)
    assert tab.isVisible()
    assert "618 features" in tab.status.text()
    assert "60 records" in tab.status.text()
    assert cells(tab.set_table, 0) == ["5", "10", "20", "50", "100", "500"]
    assert cells(tab.set_table, 1) == ["50", "40", "20", "0", "0", "0"]
    assert sum(map(int, cells(tab.group_table, 1))) == 618
    assert cells(tab.streak_table, 0) == [
        "Exact colour (identical label)",
        "Includes red",
        "Includes green",
        "Includes violet",
    ]
    assert cells(tab.log_table, 1) == ["app refresh"]
    assert not tab.export_button.isEnabled()
    assert "not verified prediction rules" in tab.disclaimer.text()


def test_opening_while_the_app_is_busy_still_loads(qtbot, tmp_path):
    window = window_with(qtbot, tmp_path, NUMBERS, PERIODS)
    window.refresh()
    assert window._busy
    window.show_features()
    qtbot.waitUntil(lambda: "618 features" in window.features.status.text(), timeout=30_000)


def test_damaged_feature_file_is_explained_in_the_window(qtbot, tmp_path, monkeypatch):
    shown = []
    monkeypatch.setattr(
        "wingo_ai_research.ui.main_window.QMessageBox.warning", lambda *args: shown.append(args[-1])
    )
    window = window_with(qtbot, tmp_path, NUMBERS, PERIODS)
    store_path(window.repository.path).write_bytes(b"not a database" * 100)
    tab = opened(qtbot, window)
    assert "not a database" in tab.status.text()
    assert len(shown) == 1
    window.refresh()
    idle(qtbot, window)
    assert "Features need attention" in tab.status.text()
    assert len(shown) == 1  # background refreshes never interrupt with a dialog


def test_checks_and_export(qtbot, tmp_path):
    window = window_with(qtbot, tmp_path, NUMBERS, PERIODS)
    tab = opened(qtbot, window)
    choose(tab, 5)
    tab.reorderings = 19
    tab.verify_button.click()
    assert not tab.verify_button.isEnabled()
    idle(qtbot, window)
    assert tab.report["verification"]["settings"]["level"] == 5
    assert "50 rows" in tab.screen_text.text()
    assert tab.test_table.rowCount() == 3 + 9  # Phase 2 tests, then Phase 3A independence tests
    assert tab.interval_table.rowCount() == 20
    assert tab.link_table.rowCount() == 25
    assert tab.export_button.isEnabled()
    window.export_features(tmp_path / "out")
    idle(qtbot, window)
    folder = next((tmp_path / "out").iterdir())
    assert (folder / "training_5_past_results_features.csv").is_file()
    assert str(folder) in tab.status.text()


def test_new_records_mark_the_checks_out_of_date(qtbot, tmp_path):
    window = window_with(qtbot, tmp_path, NUMBERS, PERIODS)
    tab = opened(qtbot, window)
    tab.reorderings = 19
    tab.verify_button.click()
    idle(qtbot, window)
    assert tab.stale_notice.isHidden()
    window.repository.import_records(history([3], periods=[71], source="test"), source_name="test")
    window.refresh()
    idle(qtbot, window)
    assert not tab.stale_notice.isHidden()
    assert "61 records" in tab.status.text()
    assert not tab.export_button.isEnabled()
    assert cells(tab.log_table, 3)[0] == "1"


def test_manual_refresh_is_logged(qtbot, tmp_path):
    window = window_with(qtbot, tmp_path, NUMBERS, PERIODS)
    tab = opened(qtbot, window)
    tab.refresh_button.click()
    idle(qtbot, window)
    assert cells(tab.log_table, 1) == ["manual", "app refresh"]
    assert cells(tab.log_table, 2)[0] == "unchanged"


def test_level_without_rows_explains_itself(qtbot, tmp_path):
    window = window_with(qtbot, tmp_path, NUMBERS, PERIODS)
    tab = opened(qtbot, window)
    choose(tab, 500)
    tab.verify_button.click()
    idle(qtbot, window)
    assert "not run" in tab.screen_text.text()
    assert tab.link_table.rowCount() == 0


def test_empty_history(qtbot, tmp_path):
    window = window_with(qtbot, tmp_path)
    tab = opened(qtbot, window)
    assert "0 records" in tab.status.text()
    assert tab.log_table.rowCount() == 0
    assert not store_path(window.repository.path).exists()


def test_existing_tabs_are_unchanged(qtbot, tmp_path):
    window = window_with(qtbot, tmp_path)
    assert window.tabs.count() == 12
    assert window.tabs.tabText(1) == "Predictions"
    assert window.tabs.tabText(11) == "Pattern Analysis"


def test_pattern_tab_names_exact_colour(qtbot, tmp_path):
    window = window_with(qtbot, tmp_path)
    choice = window.patterns.field_choice
    assert choice.itemText(choice.findData("colour")) == "Colour (exact)"

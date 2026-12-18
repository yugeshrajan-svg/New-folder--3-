"""Phase 7B: known implementation and compatibility issues stay fixed."""

import numpy as np
from pattern_helpers import history

from wingo_ai_research.learning_store import LearningStore
from wingo_ai_research.pattern_report import analyze_repository
from wingo_ai_research.ui.main_window import MainWindow


def idle(qtbot, window):
    qtbot.waitUntil(lambda: not window._busy, timeout=60_000)


def test_pattern_controls_fit_the_narrowest_window(qtbot, tmp_path):
    window = MainWindow(tmp_path / "narrow.sqlite3")
    qtbot.addWidget(window)
    window.show()
    idle(qtbot, window)
    LearningStore(window.repository).set_automatic(False)
    numbers = np.random.default_rng(1).integers(0, 10, 600).tolist()
    window.repository.import_records(history(numbers), source_name="test")
    window.refresh()
    idle(qtbot, window)
    window.tabs.setCurrentWidget(window.patterns)
    # A real report with fewer chance shuffles than the button uses: the layout is the
    # same, and the test process stays small for the tests that measure its memory.
    window.patterns.show_result(analyze_repository(window.repository, permutations=99))
    assert window.patterns.window_choice.count() > 1
    window.resize(window.minimumSizeHint())
    qtbot.wait(50)
    patterns = window.patterns
    for choice in (patterns.window_choice, patterns.field_choice):
        # Every item fits: nothing is cut down to "All histo".
        assert choice.width() >= choice.sizeHint().width(), choice.currentText()
        assert choice.geometry().right() <= patterns.width()
    assert patterns.views.height() >= 200


def test_a_window_without_settings_leaves_the_real_preferences_alone(qtbot, tmp_path):
    from PySide6.QtCore import QSettings

    real = QSettings("WinGo AI Research", "WinGo AI Research")
    before = set(real.allKeys())
    try:
        window = MainWindow(tmp_path / "private.sqlite3")
        qtbot.addWidget(window)
        idle(qtbot, window)
        window.show_dashboard()
        window.dashboard.close()
        real.sync()
        assert set(real.allKeys()) == before
    finally:
        for key in set(real.allKeys()) - before:  # undo what a failing run wrote
            real.remove(key)
        real.sync()


def test_a_route_address_without_credentials_returns_after_a_restart(qtbot, tmp_path):
    from PySide6.QtCore import QSettings

    from wingo_ai_research.collection import storable_page_url

    page = "https://example.test/#/saasLottery/WinGo?gameCode=WinGo_30S&lottery=WinGo"
    assert storable_page_url(page) == (page, True)
    for secret in (
        "https://example.test/history?session=abc",
        "https://example.test/#/game?token=abc&gameCode=1",
        "https://example.test/h?api_key=abc",
        "https://example.test/h?code=abc",
    ):
        stored, complete = storable_page_url(secret)
        assert not complete and "abc" not in stored

    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    window = MainWindow(tmp_path / "route.sqlite3", settings=settings)
    qtbot.addWidget(window)
    idle(qtbot, window)
    window.show()
    window.authorized_url.setText(page)
    window.close()
    qtbot.waitUntil(lambda: not window.isVisible(), timeout=10_000)
    restored = MainWindow(tmp_path / "route.sqlite3", settings=settings)
    qtbot.addWidget(restored)
    idle(qtbot, restored)
    assert restored.authorized_url.text() == page


def test_total_and_available_memory_are_known_on_this_system():
    from wingo_ai_research.monitoring import _memory

    total, available = _memory()
    assert total and total > 256
    assert available is not None and 0 < available <= total


def test_floating_dashboard_shows_health(qtbot, tmp_path, monkeypatch):
    import sqlite3
    from datetime import timedelta

    from wingo_ai_research import monitoring

    window = MainWindow(tmp_path / "health.sqlite3")
    qtbot.addWidget(window)
    idle(qtbot, window)
    window.repository.import_records(history([1, 2, 3]), source_name="test")
    LearningStore(window.repository).initialize()
    window.refresh()
    idle(qtbot, window)
    assert window.dashboard.health.text() == "Health  Healthy"
    connection = sqlite3.connect(window.repository.path)
    connection.execute("DROP TRIGGER learning_events_no_delete")
    connection.commit()
    connection.close()
    monkeypatch.setattr(monitoring, "INTEGRITY_INTERVAL", timedelta(0))
    window.refresh()
    idle(qtbot, window)
    assert window.dashboard.health.text() == "Health  Problem"
    assert "integrity check" in window.dashboard.health.toolTip()

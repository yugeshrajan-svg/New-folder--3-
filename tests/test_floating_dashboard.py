from datetime import UTC, datetime
from threading import Event

import pytest
from PySide6.QtCore import QSettings, Qt

from wingo_ai_research.integration import HistoryBatch, HistoryReceiver, SourceAuthorization
from wingo_ai_research.ui.floating_dashboard import FloatingResearchDashboard
from wingo_ai_research.ui.main_window import MainWindow


def test_visible_dashboard_refreshes_collected_results_while_workspace_is_busy(qtbot, tmp_path):
    window = MainWindow(tmp_path / "history.sqlite3")
    qtbot.addWidget(window)
    qtbot.waitUntil(lambda: not window._busy, timeout=10_000)
    window.show_dashboard()
    qtbot.waitUntil(lambda: window._floating_job is None, timeout=10_000)

    release = Event()
    window._run_job(lambda: release.wait(10), lambda _: None)
    try:
        receiver = HistoryReceiver(
            window.repository, SourceAuthorization("fixture", "Local simulation", True, "game-1")
        )
        rows = [
            {"period_id": f"{period:06}", "number": 2, "colour": "red", "size": "small"}
            for period in range(101, 113)
        ]
        outcome = receiver.receive(
            HistoryBatch(rows, datetime(2026, 12, 16, tzinfo=UTC), batch_id="visible-refresh"),
            desktop_schedules=True,
        )
        window._collection_arrived(outcome)
        history = window.dashboard.history
        qtbot.waitUntil(lambda: history.rowCount() == 10, timeout=5_000)
        assert window._busy
        assert [history.item(i, 0).text() for i in (0, 9)] == ["000112", "000103"]
        assert history.isVisible()
        assert window.dashboard.simple_estimate.isVisible()
        window.dashboard.set_compact(True)
        assert history.isVisible()
        window.dashboard.set_advanced(True)
        assert history.isVisible()
    finally:
        release.set()
    qtbot.waitUntil(lambda: window.dashboard.count.text() == "Stored records  12", timeout=10_000)
    qtbot.waitUntil(lambda: not window._busy and window._floating_job is None, timeout=10_000)


def test_floating_dashboard_restores_local_window_preferences(qtbot, tmp_path):
    database = tmp_path / "history.sqlite3"
    settings = QSettings(str(tmp_path / "dashboard.ini"), QSettings.Format.IniFormat)
    window = FloatingResearchDashboard(database, settings=settings)
    qtbot.addWidget(window)
    window.show()
    window.set_compact(True)
    window.set_theme("light")
    window.set_always_on_top(False)
    window.set_transparency(82)
    window.move(42, 57)
    window.resize(460, 340)
    position, size = window.pos(), window.size()
    window.close()

    restored = FloatingResearchDashboard(database, settings=settings)
    qtbot.addWidget(restored)
    restored.show()
    assert restored.compact
    assert restored.theme == "light"
    assert not restored.windowFlags() & Qt.WindowType.WindowStaysOnTopHint
    assert restored.windowOpacity() == pytest.approx(0.82, abs=0.005)
    assert restored.size() == size
    assert restored.pos() == position

from pathlib import Path

from PySide6.QtCore import Qt

from wingo_ai_research.ui.main_window import MainWindow


def test_desktop_validate_import_and_dashboard(qtbot, tmp_path):
    window = MainWindow(tmp_path / "gui.sqlite3")
    qtbot.addWidget(window)
    window.show()
    qtbot.waitUntil(lambda: not window._busy, timeout=10_000)
    assert window.database_state.text() == "Ready"
    assert not window.commit_button.isEnabled()

    sample = Path(__file__).resolve().parents[1] / "examples" / "history_sample.csv"
    window.validate_path(sample)
    qtbot.waitUntil(lambda: not window._busy, timeout=10_000)
    assert window._report.valid_rows == 4
    assert window.repository.count_records() == 0
    assert window.commit_button.isEnabled()

    qtbot.mouseClick(window.commit_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: not window._busy, timeout=10_000)
    assert window.repository.count_records() == 3
    assert window.history.rowCount() == 3
    assert window.gaps.rowCount() == 1
    assert "duplicates skipped 1" in window.preview_summary.text()
    assert not window.commit_button.isEnabled()

    window.show_dashboard()
    assert window.dashboard.isVisible()
    assert window.dashboard.windowFlags() & Qt.WindowType.WindowStaysOnTopHint
    assert "3" in window.dashboard.count.text()


def test_invalid_rows_require_explicit_partial_checkbox(qtbot, tmp_path):
    window = MainWindow(tmp_path / "gui.sqlite3")
    qtbot.addWidget(window)
    qtbot.waitUntil(lambda: not window._busy, timeout=10_000)
    source = tmp_path / "mixed.csv"
    source.write_text(
        "period_id,number,colour,size,timestamp\n"
        "1,2,red,small,2026-12-16T00:00:00Z\n"
        "2,99,red,small,2026-12-16T00:01:00Z\n",
        encoding="utf-8",
    )
    window.validate_path(source)
    qtbot.waitUntil(lambda: not window._busy, timeout=10_000)
    assert window.issues.rowCount() > 0
    assert not window.commit_button.isEnabled()
    assert window.repository.count_records() == 0
    window.partial.setChecked(True)
    assert window.commit_button.isEnabled()
    window.commit()
    qtbot.waitUntil(lambda: not window._busy, timeout=10_000)
    assert window.repository.count_records() == 1
    assert "invalid rows skipped 1" in window.preview_summary.text()


def test_successful_commit_is_reported_when_refresh_fails(qtbot, tmp_path, monkeypatch):
    window = MainWindow(tmp_path / "gui.sqlite3")
    qtbot.addWidget(window)
    qtbot.waitUntil(lambda: not window._busy, timeout=10_000)
    sample = Path(__file__).resolve().parents[1] / "examples" / "history_sample.csv"
    window.validate_path(sample)
    qtbot.waitUntil(lambda: not window._busy, timeout=10_000)

    def broken_refresh():
        raise OSError("injected refresh failure")

    monkeypatch.setattr(window, "_snapshot", broken_refresh)
    window.commit()
    qtbot.waitUntil(lambda: not window._busy, timeout=10_000)
    assert window.repository.count_records() == 3
    assert "Import saved" in window.notice.text()
    assert "injected refresh failure" in window.notice.text()
    assert window._report is None
    assert not window.commit_button.isEnabled()

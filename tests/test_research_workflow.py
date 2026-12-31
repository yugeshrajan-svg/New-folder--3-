"""One automated session: simulator, SQLite, features, training, evaluation and recovery."""

import json
import os
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest
from pattern_helpers import history
from PySide6.QtCore import QSettings

from wingo_ai_research.backup import BackupManager
from wingo_ai_research.collection import ContactMonitor
from wingo_ai_research.database import HistoryRepository
from wingo_ai_research.feature_store import FeatureStore
from wingo_ai_research.learning_store import LearningStore
from wingo_ai_research.simulation import GAME, SOURCE, simulation_database
from wingo_ai_research.training_jobs import TrainingFile
from wingo_ai_research.ui.main_window import MainWindow, Workspaces

NUMBERS = np.random.default_rng(8).integers(0, 10, 400).tolist()


@pytest.fixture
def settings(tmp_path):
    return QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)


def idle(qtbot, window):
    qtbot.waitUntil(
        lambda: not window._busy and window._training_job is None and not window._pending_refresh,
        timeout=60_000,
    )


def send(bridge, batch, rows):
    """Upload one batch the way the Chrome extension does."""
    payload = {
        "version": 1,
        "game_id": GAME,
        "source_id": SOURCE,
        "batch_id": batch,
        "source_url": bridge.allowed_url,
        "collected_at": "2026-12-17T09:00:00+00:00",
        "rows": [
            {"period_id": r.period_id, "number": r.number, "colour": r.colour, "size": r.size}
            for r in rows
        ],
    }
    request = urllib.request.Request(
        f"{bridge.address}/collect",
        json.dumps(payload).encode(),
        {
            "Origin": "chrome-extension://" + "a" * 32,
            "Authorization": f"Bearer {bridge.token}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as error:
        return error.code, json.load(error)


def test_session_runs_the_whole_workflow_in_the_simulator(qtbot, tmp_path, settings):
    path = tmp_path / "history.sqlite3"
    recorded = HistoryRepository(path)
    recorded.initialize()
    recorded.import_records(history([1, 2, 3]), source_name="recorded")

    spaces = Workspaces(path, settings)
    first = spaces.open()
    qtbot.addWidget(first)
    first.collection_port.setText("0")
    idle(qtbot, first)
    assert first.session_panel.database.text() == "Ready · 3 records · latest 3"
    assert "not confirmed" in first.session_panel.source.text()

    # Without website permission, Start uses the simulator and its own database.
    first.session_panel.start_button.click()
    window = spaces.window
    qtbot.addWidget(window)
    assert window is not first and window.simulation
    window.collection_port.setText("0")
    qtbot.waitUntil(lambda: window._bridge is not None, timeout=10_000)
    idle(qtbot, window)
    qtbot.waitUntil(lambda: not first.isVisible(), timeout=10_000)
    panel, store = window.session_panel, LearningStore(window.repository)
    assert window.repository.path == simulation_database(path)
    assert panel.session.text() == "Active"
    assert panel.automatic.isChecked()
    assert store.automatic()
    assert window.dashboard.isVisible()
    qtbot.waitUntil(lambda: window.repository.count_records() >= 9, timeout=10_000)
    assert window.repository.latest_record("000101").data_source == "Simulated WinGo history"
    rows = history(NUMBERS[:260], periods=range(1000, 1260))
    code, reply = send(window._bridge, "batch-1", rows[:200])
    assert code == 200 and reply["counts"]["inserted"] == 200
    qtbot.waitUntil(lambda: len(store.reports()) >= 1, timeout=60_000)
    idle(qtbot, window)
    assert FeatureStore(window.repository).is_current()
    details = store.runs()[0]["details"]
    assert details["catalogue_features"] == 618 and len(details["model_decisions"]) == 19
    assert window.repository.count_records() >= 209
    assert "more evaluable rounds are needed" in panel.training.text()

    # A repeated batch changes nothing, and new results are scored without a new cycle.
    assert send(window._bridge, "batch-1", rows[:200])[1]["replayed"]
    send(window._bridge, "batch-2", rows[190:210])
    qtbot.waitUntil(lambda: window.repository.count_records() >= 219, timeout=20_000)
    idle(qtbot, window)
    counts = store.counts()
    assert counts["evaluated"] == counts["predictions"]
    assert 0 < counts["number"] < counts["evaluated"]  # hits and misses are both kept
    assert len(TrainingFile(window.repository.path).jobs()) == 1
    qtbot.waitUntil(lambda: window.duplicate_count.text() == "10", timeout=5_000)

    panel.stop_button.click()
    idle(qtbot, window)
    assert panel.session.text() == "Stopped · training held"
    assert window.collection_token.text() == ""
    assert not BackupManager(window.repository).outdated()
    assert [r.period_id for r in recorded.fetch_records()] == ["1", "2", "3"]

    panel.history_button.click()
    qtbot.addWidget(spaces.window)
    idle(qtbot, spaces.window)
    assert spaces.window.session_panel.database.text() == "Ready · 3 records · latest 3"
    assert spaces.window.session_panel.error.isHidden()
    spaces.window.close()


def simulator(qtbot, tmp_path, settings):
    window = MainWindow(tmp_path / "sim.sqlite3", simulation=True, settings=settings)
    qtbot.addWidget(window)
    window.collection_port.setText("0")
    window.start_when_ready()
    qtbot.waitUntil(lambda: window._bridge is not None, timeout=10_000)
    idle(qtbot, window)
    return window


def test_stopping_saves_training_and_the_next_session_continues_it(qtbot, tmp_path, settings):
    window = simulator(qtbot, tmp_path, settings)
    # Clear of the simulator's own periods: "101" would be an alias of its "000101".
    rows = history(NUMBERS, periods=range(100_001, 100_001 + len(NUMBERS)))
    window.repository.import_records(rows, source_name="test")
    LearningStore(window.repository).set_automatic(True)
    window.refresh()
    qtbot.waitUntil(lambda: window._training_job is not None, timeout=20_000)
    window.session_panel.stop_button.click()
    idle(qtbot, window)
    file = TrainingFile(window.repository.path)
    assert file.latest()["state"] == "recoverable"
    window.training_timer.timeout.emit()
    window.refresh()
    idle(qtbot, window)
    assert len(file.jobs()) == 1
    assert window.session_panel.training.text().startswith("Held")

    window.session_panel.start_button.click()
    qtbot.waitUntil(lambda: len(file.jobs()) == 2, timeout=20_000)
    idle(qtbot, window)
    assert file.latest()["recovery_of"] == file.jobs()[1]["id"]
    assert file.latest()["state"] == "finished"


def test_interrupted_listener_returns_with_the_same_pairing(qtbot, tmp_path, settings):
    window = simulator(qtbot, tmp_path, settings)
    bridge, rows = window._bridge, history([1, 2, 3])
    address, token = bridge.address, bridge.token
    assert send(bridge, "one", rows[:2])[0] == 200
    bridge._server.shutdown()
    qtbot.waitUntil(lambda: not bridge.status["listening"], timeout=5_000)
    window._poll_collection()
    assert (bridge.address, bridge.token) == (address, token)
    assert send(bridge, "two", rows[1:])[1]["counts"]["inserted"] == 1
    idle(qtbot, window)
    assert {"1", "2", "3"} <= {row.period_id for row in window.repository.fetch_records()}


def test_missing_database_is_reported_and_never_replaced(qtbot, tmp_path, settings, monkeypatch):
    monkeypatch.setattr(
        "wingo_ai_research.ui.main_window.QMessageBox.warning",
        lambda *_: pytest.fail("automatic work must not open a dialog"),
    )
    window = simulator(qtbot, tmp_path, settings)
    rows, path = history([1, 2, 3]), window.repository.path
    assert send(window._bridge, "one", rows[:2])[0] == 200
    idle(qtbot, window)
    moved = path.rename(tmp_path / "away.sqlite3")
    assert send(window._bridge, "two", rows[2:])[0] == 503  # the browser keeps this batch
    window.training_timer.timeout.emit()
    qtbot.waitUntil(lambda: "missing" in window.session_panel.error.text(), timeout=10_000)
    idle(qtbot, window)
    assert not path.exists()
    assert window.session_panel.database.text().startswith("Needs attention")

    moved.rename(path)
    window.training_timer.timeout.emit()
    idle(qtbot, window)
    assert "Database:" not in window.session_panel.error.text()
    assert send(window._bridge, "two", rows[2:])[1]["counts"]["inserted"] == 1
    qtbot.waitUntil(window.session_panel.error.isHidden, timeout=10_000)


def test_settings_return_without_secrets_or_permission(qtbot, tmp_path, settings):
    path = tmp_path / "history.sqlite3"
    window = MainWindow(path, settings=settings)
    qtbot.addWidget(window)
    idle(qtbot, window)
    window.show()
    window.timezone.setCurrentText("Asia/Kolkata")
    window.collection_port.setText("0")
    window.collection_game.setText("game-1")
    window.authorized_url.setText("https://example.test/history?session=secret#/table")
    window.permission.setChecked(True)
    window.session_panel.start_button.click()
    idle(qtbot, window)
    token = window._bridge.token
    window.close()
    qtbot.waitUntil(lambda: not window.isVisible(), timeout=10_000)
    saved = (tmp_path / "settings.ini").read_text()
    assert "secret" not in saved and token not in saved

    restored = MainWindow(path, settings=settings)
    qtbot.addWidget(restored)
    idle(qtbot, restored)
    assert restored.timezone.currentText() == "Asia/Kolkata"
    assert restored.collection_game.text() == "game-1"
    assert restored.authorized_url.text() == ""
    assert "https://example.test/history" in restored.authorized_url.placeholderText()
    assert not restored.permission.isChecked() and restored._bridge is None
    assert "still collecting" in restored.session_panel.error.text()


def test_silence_is_judged_by_the_rhythm_of_the_browser():
    monitor = ContactMonitor()
    assert monitor.silent_for(None, 1_000) is None
    assert monitor.silent_for("a", 1_000) is None
    assert monitor.silent_for("a", 1_080) is None
    assert monitor.silent_for("a", 1_100) == 100
    assert monitor.silent_for("b", 1_300) is None  # it uses a 300-second interval
    assert monitor.silent_for("b", 1_800) is None
    assert monitor.silent_for("b", 2_000) == 700


def test_live_batches_keep_a_useful_span_of_backups(tmp_path):
    from wingo_ai_research.service import ImportService

    repository = HistoryRepository(tmp_path / "history.sqlite3")
    service = ImportService(repository)
    for number in range(1, 13):
        service.collect_rows(
            [{"period_id": str(number), "number": 1, "colour": "green", "size": "small"}],
            source_name="test",
            collection_timestamp=datetime.now(UTC),
        )
    manager = service.backups
    assert len(manager._backups()) == 1
    saved = service.backup_changes("session-end")
    assert HistoryRepository(saved).count_records() == 12
    assert service.backup_changes() is None

    newest = datetime.now(UTC)
    for day in range(1, 10):
        stamp = (newest - timedelta(days=day)).strftime("%Y%m%dT%H%M%S%fZ")
        copy = manager.directory / f"{manager.prefix}{stamp}__daily__{day}.sqlite3"
        copy.write_bytes(saved.read_bytes())
        os.utime(copy, (0, 0))
    for _ in range(12):
        manager.create_backup()
    days = {path.name.removeprefix(manager.prefix)[:8] for path in manager._backups()}
    assert len(days) == 7 and len(manager._backups()) == 16


def test_occupied_port_moves_only_the_simulator(qtbot, tmp_path, settings):
    import socket

    with socket.create_server(("127.0.0.1", 0)) as other:
        port = str(other.getsockname()[1])
        window = MainWindow(tmp_path / "sim.sqlite3", simulation=True, settings=settings)
        qtbot.addWidget(window)
        window.collection_port.setText(port)
        window.start_when_ready()
        qtbot.waitUntil(lambda: window._bridge is not None, timeout=10_000)
        idle(qtbot, window)
        assert window.collection_port.text() != port
        assert window._bridge.address.endswith(window.collection_port.text())

        live = MainWindow(tmp_path / "history.sqlite3", settings=settings)
        qtbot.addWidget(live)
        idle(qtbot, live)
        live.authorized_url.setText("https://example.test/history")
        live.collection_port.setText(port)
        live.permission.setChecked(True)
        live.session_panel.start_button.click()
        assert live._bridge is None
        assert f"Port {port} is used by another program" in live.session_panel.error.text()

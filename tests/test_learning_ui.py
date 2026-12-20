import numpy as np
from pattern_helpers import history

from wingo_ai_research.learning_store import LearningStore
from wingo_ai_research.ui.main_window import MainWindow

NUMBERS = np.random.default_rng(8).integers(0, 10, 400).tolist()


def idle(qtbot, window):
    qtbot.waitUntil(lambda: not window._busy and window._training_job is None, timeout=60_000)


def window_with(qtbot, tmp_path, count, *, automatic=True):
    window = MainWindow(tmp_path / "ui.sqlite3")
    qtbot.addWidget(window)
    idle(qtbot, window)
    if not automatic:
        LearningStore(window.repository).set_automatic(False)
    window.repository.import_records(history(NUMBERS[:count]), source_name="test")
    window.refresh()
    idle(qtbot, window)
    return window


def cells(table, column):
    return [table.item(row, column).text() for row in range(table.rowCount())]


def test_training_starts_by_itself_and_the_dashboard_shows_the_result(qtbot, tmp_path):
    window = window_with(qtbot, tmp_path, 200)
    assert "Training finished. Champion kept." in window.notice.text()
    window.learning_button.click()
    idle(qtbot, window)
    view = window.learning
    assert "Equal chances v1" in view.status.text()
    assert view.cards["all"][0].text() == "540"  # 90 rounds, 6 models
    assert view.view_choice.count() == 1 + 19 + 6
    view.view_choice.setCurrentIndex(view.view_choice.findData("lstm"))
    assert view.score_table.rowCount() == view.streak_table.rowCount() == 0
    for key in ("champion", "frequency", "selected_features", "selected_features-v1"):
        view.view_choice.setCurrentIndex(view.view_choice.findData(key))
        assert view.streak_table.rowCount() == 3
        assert view.streak_scope.count() >= 2
        rights, wrongs = (cells(view.score_table, column) for column in (1, 2))
        assert [int(a) + int(b) for a, b in zip(rights, wrongs, strict=True)] == [90] * 3
        assert len(cells(view.finding_table, 0)) == 10
    assert "Incomplete: 90 of 100" in cells(view.rolling_table, 6)
    assert len(view.chart.blocks) == 2
    assert view.advice_table.rowCount() > 2
    assert cells(view.event_table, 1)[0] == "Champion kept"


def test_automatic_training_can_be_turned_off_and_started_by_hand(qtbot, tmp_path):
    window = window_with(qtbot, tmp_path, 200, automatic=False)
    assert LearningStore(window.repository).runs() == []
    window.learning_button.click()
    idle(qtbot, window)
    assert not window.learning.automatic.isChecked()
    window.learning.train_button.click()
    assert window.learning.train_button.text() == "Stop training"
    idle(qtbot, window)
    assert window.learning.train_button.text() == "Train now"
    assert len(LearningStore(window.repository).reports()) == 1


def test_closing_during_training_saves_progress_and_then_closes(qtbot, tmp_path):
    window = window_with(qtbot, tmp_path, 400, automatic=False)
    window.show()
    window.start_training(manual=True)
    window.close()
    assert window.isVisible()
    qtbot.waitUntil(lambda: not window.isVisible(), timeout=60_000)
    assert window._training_job is None


def test_models_tab_lists_requirements_and_saves_the_resource_choice(qtbot, tmp_path):
    window = window_with(qtbot, tmp_path, 200)
    window.learning_button.click()
    idle(qtbot, window)
    view = window.learning
    status = dict(zip(cells(view.registry_table, 0), cells(view.registry_table, 3), strict=True))
    assert len(status) == 19
    assert status["Markov, last number"] == "Active"
    assert status["LSTM network"] == "Waiting for data"
    assert view.profile_choice.currentData() == "balanced"
    view.profile_choice.setCurrentIndex(view.profile_choice.findData("light"))
    view.profile_choice.activated.emit(view.profile_choice.currentIndex())
    idle(qtbot, window)
    assert LearningStore(window.repository).resources()["profile"] == "light"
    assert view.profile_choice.currentData() == "light"


def test_timer_detects_external_import(qtbot, tmp_path):
    window = window_with(qtbot, tmp_path, 20)
    window.repository.import_records(history(NUMBERS[:200]), source_name="test")
    window.training_timer.timeout.emit()
    idle(qtbot, window)
    assert len(LearningStore(window.repository).runs()) == 1
    window.training_timer.timeout.emit()
    assert not window._busy


def test_training_dashboard_pauses_resumes_and_shows_measured_results(qtbot, tmp_path, monkeypatch):
    from threading import Event

    from wingo_ai_research.self_learning import SelfLearning

    window = window_with(qtbot, tmp_path, 200, automatic=False)
    window.learning_button.click()
    idle(qtbot, window)
    view = window.learning
    assert view.training_cards["record_count"].text() == "200"
    assert view.training_cards["total_models"].text() == "19"

    ready, release = Event(), Event()
    original = SelfLearning.train

    def held_training(self, *, stage, **kwargs):
        if not ready.is_set():
            ready.set()
            release.wait(5)
        return original(self, stage=stage, **kwargs)

    monkeypatch.setattr(SelfLearning, "train", held_training)
    view.train_button.click()
    try:
        qtbot.waitUntil(ready.is_set)
        view.pause_button.click()
    finally:
        release.set()
    idle(qtbot, window)
    assert view.work_state == "paused"
    assert view.pause_button.text() == "Resume"
    view.pause_button.click()
    idle(qtbot, window)
    assert view.work_state == "finished"
    assert view.cards["all"][0].text() == "540"
    assert view.recent_evaluations.rowCount() == 10
    view.results_choice.setCurrentIndex(view.results_choice.findData(1000))
    assert view.recent_evaluations.rowCount() == 90
    assert view.improvement_table.rowCount() == 1
    assert view.compare_table.rowCount() >= 6
    assert view.last_job["usage"]["cpu_seconds"] >= 0


def test_scheduler_recovers_a_lost_manual_job_without_new_records(qtbot, tmp_path):
    from datetime import UTC, datetime, timedelta

    from wingo_ai_research.database import HistoryRepository
    from wingo_ai_research.training_jobs import Resources, TrainingFile

    path = tmp_path / "recover.sqlite3"
    repository = HistoryRepository(path)
    repository.initialize()
    repository.import_records(history(NUMBERS[:200]), source_name="test")
    store = LearningStore(repository)
    store.set_automatic(False)
    file = TrainingFile(path)
    initial, mine = file.claim(manual=True, resources=Resources())
    assert mine
    window = MainWindow(path)
    qtbot.addWidget(window)
    idle(qtbot, window)
    assert window._recovery_job["id"] == initial["id"]
    assert store.runs() == []
    old = (datetime.now(UTC) - timedelta(minutes=3)).isoformat()
    with file._open() as connection, connection:
        connection.execute("UPDATE jobs SET updated_at=? WHERE id=?", (old, initial["id"]))
    window._recovery_job["updated_at"] = old
    window.training_timer.timeout.emit()
    idle(qtbot, window)
    assert file.job(initial["id"])["state"] == "lost"
    assert file.latest()["recovery_of"] == initial["id"]
    assert len(store.reports()) == 1


def test_historical_sync_refreshes_the_collection_dashboard(qtbot, tmp_path):
    from dataclasses import replace
    from datetime import UTC, datetime

    from wingo_ai_research.integration import HistoryBatch, HistoryReceiver, SourceAuthorization

    window = window_with(qtbot, tmp_path, 0, automatic=False)
    receiver = HistoryReceiver(
        window.repository, SourceAuthorization("test-source", "Test source", True, "game-1")
    )
    stamp = datetime(2026, 12, 16, tzinfo=UTC)
    batch = HistoryBatch(
        [
            {"period_id": "100", "number": 3, "colour": "green", "size": "small"},
            {"period_id": "102", "number": 6, "colour": "red", "size": "big"},
        ],
        stamp,
        batch_id="sync-1",
    )
    outcome = receiver.receive(batch, desktop_schedules=True)
    window._collection_arrived(outcome)
    idle(qtbot, window)
    assert window.dashboard.count.text() == "Stored records  2"
    assert "102" in window.dashboard.latest.text()
    assert "6 · red · Big" in window.dashboard.latest_result.text()
    assert "1" in window.dashboard.gaps.text()
    assert "2 new" in window.dashboard.last_sync.text()
    assert window.collection_summary.text() == "Database records 2 · Latest completed period 102"
    assert window.dashboard.retraining.text() == "Automatic retraining  Off"
    replayed = receiver.receive(batch, desktop_schedules=True)
    window._collection_arrived(replayed)
    idle(qtbot, window)
    assert window.new_record_count.text() == "2"
    # Another adapter can synchronize a duplicate-only batch without changing the record count.
    receiver.receive(replace(batch, batch_id="sync-2"), desktop_schedules=True)
    window.training_timer.timeout.emit()
    idle(qtbot, window)
    assert "0 new" in window.dashboard.last_sync.text()
    assert "2 total" in window.dashboard.duplicates.text()


def test_collection_connection_shows_receiving_retry_and_last_contact(qtbot, tmp_path):
    from types import SimpleNamespace

    window = window_with(qtbot, tmp_path, 0, automatic=False)
    status = {
        "running": True,
        "batches": 1,
        "last_contact": "2026-12-16T09:00:00+05:30",
        "last_error": "Local import failed. Retry.",
        "retryable_error": True,
    }
    window._bridge = SimpleNamespace(status=status, stop=lambda: status.update(running=False))
    window._poll_collection()
    assert window.dashboard.collection.text() == "Data connection  Waiting for browser retry"
    assert window.collection_contact.text().endswith("03:30:00 UTC")

    window._collection_inflight.set()
    try:
        window._poll_collection()
        assert window.dashboard.collection.text() == "Data connection  Synchronizing"
    finally:
        window._collection_inflight.clear()
    status["last_error"] = None
    window._poll_collection()
    assert window.dashboard.collection.text() == "Data connection  Paired"

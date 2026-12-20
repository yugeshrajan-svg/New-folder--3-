import sqlite3
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from wingo_ai_research.database import HistoryRepository
from wingo_ai_research.dataset_audit import expected_labels
from wingo_ai_research.floating_research import FloatingResearchReader
from wingo_ai_research.integration import HistoryBatch, HistoryReceiver, SourceAuthorization
from wingo_ai_research.learning_models import EQUAL_CHANCES
from wingo_ai_research.research_preview import (
    MODEL_ID,
    initialize,
    read_snapshot,
    wait_for_background,
    wrong_streaks,
)
from wingo_ai_research.self_learning import SelfLearning
from wingo_ai_research.ui.floating_dashboard import FloatingResearchDashboard
from wingo_ai_research.ui.main_window import MainWindow


def batch(first, numbers, *, age=0):
    rows = []
    for offset, number in enumerate(numbers):
        colour, size = expected_labels(number)
        rows.append(dict(period_id=str(first + offset), number=number, colour=colour, size=size))
    return HistoryBatch(
        rows, datetime.now(UTC) - timedelta(seconds=age), batch_id=f"preview-{first}"
    )


@pytest.fixture
def preview(tmp_path):
    repo = HistoryRepository(tmp_path / "preview.sqlite3")
    receiver = HistoryReceiver(
        repo, SourceAuthorization("original", "Test original", True, "test-game")
    )
    receiver.receive(
        batch(100, np.random.default_rng(8).integers(0, 10, 120).tolist()), desktop_schedules=True
    )
    learning = SelfLearning(repo)
    assert learning.train().status == "retained"
    # A genuine fitted checkpoint, versioned explicitly for this synthetic fixture.
    candidate = learning.store._select(
        "SELECT * FROM learning_models WHERE model_name='selected_features'"
    )[-1]
    candidate.update(model_id=MODEL_ID, model_version=4, created_at=datetime.now(UTC).isoformat())
    with learning.store.writer() as connection:
        learning.store.save(connection, [("learning_models", candidate)])
    learning.store.set_preview_mode(True)
    initialize(learning.store)
    yield repo, receiver, learning
    wait_for_background(learning.store)


def test_preview_uses_candidate_without_promoting_or_rewriting_history(preview):
    repo, receiver, learning = preview
    champion = learning.champion()
    assert champion["model_id"].startswith(EQUAL_CHANCES)
    receiver.receive(batch(220, [7]), desktop_schedules=True)
    wait_for_background(learning.store)
    reader = FloatingResearchReader(repo)
    snapshot = reader.read()
    public = receiver.prediction_status()
    assert snapshot.preview_mode
    assert public["model_name"] == "Selected Features" and public["model_version"] == 4
    assert public["validation"] == "unvalidated_research"
    assert public["period_id"] == "221" and public["number"] is not None
    assert read_snapshot(learning.store, "219")["snapshot_id"] == public["snapshot_id"]
    assert public["probabilities"]["number"] < 0.2
    for key in ("snapshot_id", "number", "colour", "size", "probabilities", "period_id"):
        assert snapshot.preview[key] == public[key]
    assert public["results"][0]["status"]["number"] == "Pending"
    assert public["wrong_streaks"]["number"]["minimum"] is None
    with learning.store.reader() as connection:
        assert connection.execute("SELECT 1 FROM results WHERE period_id='221'").fetchone() is None
        assert connection.execute("SELECT COUNT(*) FROM preview_outcomes").fetchone()[0] == 0
        assert (
            connection.execute("SELECT COUNT(DISTINCT model_id) FROM preview_forecasts").fetchone()[
                0
            ]
            > 1
        )
    wrong = (public["number"] + 1) % 10
    original = batch(221, [wrong])
    receiver.receive(original, desktop_schedules=True)
    after = reader.read().preview
    assert after["last_result"]["period_id"] == "221"
    assert after["last_result"]["actual"]["number"] == wrong
    assert after["last_result"]["status"]["number"] == "Wrong"
    assert after["wrong_streaks"]["number"]["current"] == 1
    assert receiver.receive(original, desktop_schedules=True).replayed
    assert learning.champion() == champion
    with learning.store.writer() as connection:
        with pytest.raises(sqlite3.IntegrityError, match="permanent"):
            connection.execute("UPDATE preview_forecasts SET predicted_number=9")
        with pytest.raises(sqlite3.IntegrityError, match="permanent"):
            connection.execute("DELETE FROM preview_outcomes")


def test_public_preview_does_not_recompute_champion_reports(preview, monkeypatch):
    repo, receiver, learning = preview
    receiver.receive(batch(220, [7]), desktop_schedules=True)
    champion = learning.champion()

    def unavailable_report(*args):
        raise AssertionError("Public preview must not recompute the full research report")

    monkeypatch.setattr(FloatingResearchReader, "read", unavailable_report)
    expected = read_snapshot(learning.store, "220", source_id="original")
    assert receiver.prediction_status() == expected
    assert receiver.prediction_status()["validation"] == "unvalidated_research"
    other = HistoryReceiver(repo, SourceAuthorization("other", "Other source", True, "test-game"))
    assert other.prediction_status()["results"] == []
    assert other.prediction_status()["number"] is None
    assert learning.champion() == champion


def test_expired_candidate_is_retained_as_expired_and_wrong_source_is_not_exposed(
    preview, monkeypatch
):
    repo, receiver, learning = preview
    receiver.receive(batch(220, [7]), desktop_schedules=True)
    wait_for_background(learning.store)
    current = read_snapshot(learning.store, "220")

    from wingo_ai_research import research_preview

    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(seconds=40)

    monkeypatch.setattr(research_preview, "datetime", Later)
    expired = read_snapshot(learning.store, "220")
    assert expired["state"] == "expired"
    assert expired["number"] == current["number"]
    assert expired["probabilities"] == current["probabilities"]
    assert read_snapshot(learning.store, "220", source_id="other")["number"] is None
    assert read_snapshot(learning.store, "220", source_id="other")["results"] == []


def test_preview_stats_do_not_invent_closed_streaks_or_cross_unobserved_gaps():
    rows = [
        dict(period_id=str(i), number_correct=correct)
        for i, correct in [(1, 0), (2, 0), (3, 1), (4, 0), (5, 1), (7, 0), (8, 0)]
    ]
    result = wrong_streaks(rows, "number")
    assert (result["minimum"], result["maximum"], result["average"], result["current"]) == (
        1,
        2,
        1.5,
        2,
    )
    assert wrong_streaks([], "number")["current"] is None
    assert wrong_streaks([dict(period_id="1", number_correct=1)], "number")["average"] is None
    assert (
        wrong_streaks(
            [
                dict(period_id="1", number_correct=0),
                dict(period_id="3", number_correct=0),
                dict(period_id="4", number_correct=1),
            ],
            "number",
        )["maximum"]
        == 1
    )
    current = wrong_streaks(
        [
            *(dict(period_id=str(i), number_correct=0) for i in range(1, 25)),
            dict(period_id="25", number_correct=1),
            *(dict(period_id=str(i), number_correct=0) for i in range(26, 69)),
        ],
        "number",
    )
    assert current["current"] == 43
    assert current["maximum"] == 43


def test_preview_refreshes_each_new_live_period(preview):
    repo, receiver, learning = preview
    for period in range(220, 240):
        receiver.receive(batch(period, [period % 10]), desktop_schedules=True)
        snapshot = read_snapshot(learning.store, str(period))
        assert snapshot["after_period"] == str(period)
        assert snapshot["period_id"] == str(period + 1)
        assert snapshot["number"] is not None
        assert snapshot["state"] == "ready"
        if period > 220:
            resolved = next(
                row for row in snapshot["results"] if row["period_id"] == str(period)
            )
            assert resolved["actual"]["number"] == period % 10
    wait_for_background(learning.store)
    assert receiver.prediction_status()["period_id"] == "240"


def test_both_desktop_views_render_exact_stored_candidate_and_probabilities(preview, qtbot):
    repo, receiver, learning = preview
    receiver.receive(batch(220, [7]), desktop_schedules=True)
    wait_for_background(learning.store)
    snapshot = FloatingResearchReader(repo).read()
    window = MainWindow(repo.path)
    qtbot.addWidget(window)
    qtbot.waitUntil(lambda: not window._busy, timeout=15000)
    window._display_rounds(snapshot)
    window.show()
    assert window.tabs.currentWidget() is window.preview_details
    assert window.summary.isVisible()
    floating = FloatingResearchDashboard(repo.path)
    qtbot.addWidget(floating)
    floating.display(snapshot)
    for target in ("number", "colour", "size"):
        assert (
            window.summary.predictions.values[target].text()
            == floating.prediction_cards.values[target].text()
        )
        assert "Estimated p:" in window.summary.predictions.probabilities[target].text()
    assert window.summary.mode_control.choice.currentIndex() == 1
    assert window.preview_details.last_table.rowCount() == 3
    assert snapshot.preview["period_id"] in window.preview_details.issued.text()
    assert f"Number {snapshot.preview['number']}" in window.preview_details.issued.text()
    window.tabs.setCurrentWidget(window.collection_panel)
    window._display_rounds(snapshot)
    assert window.tabs.currentWidget() is window.collection_panel
    assert not window.preview_details.isVisible()
    floating.set_refresh_error("temporary read failure")
    assert floating.simple_estimate.text() != "No estimate"


def test_predictions_accessible_without_covering_collection_while_stopped(qtbot, tmp_path):
    window = MainWindow(tmp_path / "dashboard.sqlite3")
    qtbot.addWidget(window)
    window.show()
    qtbot.waitUntil(lambda: not window._busy, timeout=15_000)
    for advanced in (True, False):
        window._set_advanced_view(advanced)
        window.tabs.setCurrentWidget(window.collection_panel)
        assert not window.preview_details.isVisible()
        assert window.permission.isVisible()
        index = window.tabs.indexOf(window.preview_details)
        assert window.tabs.isTabVisible(index)
        assert window.tabs.tabText(index) == "Predictions"
        window.tabs.setCurrentIndex(index)
        assert window.summary.mode_control.choice.isVisible()
        assert all(field.isVisible() for field in window.summary.predictions.values.values())
        assert not window.preview_details.details.isVisible()
    window.tabs.setCurrentWidget(window.history)
    assert window.summary.isVisible()


def test_stale_original_and_disabled_preview_never_issue_forecasts(preview):
    _, receiver, learning = preview
    receiver.receive(batch(220, [7], age=31), desktop_schedules=True)
    assert read_snapshot(learning.store, "220")["number"] is None
    learning.store.set_preview_mode(False)
    receiver.receive(batch(221, [2]), desktop_schedules=True)
    with learning.store.reader() as connection:
        assert connection.execute("SELECT COUNT(*) FROM preview_forecasts").fetchone()[0] == 0


def test_inference_failure_has_an_exact_persisted_reason(preview):
    _, receiver, learning = preview
    receiver.receive(batch(220, [7], age=31), desktop_schedules=True)
    snapshot = read_snapshot(learning.store, "220")
    assert snapshot["reason"] == (
        "The original result is outside the 30-second inference freshness window."
    )


def test_invalid_probabilities_and_result_during_inference_are_not_saved(preview, monkeypatch):
    from wingo_ai_research.domain import HistoricalBatch
    from wingo_ai_research.learning_models import Model
    from wingo_ai_research.research_preview import record_next

    _, receiver, learning = preview
    learning.store.set_preview_mode(False)
    original = batch(220, [7])
    receiver.receive(original, desktop_schedules=True)
    learning.store.set_preview_mode(True)
    identity = HistoricalBatch("original", original.collected_at, "test-game")
    predict = Model.probabilities

    def invalid(self, inputs):
        values = predict(self, inputs)
        values["number"][0, 0] = np.nan
        return values

    monkeypatch.setattr(Model, "probabilities", invalid)
    with pytest.raises(ValueError, match="Invalid number probability"):
        record_next(learning.store, identity, background=False)

    def arriving(self, inputs):
        values = predict(self, inputs)
        learning.store.set_preview_mode(False)
        receiver.receive(batch(221, [2]), desktop_schedules=True)
        learning.store.set_preview_mode(True)
        return values

    monkeypatch.setattr(Model, "probabilities", arriving)
    record_next(learning.store, identity, background=False)
    with learning.store.reader() as connection:
        assert connection.execute("SELECT COUNT(*) FROM preview_forecasts").fetchone()[0] == 0

def test_future_dated_preview_checkpoint_cannot_issue(preview, monkeypatch):
    _, receiver, learning = preview
    from wingo_ai_research.learning_store import LearningStore

    original_models = LearningStore.models

    def ahead(store):
        models = original_models(store)
        models[MODEL_ID]["created_at"] = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
        return models

    monkeypatch.setattr(LearningStore, "models", ahead)
    receiver.receive(batch(220, [7]), desktop_schedules=True)
    snapshot = read_snapshot(learning.store, "220")
    assert "precedes" in snapshot["reason"]
    assert snapshot["number"] is None
    with learning.store.reader() as db:
        assert db.execute("SELECT COUNT(*) FROM preview_forecasts").fetchone()[0] == 0


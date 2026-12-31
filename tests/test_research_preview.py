import sqlite3
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from wingo_ai_research import method_comparison
from wingo_ai_research.database import HistoryRepository
from wingo_ai_research.dataset_audit import expected_labels
from wingo_ai_research.floating_research import FloatingResearchReader
from wingo_ai_research.integration import HistoryBatch, HistoryReceiver, SourceAuthorization
from wingo_ai_research.learning_models import EQUAL_CHANCES
from wingo_ai_research.research_preview import (
    CATEGORY_NAME,
    MODEL_ID,
    initialize,
    read_snapshot,
    track_record,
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


def test_session_active_gates_preview_estimates_and_clears_existing_ones(preview, monkeypatch):
    """record_next skips the preview entirely when the session is inactive,
    and read_snapshot reports an otherwise-current candidate as expired once
    the session for its source is inactive — the same "ready" vs "expired"
    state the dashboard already displays, so a stopped or interrupted
    session disappears from the preview without new UI code."""
    from wingo_ai_research.domain import HistoricalBatch
    from wingo_ai_research.research_preview import record_next as preview_record_next

    repo, receiver, learning = preview
    fresh = batch(220, [7])
    with monkeypatch.context() as patch:
        # Insert the fresh period without integration.py's own automatic
        # preview, so the direct record_next() calls below observe only
        # their own session_active argument, not that earlier call.
        for name in ("record_next", "record_shown"):
            patch.setattr(f"wingo_ai_research.research_preview.{name}", lambda *a, **k: None)
        receiver.receive(fresh, desktop_schedules=True)
    assert read_snapshot(learning.store, "220")["number"] is None

    identity = HistoricalBatch("original", fresh.collected_at, "test-game")
    preview_record_next(learning.store, identity, background=False, session_active=lambda: False)
    assert read_snapshot(learning.store, "220")["number"] is None

    preview_record_next(learning.store, identity, background=False, session_active=lambda: True)
    current = read_snapshot(learning.store, "220")
    assert current["number"] is not None and current["state"] == "ready"

    # Unaffected by the default (no restriction).
    assert read_snapshot(learning.store, "220")["state"] == "ready"
    # An inactive session for its source reads as expired, exactly like an expiry.
    cleared = read_snapshot(learning.store, "220", session_active=lambda _source_id: False)
    assert cleared["state"] == "expired"
    # An active session for its source leaves it exactly as before.
    active = read_snapshot(learning.store, "220", session_active=lambda _source_id: True)
    assert active["state"] == "ready"


def test_the_dashboard_shows_the_preview_while_the_paired_game_session_is_open(preview):
    """Sessions are saved with the game ID, so the Dashboard must look them up with it.
    Without it a fresh prediction read as expired and the cards showed 'No estimate'."""
    from wingo_ai_research import sessions as se

    repo, receiver, learning = preview
    store = se.SessionStore(repo)
    store.initialize()
    se.open_session(store, "original", "test-game")
    receiver.receive(batch(220, [7]), desktop_schedules=True)
    wait_for_background(learning.store)
    shown = FloatingResearchReader(repo).read().preview
    assert shown["state"] == "ready" and shown["number"] is not None


def committing_session_check(path):
    """A session check that, like the app's own writers, must be able to commit."""

    def check(_source_id):
        connection = sqlite3.connect(path, timeout=0.5)
        try:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute("CREATE TABLE IF NOT EXISTS lock_probe (x)")
        finally:
            connection.close()
        return True

    return check


def test_the_session_check_runs_after_the_preview_read_has_ended(preview):
    """Inside an open read a second connection can deadlock with a committing writer:
    each waits for the other until one fails with 'database is locked'."""
    repo, receiver, learning = preview
    receiver.receive(batch(220, [7]), desktop_schedules=True)
    wait_for_background(learning.store)
    shown = read_snapshot(learning.store, "220", session_active=committing_session_check(repo.path))
    assert shown["state"] == "ready"


def _count_rebuilds(monkeypatch):
    calls = []
    plan = FloatingResearchReader._read_plan

    def counted(self, key):
        calls.append(key)
        return plan(self, key)

    monkeypatch.setattr(FloatingResearchReader, "_read_plan", counted)
    return calls


def test_a_new_round_shows_its_prediction_before_the_slow_dashboard_status(preview, monkeypatch):
    """The status rebuild after a new round takes seconds; the prediction must not wait."""
    repo, receiver, learning = preview
    reader = FloatingResearchReader(repo)
    reader.read()  # A running Dashboard has already built its status.
    rebuilds = _count_rebuilds(monkeypatch)
    receiver.receive(batch(220, [7]), desktop_schedules=True)
    wait_for_background(learning.store)

    first = reader.read()
    assert rebuilds == []
    assert first.latest_result.period_id == "220" and first.record_count == 121
    assert first.preview["period_id"] == "221" and first.preview["state"] == "ready"

    second = reader.read()
    assert len(rebuilds) == 1
    assert second.preview["state"] == "ready" and second.consecutive == 121


def test_the_dashboard_status_is_rebuilt_even_when_no_prediction_arrives(preview, monkeypatch):
    from wingo_ai_research import floating_research

    repo, receiver, _ = preview
    reader = FloatingResearchReader(repo)
    reader.read()
    rebuilds = _count_rebuilds(monkeypatch)
    for name in ("record_next", "record_shown"):
        monkeypatch.setattr(f"wingo_ai_research.research_preview.{name}", lambda *a, **k: None)
    receiver.receive(batch(220, [7]), desktop_schedules=True)
    clock = [1000.0]
    monkeypatch.setattr(floating_research, "monotonic", lambda: clock[0])

    assert reader.read().preview["state"] == "waiting" and rebuilds == []
    clock[0] += floating_research.PREVIEW_FIRST_SECONDS
    assert reader.read().latest_result.period_id == "220"
    assert len(rebuilds) == 1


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


def test_per_category_view_takes_each_category_from_its_own_model(preview, qtbot, monkeypatch):
    repo, receiver, learning = preview
    champion = learning.champion()
    learning.store.set_preview_view("per_category")
    # This history is too short for live Bayesian learning: say so instead of showing another model.
    receiver.receive(batch(220, [0]), desktop_schedules=True)
    wait_for_background(learning.store)
    untrained = receiver.prediction_status()
    assert untrained["number"] is None and "Bayesian learning needs 300" in untrained["reason"]

    picks = {"colour": "frequency", "size": "frequency", "number": "markov_1"}
    monkeypatch.setattr("wingo_ai_research.research_preview.CATEGORY_PICKS", picks)
    for period in range(221, 226):
        receiver.receive(batch(period, [period % 10]), desktop_schedules=True)
        wait_for_background(learning.store)
    public = receiver.prediction_status()
    assert (public["view"], public["model_name"]) == ("per_category", CATEGORY_NAME)
    assert public["state"] == "ready", public["reason"]
    assert public["period_id"] == "226"
    with learning.store.reader() as connection:
        stored = {
            (row["model_name"], row["period_id"]): dict(row)
            for row in connection.execute(
                "SELECT m.model_name, p.*, o.* FROM preview_forecasts p "
                "JOIN learning_models m USING(model_id) "
                "LEFT JOIN preview_outcomes o ON o.prediction_id=p.id"
            )
        }
    for target, family in picks.items():
        assert public[target] == stored[family, "226"][f"predicted_{target}"]
        rows = [stored[family, str(period)] for period in range(221, 226)]
        track = public["track"][target]
        assert track["evaluated"] == 5
        assert track["correct"] == sum(row[f"{target}_correct"] for row in rows)
        assert public["wrong_streaks"][target]["current"] == track["current_loss"]
        for row in public["results"][1:]:
            assert row[target] == stored[family, row["period_id"]][f"predicted_{target}"]
            assert row["status"][target] == (
                "Correct" if stored[family, row["period_id"]][f"{target}_correct"] else "Wrong"
            )
    assert learning.champion() == champion

    snapshot = FloatingResearchReader(repo).read()
    window = MainWindow(repo.path)
    qtbot.addWidget(window)
    qtbot.waitUntil(lambda: not window._busy, timeout=15000)
    window._display_rounds(snapshot)
    assert window.summary.mode_control.choice.currentIndex() == 2
    cards = window.summary.predictions
    assert cards.models["number"].text().startswith(public["models"]["number"])
    assert "guessing 10%" in cards.models["number"].text()
    assert public["models"]["size"] in window.preview_details.title.text()

    learning.store.set_preview_view("selected_features")
    assert read_snapshot(learning.store, "225")["model_name"] == "Selected Features"
    learning.store.set_preview_view("champion")
    assert not learning.store.preview_mode()
    with pytest.raises(ValueError, match="Unknown display mode"):
        learning.store.set_preview_view("other")


def test_both_view_returns_each_model_as_its_own_pane(preview, monkeypatch):
    repo, receiver, learning = preview
    learning.store.set_preview_view("both")
    assert learning.store.preview_view() == "both" and learning.store.preview_mode()

    # Bayesian is too short to learn here; v4 must still show, without the Bayesian reason.
    receiver.receive(batch(220, [0]), desktop_schedules=True)
    wait_for_background(learning.store)
    early = receiver.prediction_status()
    v4, category = early["panes"]["selected_features"], early["panes"]["per_category"]
    assert v4["state"] == "ready" and v4["number"] is not None
    assert "Bayesian learning needs" not in v4["reason"]
    assert category["number"] is None and "Bayesian learning needs" in category["reason"]

    monkeypatch.setattr(
        "wingo_ai_research.research_preview.CATEGORY_PICKS",
        {"colour": "frequency", "size": "frequency", "number": "markov_1"},
    )
    for period in range(221, 226):
        receiver.receive(batch(period, [period % 10]), desktop_schedules=True)
        wait_for_background(learning.store)
    calls = []
    real = method_comparison.compare
    monkeypatch.setattr(
        method_comparison, "compare", lambda *a, **k: calls.append(1) or real(*a, **k)
    )
    public = receiver.prediction_status()
    assert len(calls) == 1
    assert public["view"] == "both"
    v4, category = public["panes"]["selected_features"], public["panes"]["per_category"]
    assert (v4["model_name"], category["model_name"]) == ("Selected Features", CATEGORY_NAME)
    assert v4["period_id"] == category["period_id"] == "226"
    assert v4["state"] == category["state"] == "ready", (v4["reason"], category["reason"])
    assert category["comparison"] is v4["comparison"]
    for key in ("model_name", "period_id", "number", "colour", "size", "state", "results", "track"):
        assert public[key] == v4[key]


def test_both_view_gives_a_reason_for_both_models_to_both_panes(preview):
    _, receiver, learning = preview
    learning.store.set_preview_view("both")
    receiver.receive(batch(220, [7], age=31), desktop_schedules=True)
    wait_for_background(learning.store)
    panes = read_snapshot(learning.store, "220")["panes"]
    stale = "The original result is outside the 30-second inference freshness window."
    assert panes["selected_features"]["reason"] == stale
    assert panes["per_category"]["reason"] == stale


def test_both_view_keeps_a_v4_failure_on_the_v4_pane_only(preview, monkeypatch):
    _, receiver, learning = preview
    from wingo_ai_research.learning_store import LearningStore

    original_models = LearningStore.models

    def ahead(store):
        models = original_models(store)
        models[MODEL_ID]["created_at"] = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
        return models

    monkeypatch.setattr(LearningStore, "models", ahead)
    learning.store.set_preview_view("both")
    receiver.receive(batch(220, [0]), desktop_schedules=True)
    wait_for_background(learning.store)
    panes = read_snapshot(learning.store, "220")["panes"]
    v4, category = panes["selected_features"], panes["per_category"]
    assert v4["number"] is None and "precedes" in v4["reason"]
    assert "precedes" not in category["reason"]
    assert "Bayesian learning needs" in category["reason"]


def test_both_view_gives_each_desktop_block_its_own_status(preview, qtbot):
    repo, receiver, learning = preview
    learning.store.set_preview_view("both")
    # Bayesian is too short to learn here, so its block must say why it is waiting.
    receiver.receive(batch(220, [0]), desktop_schedules=True)
    wait_for_background(learning.store)
    snapshot = FloatingResearchReader(repo).read()
    window = MainWindow(repo.path)
    qtbot.addWidget(window)
    qtbot.waitUntil(lambda: not window._busy, timeout=15000)
    window._display_rounds(snapshot)
    floating = FloatingResearchDashboard(repo.path)
    qtbot.addWidget(floating)
    floating.display(snapshot)
    for second in (floating.second, window.summary.second):
        assert "Bayesian learning needs" in second.status.text()
        assert second.status.text().startswith("Waiting preview")
    # The v4 status line belongs to the v4 block: it sits above the second block.
    pairs = ((floating, floating.simple_status), (window.summary, window.summary.explanation))
    for view, status in pairs:
        layout = view.second.parentWidget().layout()
        assert layout.indexOf(status) < layout.indexOf(view.second)
    floating.second.cards.expired.emit()
    assert floating.second.status.text().startswith("Expired preview")


def test_both_view_shows_both_models_on_the_desktop(preview, qtbot, monkeypatch):
    repo, receiver, learning = preview
    learning.store.set_preview_view("both")
    monkeypatch.setattr(
        "wingo_ai_research.research_preview.CATEGORY_PICKS",
        {"colour": "frequency", "size": "frequency", "number": "markov_1"},
    )
    for period in range(220, 223):
        receiver.receive(batch(period, [period % 10]), desktop_schedules=True)
        wait_for_background(learning.store)
    snapshot = FloatingResearchReader(repo).read()
    panes = snapshot.preview["panes"]
    window = MainWindow(repo.path)
    qtbot.addWidget(window)
    qtbot.waitUntil(lambda: not window._busy, timeout=15000)
    window._display_rounds(snapshot)
    floating = FloatingResearchDashboard(repo.path)
    qtbot.addWidget(floating)
    floating.display(snapshot)
    for view in (window.summary, floating):
        assert view.mode_control.choice.currentIndex() == 3
        assert not view.second.isHidden() and not view.first_title.isHidden()
        assert view.first_title.text() == "Selected Features v4"
        assert view.second.title.text() == "Bayesian + number"
    for target in ("number", "colour", "size"):
        shown = str(panes["selected_features"][target]).title().replace("+", " + ")
        assert window.summary.predictions.values[target].text() == shown
        assert floating.prediction_cards.values[target].text() == shown
        second = floating.second.cards.values[target].text()
        assert second == window.summary.second.cards.values[target].text()
        assert second == str(panes["per_category"][target]).title().replace("+", " + ")
        # v4 has no per-card model name; its track record must still show.
        assert not floating.prediction_cards.models[target].isHidden()
        assert "Right " in floating.prediction_cards.models[target].text()
    assert not window.preview_details.second.isHidden()
    assert window.preview_details.second.comparison.isHidden()
    assert not window.preview_details.details.comparison.isHidden()

    learning.store.set_preview_view("selected_features")
    single = FloatingResearchReader(repo).read()
    window._display_rounds(single)
    floating.display(single)
    assert window.summary.second.isHidden() and floating.second.isHidden()
    assert window.summary.first_title.isHidden()
    assert window.preview_details.second.isHidden()


def test_track_record_counts_wins_losses_and_breaks_runs_at_gaps():
    rows = [
        dict(period_id=str(i), size_correct=correct)
        for i, correct in [(1, 1), (2, 1), (3, 0), (4, 1), (6, 1), (7, 1), (8, 1)]
    ]
    record = track_record(rows, "size")
    assert (record["correct"], record["longest_win"], record["current_win"]) == (6, 3, 3)
    assert (record["longest_loss"], record["current_loss"], record["chance"]) == (1, 0, 0.5)
    assert track_record([], "colour")["accuracy"] is None


def test_choosing_a_mode_saves_it(preview, qtbot):
    repo, _, learning = preview
    window = MainWindow(repo.path)
    qtbot.addWidget(window)
    qtbot.waitUntil(lambda: not window._busy, timeout=15000)
    window.summary.mode_control.requested.emit("per_category")
    qtbot.waitUntil(lambda: window._preview_mode_job is None, timeout=15000)
    assert learning.store.preview_view() == "per_category"


def test_report_pages_load_when_opened_and_history_is_the_only_entry_lit(preview, qtbot):
    repo, _, _ = preview
    window = MainWindow(repo.path)
    qtbot.addWidget(window)
    window.show()
    window.show_page("models")  # Opened while the first refresh may still be running.
    qtbot.waitUntil(lambda: bool(window._models_rows), timeout=30000)
    assert not window._report_loading and window._report_notes[0].isHidden()
    rows = window._last_report["streaks"]["rows"]
    for target, table in window.streaks_tables.items():
        expected = [r for r in rows if r["target"] == target and r["scope"] == "Full history"]
        assert table.rowCount() == len(expected) > 0
        assert table.item(0, 1).text() in {row["evidence"] for row in expected}
    assert any(row[4].endswith("%") for row in window._models_rows)
    window.tabs.setCurrentWidget(window.preview_details)
    assert [k for k, b in window._nav_buttons.items() if b.isChecked()] == ["dashboard"]
    for key in ("dashboard", "history", "models"):
        window.show_page(key)
        assert [k for k, b in window._nav_buttons.items() if b.isChecked()] == [key]


def test_a_failed_report_says_so_and_can_be_retried(preview, qtbot, monkeypatch):
    from wingo_ai_research import learning_report
    from wingo_ai_research.ui import main_window

    repo, _, _ = preview
    window = MainWindow(repo.path)
    qtbot.addWidget(window)
    qtbot.waitUntil(lambda: not window._busy, timeout=15000)
    shown = []
    monkeypatch.setattr(main_window.QMessageBox, "warning", lambda *args: shown.append(args[-1]))

    def broken(*args):
        raise RuntimeError("report broke")

    with monkeypatch.context() as patch:
        patch.setattr(learning_report, "dashboard", broken)
        window.show_page("streaks")
        qtbot.waitUntil(lambda: bool(shown), timeout=15000)
    assert "Could not load" in window._report_notes[2].text()
    qtbot.waitUntil(lambda: not window._busy, timeout=15000)
    window.show_page("streaks")
    qtbot.waitUntil(lambda: window._report_loaded_at is not None, timeout=30000)
    assert window._report_notes[2].isHidden()

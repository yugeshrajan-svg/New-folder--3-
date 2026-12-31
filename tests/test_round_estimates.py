import sqlite3
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest
from pattern_helpers import history, sequence

from wingo_ai_research import round_estimates
from wingo_ai_research.database import HistoryRepository
from wingo_ai_research.domain import HistoricalBatch
from wingo_ai_research.feedback_verification import audit
from wingo_ai_research.floating_research import FloatingResearchReader
from wingo_ai_research.integration import HistoryBatch, HistoryReceiver, SourceAuthorization
from wingo_ai_research.learning_models import build_rounds, next_inputs
from wingo_ai_research.round_estimates import next_period, read_estimates, strongest_number
from wingo_ai_research.self_learning import SelfLearning
from wingo_ai_research.ui.floating_dashboard import FloatingResearchDashboard
from wingo_ai_research.ui.round_summary import RoundSummary


def test_next_inputs_match_training_without_reading_the_target():
    numbers = [i % 10 for i in range(512)]
    inputs = next_inputs(tuple(history(numbers)))
    assert inputs.past_results.tolist() == [500]
    for unseen in (0, 9):
        reference = build_rounds(sequence([*numbers, unseen]), latest=1).inputs
        np.testing.assert_allclose(inputs.features, reference.features, equal_nan=True)
    assert next_period("000099") == "000100"
    assert next_period("20261218100052102") == "20261218100052103"
    assert next_period("9" * 64) is None


@pytest.mark.parametrize(
    "scores",
    [
        [0.1] * 10,
        [0.19] + [0.09] * 9,
        [0.3, 0.3] + [0.05] * 8,
        [float("nan")] * 10,
        [1.0],
        [0.5] * 10,
        [2.0, -1.0] + [0.0] * 8,
    ],
)
def test_abstains_on_weak_tied_or_invalid_scores(scores):
    assert strongest_number(scores) is None
    assert strongest_number([0.2, 0] + [0.1] * 8) == 0


def batch(first, numbers, *, age=0):
    rows = [
        dict(period_id=row.period_id, number=row.number, colour=row.colour, size=row.size)
        for row in history(numbers, periods=range(first, first + len(numbers)))
    ]
    return HistoryBatch(rows, datetime.now(UTC) - timedelta(seconds=age), batch_id=f"batch-{first}")


def test_the_session_check_runs_after_the_estimate_read_has_ended(tmp_path):
    """Inside an open read a second connection can deadlock with a committing writer."""
    from test_research_preview import committing_session_check

    repo = HistoryRepository(tmp_path / "rounds.sqlite3")
    receiver = HistoryReceiver(repo, SourceAuthorization("one", "History", True, "WinGo_30S"))
    receiver.receive(batch(100, [7] * 120), desktop_schedules=True)
    learning = SelfLearning(repo)
    assert learning.train().status == "promoted"
    receiver.receive(batch(220, [7]), desktop_schedules=True)
    current, _ = read_estimates(
        learning.store, "220", session_active=committing_session_check(repo.path)
    )
    assert current["period_id"] == "221"


def test_collect_predict_and_match_across_restart(qtbot, tmp_path, monkeypatch):
    repo = HistoryRepository(tmp_path / "rounds.sqlite3")
    source = SourceAuthorization("one", "History", True, "WinGo_30S")
    receiver = HistoryReceiver(repo, source)
    # An intentionally strong signal for exercising the real promotion path.
    receiver.receive(batch(100, [7] * 120), desktop_schedules=True)
    learning = SelfLearning(repo)
    assert learning.train().status == "promoted"
    reader = FloatingResearchReader(repo)
    assert reader.read().current_estimate is None
    fresh = batch(220, [7])
    result = receiver.receive(fresh, desktop_schedules=True)
    assert not result.learning_warning
    snap = reader.read()
    assert snap.current_estimate["period_id"] == "221"
    assert snap.current_estimate["predicted_number"] == 7
    assert snap.current_estimate["past_results"] == 121
    public = receiver.prediction_status()
    assert (public["number"], public["colour"], public["size"]) == (7, "green", "big")
    assert public["period_id"] == "221"
    assert "source_id" not in public and "model_id" not in public
    wrong_source = HistoryReceiver(repo, SourceAuthorization("other", "Other", True, "WinGo_30S"))
    assert wrong_source.prediction_status()["state"] == "waiting"
    assert not snap.estimate_history
    assert not learning.store.evaluations("period_id='221'")
    assert receiver.receive(fresh, desktop_schedules=True).replayed
    assert reader.read().current_estimate == snap.current_estimate
    with monkeypatch.context() as patch:

        class Later(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.now(tz) + timedelta(seconds=31)

        patch.setattr(round_estimates, "datetime", Later)
        assert reader.read().current_estimate is None

    window = FloatingResearchDashboard(repo.path)
    qtbot.addWidget(window)
    window.display(snap)
    assert window.simple_estimate.text() == "7"
    assert window.prediction_cards.values["colour"].text() == "Green"
    assert window.prediction_cards.values["size"].text() == "Big"
    assert "121 rounds" in window.simple_model.text()
    assert "220" in window.simple_latest.text()
    assert window.simple_warning.text() == "Research estimate only—not guaranteed."
    receiver.receive(batch(221, [7]), desktop_schedules=True)
    receiver.receive(batch(222, [2]), desktop_schedules=True)
    restarted = FloatingResearchReader(HistoryRepository(repo.path)).read()
    window.display(restarted)
    assert window.simple_predictions.rowCount() == 2
    assert window.simple_predictions.item(0, 4).text() == "Wrong"
    assert window.simple_predictions.item(1, 4).text() == "Correct"
    assert audit(learning.store)["verified"]

    # No estimates for missing periods, delayed batches or source changes.
    receiver.receive(batch(230, [7] * 9), desktop_schedules=True)
    assert reader.read().current_estimate is None
    receiver.receive(batch(239, [7]), desktop_schedules=True)
    assert reader.read().current_estimate["period_id"] == "240"
    receiver.receive(batch(240, [7]), desktop_schedules=True)
    other = HistoryReceiver(repo, SourceAuthorization("two", "History", True, "WinGo_30S"))
    other.receive(batch(241, [7]), desktop_schedules=True)
    assert reader.read().current_estimate is None
    other.receive(batch(242, [7] * 12, age=90), desktop_schedules=True)
    assert read_estimates(learning.store, "253")[0] is None
    assert [row["period_id"] for row in reader.read().estimate_history] == ["240", "222", "221"]
    for period in range(254, 266):
        other.receive(batch(period, [7]), desktop_schedules=True)
    review = reader.read()
    assert [row["period_id"] for row in review.estimate_history] == [
        str(period) for period in range(265, 255, -1)
    ]
    window.display(review)
    assert "10 correct" in window.simple_summary.text()
    window.set_refresh_error("database busy")
    assert window.simple_estimate.text() == "No estimate"
    with learning.store.writer() as connection:
        assert connection.execute("SELECT COUNT(*) FROM round_estimates").fetchone()[0] > 10
        with pytest.raises(sqlite3.IntegrityError, match="permanent"):
            connection.execute(
                "UPDATE round_estimates SET predicted_number=2 WHERE period_id='221'"
            )

    def unavailable(*args):
        raise RuntimeError("checkpoint unavailable")

    monkeypatch.setattr("wingo_ai_research.integration.record_next", unavailable)
    saved = other.receive(batch(266, [7]), desktop_schedules=True)
    assert saved.insertion.inserted == 1
    assert "Estimate unavailable" in saved.learning_warning
    assert reader.read().current_estimate is None


def test_session_active_gates_new_estimates_and_clears_existing_ones(tmp_path, monkeypatch):
    """record_next skips scoring entirely when the session is inactive, and
    read_estimates reports an otherwise-current estimate as cleared (None)
    once the session for its source is inactive — the same "not active" path
    the UI already uses for an expired estimate, so a stopped or interrupted
    session disappears from every dashboard without new UI code."""
    repo = HistoryRepository(tmp_path / "gated-rounds.sqlite3")
    source = SourceAuthorization("one", "History", True, "WinGo_30S")
    receiver = HistoryReceiver(repo, source)
    receiver.receive(batch(100, [7] * 120), desktop_schedules=True)
    learning = SelfLearning(repo)
    assert learning.train().status == "promoted"

    fresh = batch(220, [7])
    with monkeypatch.context() as patch:
        # Insert the fresh period without integration.py's own automatic
        # estimate, so the direct record_next() calls below observe only
        # their own session_active argument, not that earlier call.
        patch.setattr("wingo_ai_research.integration.record_next", lambda *a, **k: None)
        receiver.receive(fresh, desktop_schedules=True)
    assert read_estimates(learning.store, "220")[0] is None

    # record_next's own identity, exactly as integration.py builds it: the
    # receiver's authorized source/game, not the raw batch's own fields.
    identity = HistoricalBatch(source.source_id, fresh.collected_at, source.game_id)
    round_estimates.record_next(learning, identity, session_active=lambda: False)
    assert read_estimates(learning.store, "220")[0] is None

    round_estimates.record_next(learning, identity, session_active=lambda: True)
    current, _ = read_estimates(learning.store, "220")
    assert current is not None and current["period_id"] == "221"

    # The estimate just recorded is unaffected by the default (no restriction).
    assert read_estimates(learning.store, "220")[0] is not None
    # An inactive session for its source clears it, exactly like an expiry.
    assert read_estimates(learning.store, "220", session_active=lambda _source_id: False)[0] is None
    # An active session for its source leaves it exactly as before.
    active = read_estimates(learning.store, "220", session_active=lambda _source_id: True)[0]
    assert active is not None and active["period_id"] == "221"


def test_no_signal_means_no_number_or_simulated_wins(qtbot, tmp_path):
    repo = HistoryRepository(tmp_path / "flat.sqlite3")
    source = SourceAuthorization("one", "History", True, "WinGo_30S")
    receiver = HistoryReceiver(repo, source)
    numbers = np.random.default_rng(8).integers(0, 10, 121).tolist()
    receiver.receive(batch(1, numbers[:120]), desktop_schedules=True)
    assert SelfLearning(repo).train().status == "retained"
    receiver.receive(batch(121, numbers[120:]), desktop_schedules=True)
    snap = FloatingResearchReader(repo).read()
    assert snap.recent_evaluations
    window = FloatingResearchDashboard(repo.path)
    qtbot.addWidget(window)
    window.display(snap)
    summary = RoundSummary()
    qtbot.addWidget(summary)
    summary.show_estimate(snap)
    for cards in (summary.predictions, window.prediction_cards):
        assert cards.values["number"].text() == "0–9 · 10% each"
        assert cards.values["size"].text() == "Small 50% · Big 50%"
        assert cards.values["colour"].text() == (
            "Red 40% · Green 40% · Red + Violet 10% · Green + Violet 10%"
        )
        assert cards.periods["number"].toolTip() == "Upcoming period 122"
    assert "same chance" in window.simple_status.text()
    assert window.simple_predictions.rowCount() == 0

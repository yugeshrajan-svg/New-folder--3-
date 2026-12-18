"""Phase 6A: verified offline feedback, reviews at fixed checkpoints and their display."""

import json
import sqlite3
from datetime import UTC, datetime

import numpy as np
import pytest
from pattern_helpers import history
from PySide6.QtCore import QSettings

from wingo_ai_research.__main__ import main
from wingo_ai_research.advanced_models import unpack
from wingo_ai_research.database import HistoryRepository
from wingo_ai_research.feature_engine import CATALOGUE
from wingo_ai_research.feedback_verification import REVIEW_ROUNDS, allowance, audit
from wingo_ai_research.floating_research import FloatingResearchReader
from wingo_ai_research.integration import HistoryBatch, HistoryReceiver, SourceAuthorization
from wingo_ai_research.learning_metrics import TARGETS
from wingo_ai_research.learning_models import LearningError, build_rounds
from wingo_ai_research.self_learning import SelfLearning, training_sequence
from wingo_ai_research.training_controller import TrainingController
from wingo_ai_research.ui.floating_dashboard import FloatingResearchDashboard
from wingo_ai_research.ui.main_window import MainWindow

RANDOM = np.random.default_rng(8).integers(0, 10, 700).tolist()


def patterned(count, seed=5, step=3, strength=0.6):
    """Mostly last number plus ``step``, otherwise random."""
    rng = np.random.default_rng(seed)
    numbers = [0]
    for _ in range(count - 1):
        follow, other = rng.random() < strength, int(rng.integers(0, 10))
        numbers.append((numbers[-1] + step) % 10 if follow else other)
    return numbers


def learning_on(path, numbers):
    repository = HistoryRepository(path)
    repository.initialize()
    repository.import_records(history(numbers), source_name="test")
    return SelfLearning(repository)


def add(learning, numbers):
    learning.repository.import_records(history(numbers), source_name="test")


def copy_prediction(learning, model_id, period, snapshot_sql="input_snapshot"):
    """Write a prediction row directly, the way an outside program could."""
    connection = sqlite3.connect(learning.repository.path)
    connection.execute(
        "INSERT INTO learning_predictions SELECT NULL, NULL, role, model_id, ?, past_results, "
        f"{snapshot_sql}, number_probabilities, colour_probabilities, size_probabilities, "
        "predicted_number, predicted_colour, predicted_size, ? "
        "FROM learning_predictions WHERE model_id=? ORDER BY id DESC LIMIT 1",
        (str(period), datetime.now(UTC).isoformat(timespec="microseconds"), model_id),
    )
    connection.commit()
    connection.close()


def test_every_target_is_verified_separately_against_stored_history(tmp_path):
    learning = learning_on(tmp_path / "verify.sqlite3", RANDOM[:300])
    learning.train()
    add(learning, RANDOM[:400])
    learning.observe()
    rows = learning.store.evaluations()
    stored = {record.period_id: record for record in learning.repository.fetch_records()}
    for row in rows:
        actual = stored[row["period_id"]]
        assert (row["actual_number"], row["actual_colour"], row["actual_size"]) == (
            actual.number,
            actual.colour,
            actual.size,
        )
        for target in TARGETS:
            assert row[f"{target}_correct"] == int(
                row[f"predicted_{target}"] == row[f"actual_{target}"]
            )

    result = audit(learning.store, features=True)
    assert result["verified"] and result["problems"] == {}
    assert result["waiting"] == 0
    assert result["evaluated"] == result["predictions"] == len(rows)
    for target in TARGETS:
        right = sum(row[f"{target}_correct"] for row in rows)
        assert result["targets"][target] == {"correct": right, "incorrect": len(rows) - right}
        assert 0 < right < len(rows)  # correct and incorrect predictions are both kept

    # Model version, all 618 inputs, probabilities and the actual result stay with each row.
    assert result["with_features"] == len(rows)
    for row in rows[:5]:
        assert row["model_version"] >= 1
        assert len(unpack(row["input_snapshot"]["catalogue_values"])) == len(CATALOGUE) == 618
        for target in TARGETS:
            assert sum(row[f"{target}_probabilities"]) == pytest.approx(1, abs=1e-6)


def learned(learning):
    """A stored model that learned from its training rounds."""
    return next(
        model_id
        for model_id, row in learning.store.models().items()
        if row["model_name"] != "equal_chances"
    )


def test_a_model_never_predicts_a_round_it_was_trained_on(tmp_path):
    learning = learning_on(tmp_path / "leak.sqlite3", RANDOM[:200])
    learning.train()
    model_id = learned(learning)
    last = learning.store.models()[model_id]["training_last_period"]
    records = learning.repository.fetch_records()
    rounds = build_rounds(training_sequence(records), latest=len(records))
    index = [record.period_id for record in rounds.records].index(last)
    entries = [("reference", model_id, learning.store.load_model(model_id))]
    before = learning.store.counts()
    with pytest.raises(LearningError, match="trained on"):
        learning._simulate(entries, rounds.inputs.take([index]), [last], None)
    assert learning.store.counts() == before


def test_rows_written_outside_the_app_are_reported(tmp_path):
    learning = learning_on(tmp_path / "outside.sqlite3", RANDOM[:200])
    learning.train()
    model_id = learned(learning)
    copy_prediction(learning, model_id, 1)  # a round the model was trained on
    copy_prediction(learning, model_id, 9999)  # a round that is not stored: a forecast
    assert learning.match_results() == 1
    result = audit(learning.store)
    assert result["problems"] == {"leakage": 1, "not_offline": 1}
    assert not result["verified"]
    update = learning.observe()
    assert update.verification["problems"] == result["problems"]

    # Storing that round later does not turn the forecast into an offline evaluation.
    learning.repository.import_records(
        history([3], periods=[9999], source="late.csv"), source_name="late"
    )
    learning.match_results()
    assert audit(learning.store)["problems"] == {"leakage": 1, "not_offline": 1}


def test_reviews_leave_out_rows_whose_inputs_contain_their_own_result(tmp_path):
    learning = learning_on(tmp_path / "inputs.sqlite3", RANDOM[:300])
    learning.train()
    add(learning, RANDOM[:400])
    champion = learning.champion()["model_id"]
    own = json.dumps([RANDOM[359], RANDOM[358], RANDOM[357], RANDOM[356], RANDOM[355]])
    copy_prediction(
        learning, champion, 360, f"json_set(input_snapshot, '$.latest_numbers', json('{own}'))"
    )
    learning.observe()
    review = learning.store.reviews()[0]
    assert review["verification"]["excluded"] == 1
    assert review["verification"]["problems"] == {"input_mismatch": 1}
    assert review["rounds"] == review["marker"]["checkpoint"] * REVIEW_ROUNDS


def test_random_history_shows_random_variation_at_every_checkpoint(tmp_path):
    learning = learning_on(tmp_path / "random.sqlite3", RANDOM[:300])
    learning.train()
    for end in range(310, 701, 10):
        add(learning, RANDOM[:end])
        learning.observe()
    reviews = list(reversed(learning.store.reviews()))
    checkpoints = [review["marker"]["checkpoint"] for review in reviews]
    assert len(reviews) >= 8 and checkpoints == sorted(set(checkpoints))
    for review in reviews:
        checkpoint = review["marker"]["checkpoint"]
        assert review["allowance"] == pytest.approx(allowance(checkpoint))
        assert review["rounds"] == min(checkpoint * REVIEW_ROUNDS, 1000)
        assert review["random_variation"] and review["systematic"] == []
        for target in TARGETS:
            scores = review["targets"][target]
            assert {"accuracy", "log_loss", "brier", "calibration"} <= scores.keys()
    # Repeated reviews of one champion together keep the chance of a false alarm below 5%.
    assert sum(allowance(checkpoint) for checkpoint in range(1, 10_001)) < 0.05


def test_a_pattern_that_stops_is_reported_as_systematic(tmp_path):
    numbers = patterned(400)
    learning = learning_on(tmp_path / "pattern.sqlite3", numbers)
    assert learning.train().status == "promoted"
    champion = learning.champion()["model_id"]
    add(learning, numbers + RANDOM[:60])
    learning.observe()
    review = next(
        review for review in learning.store.reviews() if review["marker"]["model_id"] == champion
    )
    assert review["marker"]["checkpoint"] == 1
    assert not review["random_variation"]
    assert review["systematic"]
    assert "Systematic" in review["conclusion"]


def test_feedback_and_reviews_survive_restarts_without_duplicates(tmp_path):
    learning = learning_on(tmp_path / "restart.sqlite3", RANDOM[:300])
    learning.train()
    add(learning, RANDOM[:420])
    learning.observe()
    reviews, counts = learning.store.reviews(), learning.store.counts()
    events = len(learning.store.events())
    assert reviews
    reopened = SelfLearning(HistoryRepository(learning.repository.path))
    reopened.observe()
    reopened.observe()
    TrainingController(HistoryRepository(learning.repository.path)).refresh()
    assert reopened.store.reviews() == reviews
    assert reopened.store.counts() == counts
    assert len(reopened.store.events()) == events


def test_new_evaluable_rounds_notify_the_controller_once(tmp_path):
    repository = HistoryRepository(tmp_path / "notify.sqlite3")
    repository.initialize()
    receiver = HistoryReceiver(
        repository, SourceAuthorization("fixture", "Local test", True, "game-1")
    )

    def deliver(first, last):
        rows = [
            {
                "period_id": str(record.period_id),
                "number": record.number,
                "colour": record.colour,
                "size": record.size,
            }
            for record in history(RANDOM[first - 1 : last], periods=range(first, last + 1))
        ]
        return receiver.receive(
            HistoryBatch(rows, datetime(2026, 12, 17, tzinfo=UTC), batch_id=f"b{first}-{last}"),
            desktop_schedules=True,
        )

    assert deliver(1, 300).training_due
    controller = TrainingController(repository)
    assert controller.tick().status == "retained"
    store = controller.worker.learning.store
    quiet = deliver(301, 350)
    assert not quiet.training_due
    assert quiet.learning_update.verification["verified"]
    counts = store.counts()
    assert deliver(301, 350).replayed and store.counts() == counts  # nothing is scored twice
    due = deliver(351, 400)
    assert due.training_due and due.learning_update.status == "due"
    assert controller.tick().status in {"retained", "promoted"}
    assert controller.tick().status == "waiting"
    assert len(controller.worker.jobs()) == 2
    assert audit(store)["verified"]


def test_dashboard_reads_new_scores_and_reviews_automatically(qtbot, tmp_path):
    learning = learning_on(tmp_path / "monitor.sqlite3", RANDOM[:300])
    learning.train()
    learning.observe()
    reader = FloatingResearchReader(learning.repository)
    first = reader.read()
    for target in TARGETS:
        scores = first.accuracy[target]
        assert {"log_loss", "chance_log_loss", "brier", "chance_brier"} <= scores.keys()
    assert first.verification["verified"]
    assert first.review["checkpoint"] >= 1

    add(learning, RANDOM[:420])
    learning.observe()
    second = reader.read()
    assert second.review["checkpoint"] > first.review["checkpoint"]
    assert second.accuracy["number"]["evaluated"] > first.accuracy["number"]["evaluated"]

    settings = QSettings(str(tmp_path / "monitor.ini"), QSettings.Format.IniFormat)
    window = FloatingResearchDashboard(learning.repository.path, settings=settings)
    qtbot.addWidget(window)
    window.display(second)
    headers = [
        window.accuracy_table.horizontalHeaderItem(column).text()
        for column in range(window.accuracy_table.columnCount())
    ]
    assert {"Log loss", "Brier"} <= set(headers)
    assert "checks passed" in window.verification.text()
    assert "random variation" in window.review.text()


def test_failed_checks_are_shown_in_the_control_panel(qtbot, tmp_path):
    learning = learning_on(tmp_path / "history.sqlite3", RANDOM[:200])
    learning.train()
    copy_prediction(learning, learning.champion()["model_id"], 9999)
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    window = MainWindow(learning.repository.path, settings=settings)
    qtbot.addWidget(window)
    qtbot.waitUntil(lambda: "Feedback" in window.session_panel.error.text(), timeout=30_000)
    assert "not stored" in window.session_panel.error.text()
    qtbot.waitUntil(lambda: not window._busy and window._training_job is None, timeout=60_000)


def test_verify_feedback_command(tmp_path, capsys):
    learning = learning_on(tmp_path / "cli.sqlite3", RANDOM[:300])
    learning.train()
    learning.observe()
    database = ["--db", str(learning.repository.path)]
    assert main(["verify-feedback", *database]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["verification"]["verified"] and result["reviews"]
    copy_prediction(learning, learning.champion()["model_id"], 9999)
    assert main(["verify-feedback", *database]) == 1
    assert json.loads(capsys.readouterr().out)["verification"]["problems"] == {"not_offline": 1}

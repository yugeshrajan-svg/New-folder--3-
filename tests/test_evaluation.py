import random
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from wingo_ai_research.database import HistoryRepository
from wingo_ai_research.domain import ResultRecord
from wingo_ai_research.evaluation import (
    MODEL_NAME,
    PredictionLedger,
    run_uniform_baseline,
)
from wingo_ai_research.research_sequence import build_sequence

COLOUR_CLASSES = ("red", "green", "red+violet", "green+violet")


def record(period, number=1, *, source="history.csv", kind="event"):
    return ResultRecord(
        str(period),
        number,
        "green",
        "small",
        datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=int(period)),
        data_source=source,
        timestamp_kind=kind,
    )


def history(periods=range(1, 31), *, kind="event"):
    return [record(period, period % 10, kind=kind) for period in periods]


@pytest.fixture
def stored_history(tmp_path):
    repository = HistoryRepository(tmp_path / "data.sqlite3")
    repository.initialize()
    repository.import_records(history())
    return repository, repository.fetch_records()


def test_seeded_reference_draws_are_fixed_before_actual_labels():
    sequence = build_sequence(history(), order="event")
    run = run_uniform_baseline(sequence, seed=1729, colour_classes=COLOUR_CLASSES)
    rng = random.Random(1729)
    expected = [
        rng.choice(tuple(str(n) for n in range(10))),
        rng.choice(COLOUR_CLASSES),
        rng.choice(("small", "big")),
    ]
    assert [prediction.predicted_label for prediction in run.predictions[:3]] == expected
    assert run.eligible_targets == 25
    assert run.chronology_verified
    assert run.class_spaces["colour"] == COLOUR_CLASSES
    assert run.predictions[0].target_period_id == "6"
    assert run.predictions[0].context_period_ids == ("1", "2", "3", "4", "5")
    assert run.predictions[0].target_sequence_no == 5
    assert run.predictions[0].context_end_sequence_no == 4


def test_repeated_seed_reproduces_predictions_with_distinct_run_ids():
    sequence = build_sequence(history())
    first = run_uniform_baseline(sequence)
    second = run_uniform_baseline(sequence)
    assert first.run_id != second.run_id
    assert [p.predicted_label for p in first.predictions] == [
        p.predicted_label for p in second.predictions
    ]
    assert first.source_fingerprint == second.source_fingerprint


def test_future_label_changes_do_not_change_earlier_reference_predictions():
    original = history()
    changed = [
        replace(row, number=9, colour="red", size="big") if int(row.period_id) > 20 else row
        for row in original
    ]
    first = run_uniform_baseline(build_sequence(original))
    second = run_uniform_baseline(build_sequence(changed))
    assert first.source_fingerprint != second.source_fingerprint
    before = [
        (p.target_period_id, p.target, p.predicted_label)
        for p in first.predictions
        if int(p.target_period_id) <= 20
    ]
    after = [
        (p.target_period_id, p.target, p.predicted_label)
        for p in second.predictions
        if int(p.target_period_id) <= 20
    ]
    assert before == after


def test_no_context_or_prediction_crosses_a_missing_period():
    sequence = build_sequence(history([1, 2, 3, 4, 5, 6, 10, 11, 12, 13, 14, 15]))
    run = run_uniform_baseline(sequence)
    assert {p.target_period_id for p in run.predictions} == {"6", "15"}
    assert {p.context_period_ids for p in run.predictions} == {
        ("1", "2", "3", "4", "5"),
        ("10", "11", "12", "13", "14"),
    }


def test_source_boundaries_are_respected():
    rows = history(range(1, 11))
    rows[5:] = [replace(row, data_source="another.csv") for row in rows[5:]]
    run = run_uniform_baseline(build_sequence(rows))
    assert run.eligible_targets == 0
    assert all(result["accuracy"] is None for result in run.summaries().values())


def test_period_proxy_is_explicitly_unverified():
    run = run_uniform_baseline(build_sequence(history(kind="collection"), order="period"))
    assert run.chronology_basis == "period"
    assert not run.chronology_verified


@pytest.mark.parametrize("seed,window", [(True, 5), (1, 0), (1, True), (1, 1.5)])
def test_invalid_reference_settings_rejected(seed, window):
    with pytest.raises(ValueError):
        run_uniform_baseline(build_sequence(history()), seed=seed, context_window=window)


@pytest.mark.parametrize("classes", [(), ("red", "red"), ("blue",), ("purple",)])
def test_class_spaces_must_be_fixed_canonical_labels(classes):
    with pytest.raises(ValueError, match="classes"):
        run_uniform_baseline(build_sequence(history()), colour_classes=classes)


def test_all_outcomes_survive_reopen_and_summaries_are_measured(stored_history):
    repository, rows = stored_history
    run = run_uniform_baseline(build_sequence(rows), seed=1729, colour_classes=COLOUR_CLASSES)
    ledger = PredictionLedger(repository)
    assert ledger.save_run(run) == run.run_id
    reopened = PredictionLedger(HistoryRepository(repository.path))
    predictions = reopened.fetch_predictions(run.run_id)
    assert len(predictions) == len(run.predictions) == 75
    assert {row["correct"] for row in predictions} == {False, True}
    assert reopened.summaries(run.run_id) == run.summaries()
    for target, counts in reopened.summaries(run.run_id).items():
        selected = [row for row in predictions if row["target"] == target]
        correct = sum(row["predicted_label"] == row["actual_label"] for row in selected)
        assert counts["accuracy"] == correct / len(selected)
        assert counts["incorrect"] == len(selected) - correct
    metadata = reopened.list_runs()[0]
    assert metadata["run_id"] == run.run_id
    assert metadata["seed"] == 1729
    assert metadata["class_spaces"]["colour"] == list(COLOUR_CLASSES)
    assert not any("probability" in key or "score" in key for row in predictions for key in row)
    with sqlite3.connect(repository.path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 2
    assert repository.count_records() == len(rows)


def test_run_ids_are_append_only_not_overwritten(stored_history):
    repository, rows = stored_history
    run = run_uniform_baseline(build_sequence(rows))
    ledger = PredictionLedger(repository)
    ledger.save_run(run)
    with pytest.raises(sqlite3.IntegrityError):
        ledger.save_run(run)
    assert len(ledger.fetch_predictions(run.run_id)) == 75
    assert len(ledger.list_runs()) == 1


@pytest.mark.parametrize(
    "corruption", ["correct", "context", "ordinal", "actual", "model", "future"]
)
def test_invalid_prediction_batch_adds_no_partial_run(stored_history, corruption):
    repository, rows = stored_history
    run = run_uniform_baseline(build_sequence(rows))
    prediction = run.predictions[0]
    if corruption == "correct":
        prediction = replace(prediction, correct=not prediction.correct)
    elif corruption == "context":
        prediction = replace(prediction, context_period_ids=("1", "2", "3", "4", "7"))
    elif corruption == "ordinal":
        prediction = replace(prediction, context_end_sequence_no=prediction.target_sequence_no)
    elif corruption == "actual":
        prediction = replace(prediction, actual_label="99", correct=False)
    elif corruption == "model":
        prediction = replace(prediction, model_name="invented_model")
    else:
        prediction = replace(prediction, target_sequence_no=0)
    corrupted = replace(run, predictions=(prediction, *run.predictions[1:]))
    ledger = PredictionLedger(repository)
    with pytest.raises(ValueError):
        ledger.save_run(corrupted)
    assert ledger.list_runs() == []
    assert ledger.fetch_predictions(run.run_id) == []


def test_storage_failure_rolls_back_every_prediction(stored_history):
    repository, rows = stored_history
    ledger = PredictionLedger(repository)
    ledger.initialize()
    with sqlite3.connect(repository.path) as connection:
        connection.execute(
            "CREATE TRIGGER reject_size BEFORE INSERT ON research_evaluation_predictions "
            "WHEN NEW.target='size' BEGIN SELECT RAISE(ABORT, 'injected failure'); END"
        )
    run = run_uniform_baseline(build_sequence(rows))
    with pytest.raises(sqlite3.DatabaseError, match="injected"):
        ledger.save_run(run)
    assert ledger.list_runs() == []
    assert ledger.fetch_predictions(run.run_id) == []


def test_changed_source_data_cannot_be_used_as_historical_actual(stored_history):
    repository, rows = stored_history
    run = run_uniform_baseline(build_sequence(rows))
    with sqlite3.connect(repository.path) as connection:
        connection.execute("UPDATE results SET number=9 WHERE period_id='1'")
    ledger = PredictionLedger(repository)
    with pytest.raises(ValueError, match="changed"):
        ledger.save_run(run)
    assert ledger.list_runs() == []


def test_predictions_for_each_target_are_required(stored_history):
    repository, rows = stored_history
    run = run_uniform_baseline(build_sequence(rows))
    truncated = replace(run, predictions=run.predictions[1:])
    ledger = PredictionLedger(repository)
    with pytest.raises(ValueError, match="every target"):
        ledger.save_run(truncated)


def test_unsupported_partial_ledger_schema_is_preserved(stored_history):
    repository, _ = stored_history
    with sqlite3.connect(repository.path) as connection:
        connection.execute("CREATE TABLE research_evaluation_meta (notes TEXT)")
    with pytest.raises(ValueError, match="unsupported"):
        PredictionLedger(repository).initialize()
    with sqlite3.connect(repository.path) as connection:
        assert (
            connection.execute("PRAGMA table_info(research_evaluation_meta)").fetchone()[1]
            == "notes"
        )


def test_reference_has_no_trained_model_outputs():
    run = run_uniform_baseline(build_sequence(history()))
    assert all(prediction.model_name == MODEL_NAME for prediction in run.predictions)
    assert "probability" not in run.__dataclass_fields__
    assert "score" not in run.__dataclass_fields__

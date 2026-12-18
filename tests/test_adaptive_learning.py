"""Phase 6B: learn only from verified systematic errors, never from validation outcomes."""

import json
import sqlite3
from datetime import UTC, datetime

import numpy as np
import pytest
from pattern_helpers import history

from wingo_ai_research.__main__ import main
from wingo_ai_research.advanced_models import unpack
from wingo_ai_research.database import HistoryRepository
from wingo_ai_research.feature_engine import CATALOGUE
from wingo_ai_research.feedback_verification import allowance, feature_checks
from wingo_ai_research.learning_models import build_rounds
from wingo_ai_research.learning_report import dashboard, render_learning_report
from wingo_ai_research.self_learning import MIN_TEST, SelfLearning, training_sequence
from wingo_ai_research.ui.learning_window import _learning

RANDOM = np.random.default_rng(8).integers(0, 10, 700).tolist()
LONG = np.random.default_rng(3).integers(0, 10, 3000).tolist()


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


def add(learning, numbers, periods=None):
    learning.repository.import_records(history(numbers, periods=periods), source_name="test")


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


# --- complete feature snapshots ------------------------------------------------------------


def test_reviews_rebuild_all_618_inputs_and_leave_out_rows_that_differ(tmp_path, capsys):
    learning = learning_on(tmp_path / "features.sqlite3", RANDOM[:300])
    learning.train()
    add(learning, RANDOM[:400])
    champion = learning.champion()["model_id"]
    # The five latest numbers are right for round 361, so the short check passes, but the
    # other 613 inputs were copied from an earlier round.
    latest = json.dumps(RANDOM[355:360][::-1])
    copy_prediction(
        learning, champion, 361, f"json_set(input_snapshot, '$.latest_numbers', json('{latest}'))"
    )
    update = learning.observe()
    # The control panel lists it with the other failed checks.
    assert update.verification["problems"] == {"feature_mismatch": 1}
    review = learning.store.reviews()[0]
    checked = review["verification"]
    assert checked["problems"] == {"feature_mismatch": 1}
    assert checked["excluded"] == 1
    assert checked["features"] == {
        "reproduced": checked["rows"] - 1,
        "unverifiable": 0,
        "differs": 1,
    }
    assert review["rounds"] == review["marker"]["checkpoint"] * 50

    assert main(["verify-feedback", "--db", str(learning.repository.path)]) == 1
    result = json.loads(capsys.readouterr().out)["verification"]
    assert result["problems"] == {"feature_mismatch": 1}
    assert result["features"] == {
        "reproduced": result["predictions"] - 1,
        "unverifiable": 0,
        "differs": 1,
    }


def test_inputs_are_rebuilt_from_the_history_stored_when_predicting(tmp_path):
    learning = learning_on(tmp_path / "late.sqlite3", RANDOM[:300])
    learning.train()
    later = [period for period in range(301, 401) if period != 340]
    add(learning, [RANDOM[period - 1] for period in later], later)
    learning.observe()
    add(learning, [RANDOM[339]], [340])  # the missing round arrives after the predictions
    learning.observe()

    store, champion = learning.store, learning.champion()["model_id"]
    sequence = training_sequence(learning.repository.fetch_records())
    rows = store.review_rows(champion, "0")
    assert feature_checks(rows, sequence, store.import_times()) == ["reproduced"] * len(rows)

    # Round 380 was predicted while period 340 was missing. Today's history gives it other
    # inputs; only the history stored at the time reproduces them.
    current = build_rounds(sequence, latest=len(sequence.items))
    index = [record.period_id for record in current.records].index("380")
    stored = next(
        row["input_snapshot"]
        for row in store.evaluations()
        if row["model_id"] == champion and row["period_id"] == "380"
    )
    archived = unpack(stored["catalogue_values"])
    assert len(archived) == len(CATALOGUE) == 618
    assert not np.array_equal(archived, current.inputs.features[index], equal_nan=True)

    # Without archived values the digest of all 618 must match; another catalogue
    # cannot be compared at all.
    row = next(row for row in rows if row["period_id"] == "380")
    tampered = {**row, "features_sha256": "0" * 64}
    older = {**row, "feature_list": "an earlier catalogue"}
    imported = store.import_times()
    assert feature_checks([tampered, older], sequence, imported) == ["differs", "unverifiable"]
    # The stored values settle a digest difference when they exist.
    assert feature_checks([tampered], sequence, imported, store.catalogue_values) == ["differs"]


# --- validation outcomes never reach training ------------------------------------------------


def second_cycle(path, numbers):
    learning = learning_on(path, numbers[:300])
    learning.train()
    add(learning, numbers[:400])
    learning.observe()  # the champion scores and reviews rounds 301-400 ...
    assert learning.store.reviews()
    learning.train(manual=False)  # ... which are the next test block
    return learning


def test_validation_outcomes_never_reach_training_or_tuning(tmp_path):
    steady = second_cycle(tmp_path / "steady.sqlite3", RANDOM)
    # Same training rounds; the test block turns into a constant number, which reviews of
    # those rounds report as systematic.
    shifted = second_cycle(tmp_path / "shifted.sqlite3", RANDOM[:300] + [7] * 100)
    assert steady.store.reviews()[0]["random_variation"]
    assert shifted.store.reviews()[0]["systematic"]

    first, second = steady.store.runs()[1], shifted.store.runs()[1]
    assert first["test_first_period"] == second["test_first_period"] == "301"
    assert first["challenger_id"] == second["challenger_id"]
    for key in ("feedback_signals", "error_learning", "drift", "model_changes"):
        assert first["details"][key] == second["details"][key], key
    for key in ("training_first_period", "training_last_period", "training_rounds"):
        assert first["details"][key] == second["details"][key], key

    # Search keys match apart from the dataset fingerprint, which includes import times.
    def searches(run):
        return {
            name: key.split("|")[:2] + key.split("|")[3:]
            for name, key in run["details"]["optimization_searches"].items()
        }

    assert searches(first) == searches(second)
    evidence = first["details"]["error_learning"]["evidence"]
    assert evidence and all(int(item["last_period"]) < 301 for item in evidence)
    a, b = steady.store.models(), shifted.store.models()
    for model_id in first["details"]["models"]:
        assert a[model_id]["checkpoint_sha256"] == b[model_id]["checkpoint_sha256"], model_id
        assert a[model_id]["settings"] == b[model_id]["settings"]


# --- learning from verified errors -----------------------------------------------------------


def test_random_variation_changes_no_setting_and_keeps_equal_chances(tmp_path):
    learning = learning_on(tmp_path / "random.sqlite3", RANDOM[:300])
    learning.train()
    for end in (400, 500):
        add(learning, RANDOM[:end])
        learning.observe()
        learning.train(manual=False)
    run = learning.store.runs()[-1]
    errors = run["details"]["error_learning"]
    sources = {item["source"] for item in errors["evidence"]}
    assert sources == {"review", "test block"}
    review = next(item for item in errors["evidence"] if item["source"] == "review")
    assert review["systematic"] == [] and int(review["last_period"]) < 401
    assert errors["causes"] == errors["adjustments"] == run["details"]["feedback_signals"] == {}
    assert "random variation" in errors["conclusion"]
    assert "not treated as a learnable cause" in errors["conclusion"]
    assert learning.champion()["model_id"] == "equal_chances-v1"

    # The dashboard, the Markdown report and the learning window say what the cycle adapted.
    report = dashboard(learning.repository)
    summary = report["adaptation"]
    assert summary["cycle"] == 3 and summary["error_learning"] == errors
    assert summary["decision"]["improved"] is False
    text = render_learning_report(report)
    assert "## Adaptive learning in cycle 3" in text
    assert errors["conclusion"] in text
    assert "no challenger beat both it and equal chances" in text
    assert _learning(summary).startswith("Cycle 3 · Verified errors stayed within random variation")


def test_systematic_errors_in_verified_reviews_adjust_the_next_search(tmp_path):
    numbers = patterned(400)
    learning = learning_on(tmp_path / "pattern.sqlite3", numbers)
    assert learning.train().status == "promoted"
    champion = learning.champion()["model_id"]
    add(learning, numbers + RANDOM[:60])
    learning.observe()  # the pattern stops: reviewed as systematic, then rolled back
    add(learning, numbers + RANDOM[:200])
    learning.observe()
    learning.train(manual=False)

    run = learning.store.runs()[-1]
    errors = run["details"]["error_learning"]
    review = next(item for item in errors["evidence"] if item["source"] == "review")
    assert review["model_id"] == champion and review["systematic"]
    assert int(review["last_period"]) < int(run["test_first_period"])
    family = champion.rpartition("-v")[0]
    assert {"overfitting", "pattern_assumption"} <= set(errors["causes"][family])
    assert "stronger smoothing also tried" in errors["adjustments"][family]
    assert run["details"]["feedback_signals"] == errors["causes"]
    assert "changed the search" in errors["conclusion"]
    # The changed search is a new search, not a cached one.
    assert "pattern_assumption" in run["details"]["optimization_searches"][family]


# --- drift and degradation -------------------------------------------------------------------


def test_drift_is_caught_early_at_a_fixed_error_budget(tmp_path):
    shifted = learning_on(tmp_path / "shifted.sqlite3", LONG[:2600])
    steady = learning_on(tmp_path / "steady.sqlite3", LONG[:2600])
    shifted.train()
    steady.train()
    wanted = int(0.1 * shifted.store.runs()[0]["details"]["training_rounds"])
    assert wanted > 100  # a long history waits longer between regular cycles

    # Steady rounds never start an early cycle, however often they are checked.
    for end in range(2610, 2600 + wanted, 10):
        add(steady, LONG[:end])
        assert steady.observe().status == "waiting", end

    numbers = LONG[:2600] + [number % 3 for number in LONG[2600:3000]]
    for end in range(2610, 2600 + wanted, 10):
        add(shifted, numbers[:end])
        update = shifted.observe()
        if update.status == "due":
            break
    assert update.causes == ("number distribution changed",)
    assert end - 2600 < wanted
    shifted.train(manual=False)
    run = shifted.store.runs()[-1]
    checks = run["details"]["early_checks"]
    drift = next(test for test in checks["tests"] if test["name"] == update.causes[0])
    assert drift["level"] == pytest.approx(allowance(drift["checkpoint"]) / 2)
    assert drift["found"] and drift["p_value"] <= drift["level"]
    assert drift["rounds"] == drift["checkpoint"] * 50
    # Only rounds before the test block were inspected; the last 50 stay unseen until tested.
    assert int(checks["inspected_before"]) == int(run["test_first_period"])
    assert run["test_rounds"] == MIN_TEST
    # Each early check spends 0.01 / (j (j + 1)): with reviews, all stay within the 5% budget.
    assert sum(allowance(k) for k in range(1, 100_000)) < 0.05


def test_a_systematic_review_of_the_champion_starts_an_early_cycle(tmp_path):
    learning = learning_on(tmp_path / "review.sqlite3", LONG[:2600])
    learning.train()
    champion = learning.champion()
    decided = int(learning.store.runs()[0]["test_last_period"])
    add(learning, LONG[:2660])
    learning.observe()
    # A verified review of the champion that ends before the inspected limit counts.
    details = {
        "marker": {
            "model_id": champion["model_id"],
            "after_period": champion["after_period"],
            "checkpoint": 99,
        },
        "first_period": "2601",
        "last_period": "2605",
        "rounds": 50,
        "allowance": allowance(99),
        "systematic": ["Number probabilities do not match outcomes"],
    }
    learning._event("review", model_id=champion["model_id"], details=details)
    sequence = training_sequence(learning.repository.fetch_records())
    periods = [int(record.period_id) for record in sequence.records]
    fresh = np.array([period > decided for period in periods])
    checks = learning._early_checks(sequence, fresh, decided, len(periods) - MIN_TEST)
    assert checks["causes"] == [
        "verified review found systematic errors: number probabilities do not match outcomes"
    ]
    # A review that reaches into the unseen rounds does not count.
    learning._event(
        "review", model_id=champion["model_id"], details={**details, "last_period": "2655"}
    )
    later = learning._early_checks(sequence, fresh, decided, len(periods) - MIN_TEST)
    assert later["causes"] == checks["causes"]
    assert all(int(test.get("last_period", 0)) < 2611 for test in later["tests"])

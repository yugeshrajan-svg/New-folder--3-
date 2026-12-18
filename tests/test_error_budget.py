"""Phase 6C: every automatic alarm about a champion shares one 5% error budget."""

import numpy as np
import pytest
from pattern_helpers import history

from wingo_ai_research.database import HistoryRepository
from wingo_ai_research.error_budget import (
    BUDGET,
    SHARES,
    budget_status,
    level,
    rollback_ratio,
)
from wingo_ai_research.feedback_verification import allowance
from wingo_ai_research.learning_report import dashboard
from wingo_ai_research.self_learning import ROLLBACK_RATIO, SelfLearning

LONG = np.random.default_rng(3).integers(0, 10, 3000).tolist()
RANDOM = np.random.default_rng(8).integers(0, 10, 700).tolist()


def learning_on(path, numbers):
    repository = HistoryRepository(path)
    repository.initialize()
    repository.import_records(history(numbers), source_name="test")
    return SelfLearning(repository)


def add(learning, numbers):
    learning.repository.import_records(history(numbers), source_name="test")


def patterned(count, seed=5, step=3, strength=0.6):
    rng = np.random.default_rng(seed)
    numbers = [0]
    for _ in range(count - 1):
        follow, other = rng.random() < strength, int(rng.integers(0, 10))
        numbers.append((numbers[-1] + step) % 10 if follow else other)
    return numbers


def test_no_number_of_checks_can_spend_more_than_five_percent():
    assert sum(SHARES.values()) == pytest.approx(BUDGET) == pytest.approx(0.05)
    for kind, share in SHARES.items():
        if kind != "rollback":
            assert sum(level(kind, j) for j in range(1, 200_000)) < share
    assert allowance(3) == pytest.approx(level("review", 3)) == pytest.approx(0.02 / 12)
    assert rollback_ratio() == ROLLBACK_RATIO == pytest.approx(100)
    with pytest.raises(ValueError):
        level("drift", 0)
    many = [
        {"tests": [{"kind": kind, "level": level(kind, j)} for kind in ("drift", "degradation")]}
        for j in range(1, 5000)
    ]
    status = budget_status(5000, many)
    assert status["spent"] < BUDGET and status["remaining"] > 0
    parts = {part["kind"]: part for part in status["parts"]}
    assert parts["drift"]["checks"] == 4999
    assert parts["drift"]["next_level"] == pytest.approx(level("drift", 5000))
    assert parts["rollback"]["spent"] == SHARES["rollback"]  # reserved: it watches every round
    assert status["bound"] == pytest.approx(BUDGET)  # however many more checks follow


def test_reviews_made_before_the_shared_budget_count_at_the_level_they_used():
    # Two reviews tested at the former 0.05 / (k (k + 1)) before Phase 6C.
    old = [0.05 / 2, 0.05 / 6]
    status = budget_status(2, [], review_levels=old)
    review = next(part for part in status["parts"] if part["kind"] == "review")
    assert review["spent"] == pytest.approx(sum(old))
    assert review["next_level"] == pytest.approx(level("review", 3))
    assert status["bound"] == pytest.approx(sum(old) + 0.02 / 3 + 0.03)
    assert status["bound"] > BUDGET
    assert "before Phase 6C" in status["summary"]


def test_each_early_check_is_stored_once_and_survives_a_restart(tmp_path):
    learning = learning_on(tmp_path / "steady.sqlite3", LONG[:2600])
    learning.train()
    wanted = int(0.1 * learning.store.runs()[0]["details"]["training_rounds"])
    ends = range(2610, 2600 + wanted, 10)
    for end in ends:
        add(learning, LONG[:end])
        assert learning.observe().status == "waiting", end
    champion = learning.champion()
    checks = learning.store.checks(champion["model_id"], champion["after_period"])
    # The last 50 new rounds stay unseen; every whole 50 before them was checked once.
    inspected = ends[-1] - 2600 - 50
    assert inspected >= 100
    assert [check["rounds"] for check in reversed(checks)] == list(range(50, inspected + 1, 50))
    for index, check in enumerate(reversed(checks), start=1):
        for test in check["tests"]:
            assert test["checkpoint"] == index
            assert test["level"] == pytest.approx(level(test["kind"], index))
            assert not test["found"]

    # A restart reads the stored checks and repeats none of them.
    restarted = SelfLearning(HistoryRepository(learning.repository.path))
    restarted.observe()
    assert len(restarted.store.checks(champion["model_id"], champion["after_period"])) == len(
        checks
    )

    budget = restarted.budget()
    assert budget["champion"] == champion["model_id"]
    parts = {part["kind"]: part for part in budget["parts"]}
    count = len(checks)
    assert parts["drift"]["checks"] == count
    assert parts["drift"]["spent"] == pytest.approx(
        sum(level("drift", j) for j in range(1, count + 1))
    )
    assert parts["drift"]["next_level"] == pytest.approx(level("drift", count + 1))
    assert budget["spent"] <= BUDGET
    # Checkpoints that were never reviewed spent nothing, so the bound can stay below 5%.
    assert budget["spent"] < budget["bound"] <= BUDGET

    # Checks are spent budget, not activity: they stay out of the event lists.
    assert all(event["kind"] != "check" for event in restarted.store.events(include_feedback=False))
    shown = dashboard(restarted.repository)
    assert all(event["event"] != "check" for event in shown["events"])
    assert shown["budget"]["parts"] == budget["parts"]


def test_a_new_champion_starts_with_its_own_budget_and_rollback_still_works(tmp_path):
    numbers = patterned(400)
    learning = learning_on(tmp_path / "pattern.sqlite3", numbers)
    assert learning.train().status == "promoted"
    promoted = learning.champion()
    evidence = learning.rollback_evidence()
    assert evidence is None or evidence["required_times_better"] == ROLLBACK_RATIO

    add(learning, numbers + RANDOM[:60])
    learning.observe()
    fallback = learning.champion()
    assert fallback["model_id"] == "equal_chances-v1" != promoted["model_id"]
    budget = learning.budget()
    assert budget["champion"] == "equal_chances-v1"
    assert budget["since_period"] == fallback["after_period"]
    assert {part["kind"]: part["checks"] for part in budget["parts"]} == {
        "review": 0,
        "drift": 0,
        "degradation": 0,
        "rollback": None,
    }
    # The champion it replaced keeps its own record.
    assert learning.store.checks(promoted["model_id"], promoted["after_period"]) == []

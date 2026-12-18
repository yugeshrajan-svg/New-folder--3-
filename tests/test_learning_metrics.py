import math

import numpy as np
import pytest
from scipy.stats import binom

from wingo_ai_research.learning_errors import DOES_NOT_EXPLAIN, EXPLAINS, FOUND, analyze_errors
from wingo_ai_research.learning_metrics import (
    LABELS,
    Scored,
    calibration,
    confusion,
    hit_distribution,
    membership_scores,
    rolling_scores,
    target_scores,
)
from wingo_ai_research.learning_models import fit_model
from wingo_ai_research.self_learning import compare, most_likely

PROFILE = fit_model.__globals__["_label_table"]
COLOURS = PROFILE(np.zeros(0, int), np.zeros(0, int), LABELS["colour"], 0)
SIZES = PROFILE(np.zeros(0, int), np.zeros(0, int), LABELS["size"], 1)


def predictions(chances, actual, past=50):
    """Scored rounds from number probabilities alone, as the models produce them."""
    chances, actual = np.asarray(chances, dtype=float), np.asarray(actual)
    probabilities = {"number": chances, "colour": chances @ COLOURS, "size": chances @ SIZES}
    return Scored(
        tuple(str(index + 1) for index in range(len(actual))),
        probabilities,
        {
            target: np.array([most_likely(row, f"{target}{i}") for i, row in enumerate(values)])
            for target, values in probabilities.items()
        },
        {
            "number": actual,
            "colour": COLOURS[actual].argmax(axis=1),
            "size": SIZES[actual].argmax(axis=1),
        },
        np.full(len(actual), past),
    )


def sure(number, chance=0.55):
    row = np.full(10, (1 - chance) / 9)
    row[number] = chance
    return row


def test_scores_match_a_hand_calculation():
    data = predictions([sure(2), sure(2)], [2, 3])
    number = target_scores(data, "number")
    assert (number["correct"], number["incorrect"], number["accuracy"]) == (1, 1, 0.5)
    assert number["log_loss"] == pytest.approx(-(math.log(0.55) + math.log(0.05)) / 2)
    hit = 0.45**2 + 9 * 0.05**2
    miss = 0.55**2 + 0.95**2 + 8 * 0.05**2
    assert number["brier"] == pytest.approx((hit + miss) / 2)
    assert number["chance_log_loss"] == pytest.approx(math.log(10))
    assert confusion(data, "number")["actual_by_predicted"][3][2] == 1
    # 2 is Small and 3 is Small: both Big/Small predictions are right.
    assert target_scores(data, "size")["correct"] == 2


def test_overlapping_colours_are_scored_separately_from_the_exact_label():
    # Predicting 2 says red. Results: 2 is red, 0 is red+violet, 5 is green+violet.
    data = predictions([sure(2)] * 3, [2, 0, 5])
    assert target_scores(data, "colour")["correct"] == 1
    members = membership_scores(data)
    assert members["predicted_colour_included"] == 2
    colours = members["colours"]
    assert [colours[name]["included"] for name in ("red", "green", "violet")] == [2, 1, 2]
    assert colours["red"]["confusion"]["said_yes_was_yes"] == 2
    assert colours["red"]["confusion"]["said_yes_was_no"] == 1
    # Red is part of 0, 2, 4, 6 and 8.
    assert colours["red"]["average_probability"] == pytest.approx(0.55 + 4 * 0.05)
    assert colours["violet"]["average_probability"] == pytest.approx(0.1)


def test_windows_use_the_newest_rounds_and_say_when_they_are_incomplete():
    data = predictions([sure(1)] * 60, [2] * 50 + [1] * 10)
    windows = {item["window"]: item for item in rolling_scores(data, "number")}
    assert list(windows) == [10, 50, 100, 500, 1000]
    assert windows[10]["accuracy"] == 1 and windows[50]["accuracy"] == pytest.approx(0.2)
    assert [item["complete"] for item in windows.values()] == [True, True, False, False, False]
    assert windows[1000]["evaluated"] == 60


def test_chance_distribution_mixes_different_probabilities():
    np.testing.assert_allclose(hit_distribution(np.full(8, 0.3)), binom.pmf(range(9), 8, 0.3))
    np.testing.assert_allclose(hit_distribution(np.array([0.1, 0.4])), [0.54, 0.42, 0.04])


def test_calibration_allows_for_noise_and_notices_overconfidence():
    rng = np.random.default_rng(4)
    stated = rng.uniform(0.1, 0.9, 400)
    fair = calibration(stated, rng.random(400) < stated)
    assert fair["verdict"] == "no miscalibration found" and fair["error"] > 0
    assert calibration(np.full(400, 0.6), rng.random(400) < 0.1)["verdict"] == "poorly calibrated"
    assert calibration(stated[:49], stated[:49] > 0.5)["verdict"] == "not enough data"


def model(name="markov_1", gain=0.2, records=5000):
    return {
        "model_name": name,
        "training_records": records,
        "training_scores": {"parameters": 90, "training_log_loss": math.log(10) - gain},
    }


def verdicts(result):
    return {finding["cause"]: finding["status"] for finding in result["findings"]}


def test_wrong_confident_patterns_are_systematic_and_fair_guesses_are_not():
    rng = np.random.default_rng(2)
    actual, training = rng.integers(0, 10, 400), rng.integers(0, 10, 2000)
    guesses = rng.integers(0, 10, 400)
    wrong = analyze_errors(
        model(),
        predictions([sure(number) for number in guesses], actual),
        training_numbers=training,
        skipped_rounds=0,
    )
    for cause in ("pattern_assumption", "overfitting", "calibration"):
        assert verdicts(wrong)[cause] == FOUND, cause
    assert verdicts(wrong)["distribution_change"] == "not found"
    assert verdicts(wrong)["random_variation"] == EXPLAINS

    fair = analyze_errors(
        model("equal_chances", 0.0),
        predictions(np.full((400, 10), 0.1), actual),
        training_numbers=training,
        skipped_rounds=0,
    )
    assert fair["systematic"] == ["class_imbalance"]  # violet mixes are never likeliest
    assert "no learnable cause" in fair["conclusion"]


def test_a_changed_distribution_is_found_and_small_samples_say_so():
    rng = np.random.default_rng(3)
    # Only 0 to 4 come up any more, so always saying 2 is right twice as often as chance.
    changed = predictions([sure(2)] * 300, rng.integers(0, 5, 300))
    result = analyze_errors(
        model(), changed, training_numbers=rng.integers(0, 10, 2000), skipped_rounds=4
    )
    assert verdicts(result)["distribution_change"] == FOUND
    assert verdicts(result)["random_variation"] == DOES_NOT_EXPLAIN
    few = analyze_errors(
        model(records=30),
        changed.last(20),
        training_numbers=rng.integers(0, 10, 30),
        skipped_rounds=4,
    )
    assert verdicts(few)["training_records"] == FOUND
    for cause in ("pattern_assumption", "overfitting", "distribution_change", "calibration"):
        assert verdicts(few)[cause] == "not enough data", cause


def test_promotion_needs_fit_size_and_certainty_together():
    rng = np.random.default_rng(1)
    flat = np.full(400, 2.3)
    assert compare(flat, flat - 0.05 + rng.normal(0, 0.1, 400), 0.025)["improved"]
    tiny = compare(np.full(5000, 2.3), np.full(5000, 2.295), 0.025)
    assert tiny["times_better"] > 40 and not tiny["improved"]
    lucky = flat.copy()
    lucky[:10] -= 1.5  # ten lucky rounds, nothing elsewhere
    assert compare(flat, lucky, 0.0001)["improved"] is False
    assert not compare(flat, flat + 0.01, 0.025)["improved"]

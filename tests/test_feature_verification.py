import json

import numpy as np
import pytest
from pattern_helpers import history, sequence

from wingo_ai_research.feature_engine import compute_features, dataset_features
from wingo_ai_research.feature_verification import (
    OUTCOMES,
    confidence_intervals,
    feature_screen,
    verify_features,
    wilson_interval,
)
from wingo_ai_research.pattern_analysis import CONSISTENT, NOT_ENOUGH, UNUSUAL
from wingo_ai_research.research_sequence import build_sequence
from wingo_ai_research.statistics import analyze_history


def random_sequence(seed, lengths=(20, 30, 23, 11, 39)):
    """Independent uniform results in unbroken runs separated by missing periods."""
    rng = np.random.default_rng(seed)
    periods, start = [], 1
    for length in lengths:
        periods += range(start, start + length)
        start += length + 5
    return sequence(rng.integers(0, 10, len(periods)).tolist(), periods=periods)


def alternating_sequence(seed, keep=0.95):
    """Big and Small strongly alternate; the digit within each half is random."""
    rng = np.random.default_rng(seed)
    big, numbers = False, []
    for _ in range(120):
        big = not big if rng.random() < keep else big
        numbers.append(int(rng.integers(0, 5)) + 5 * big)
    return sequence(numbers)


def test_wilson_interval_matches_published_example():
    # Newcombe (1998), 81 of 263: 0.2553 to 0.3662
    low, high = wilson_interval(81, 263, 0.95)
    assert (low, high) == pytest.approx((0.2553, 0.3662), abs=5e-5)
    assert wilson_interval(0, 0, 0.95) is None
    assert wilson_interval(0, 20, 0.95)[0] == 0


def test_confidence_intervals_cover_every_label_and_membership():
    rows = history([0, 5, 2, 2, 9, 1, 7, 3, 8, 4] * 6)
    intervals = {(item["field"], item["label"]): item for item in confidence_intervals(rows)}
    assert len(intervals) == 10 + 5 + 3 + 2
    # 0 is red and violet, so membership red counts it while exact red does not.
    assert intervals["exact_colour", "red"]["count"] == 24
    assert intervals["colour_membership", "red"]["count"] == 30
    assert intervals["colour_membership", "red"]["reference"] == 0.5
    assert intervals["colour_membership", "violet"]["count"] == 12
    assert intervals["colour_membership", "violet"]["reference"] == 0.2
    for item in intervals.values():
        low, high = item["interval_95"]
        wide_low, wide_high = item["simultaneous_95"]
        assert wide_low <= low <= item["share"] <= high <= wide_high
    assert intervals["number", "2"]["reference_inside"] is True


def test_intervals_flag_a_share_far_from_the_reference():
    intervals = confidence_intervals(history([2] * 60 + list(range(10))))
    two = next(item for item in intervals if (item["field"], item["label"]) == ("number", "2"))
    assert two["reference_inside"] is False
    assert all(item["share"] is None for item in confidence_intervals([]))


def test_screen_uses_the_training_set_rows_and_features():
    result = feature_screen(random_sequence(1), level=10, reorderings=19, seed=1)
    assert result["rows"] == 10 + 20 + 13 + 1 + 29
    assert result["features"] == len(dataset_features(10)) == 229
    assert len(OUTCOMES) == 14
    assert result["status"] == "performed"
    assert result["pairs_tested"] + result["pairs_without_enough_variation"] == (
        result["columns"] * len(OUTCOMES)
    )


def test_screen_correlation_matches_a_direct_calculation():
    data = random_sequence(3, lengths=(80, 60))
    result = feature_screen(data, level=10, reorderings=19, seed=1)
    position = {name: index for index, name in enumerate(result["feature_names"])}
    columns = dataset_features(10)
    values = np.concatenate([compute_features(segment)[10:] for segment in data.segments])
    big = np.concatenate([[row.size == "big" for row in s[10:]] for s in data.segments])
    for name in ("lag_1_number", "share_number_3_w10", "streak_size_w10", "entropy_number_w5"):
        pair = next(
            item
            for item in result["pairs"]
            if item["feature"] == name and item["outcome"] == "next is Big"
        )
        expected = np.corrcoef(values[:, columns[position[name]]], big)[0, 1]
        assert pair["correlation"] == pytest.approx(expected, abs=1e-9)


def test_screen_is_the_same_when_calculated_in_parts(monkeypatch):
    data = random_sequence(5, lengths=(140, 60))
    whole = feature_screen(data, level=20, reorderings=19, seed=2)
    monkeypatch.setattr("wingo_ai_research.feature_verification.CHUNK", 17)
    parts = feature_screen(data, level=20, reorderings=19, seed=2)
    assert len(whole["pairs"]) == len(parts["pairs"])
    for first, second in zip(whole["pairs"], parts["pairs"], strict=True):
        assert first["correlation"] == pytest.approx(second["correlation"], abs=1e-9)
        assert first["adjusted_p_value"] == second["adjusted_p_value"]


def test_screen_finds_a_planted_dependency():
    result = feature_screen(alternating_sequence(4), level=10, reorderings=199, seed=1)
    strongest = result["pairs"][0]
    assert strongest["verdict"] == UNUSUAL
    assert strongest["adjusted_p_value"] == pytest.approx(1 / 200)
    flagged = {item["feature"] for item in result["pairs"] if item["verdict"] == UNUSUAL}
    assert "lag_1_size" in flagged
    assert result["unusual"] == sum(item["verdict"] == UNUSUAL for item in result["pairs"])


def test_adjustment_is_never_weaker_than_the_single_test():
    result = feature_screen(random_sequence(6), level=10, reorderings=99, seed=3)
    for item in result["pairs"]:
        assert item["adjusted_p_value"] >= item["p_value"] - 1e-12
    # Uncorrected, pure noise always has pairs that look unusual.
    assert sum(item["p_value"] < 0.05 for item in result["pairs"]) > 20


def test_pure_noise_is_rarely_flagged():
    flagged = sum(
        feature_screen(random_sequence(seed), level=10, reorderings=59, seed=seed)["unusual"] > 0
        for seed in range(100, 130)
    )
    # 5% is allowed by design: 30 noise histories give more than 5 alarms about 1 time in 300.
    assert flagged <= 5


@pytest.mark.parametrize("numbers", [[], [3], list(range(10)) * 2 + [1] * 9])
def test_too_little_history_is_not_tested(numbers):
    result = feature_screen(sequence(numbers), level=10, reorderings=19, seed=1)
    assert result["status"] == "not_applicable"
    assert result["verdict"] == NOT_ENOUGH
    assert "20" in result["reason"]
    assert result["pairs"] == []


def test_constant_history_has_nothing_to_test():
    result = feature_screen(sequence([4] * 80), level=10, reorderings=19, seed=1)
    assert result["status"] == "not_applicable"
    assert result["pairs_tested"] == 0


def test_full_report_reuses_existing_tests():
    data = random_sequence(11)
    report = verify_features(data, level=10, reorderings=39, seed=5, permutations=199)
    json.dumps(report)  # the report is saved as JSON
    tests = {item["id"]: item for item in report["standard_tests"]}
    phase2 = {item["id"]: item for item in analyze_history(data)["randomness_tests"]["tests"]}
    assert set(phase2) <= set(tests)
    for key, item in phase2.items():
        assert tests[key]["p_value"] == item["p_value"]
        assert tests[key]["adjusted_p_value"] == item["holm_adjusted_p_value"]
    assert {"number:markov:1", "colour:markov:2", "size:autocorrelation:any_lag"} <= set(tests)
    assert {item["verdict"] for item in tests.values()} <= {UNUSUAL, CONSISTENT, NOT_ENOUGH}
    baseline = {item["target"]: item for item in report["random_baseline"]["targets"]}
    assert baseline["number"]["chance_rate"] == 0.1
    assert baseline["colour"]["chance_rate"] == 0.25
    assert baseline["size"]["total"] == 73
    low, high = baseline["size"]["interval_95"]
    assert low <= baseline["size"]["accuracy"] <= high
    assert "not" in report["interpretation"]


def test_report_is_reproducible():
    data = random_sequence(12)
    settings = {"level": 10, "reorderings": 19, "seed": 5, "permutations": 99}
    assert verify_features(data, **settings) == verify_features(data, **settings)


def test_settings_are_validated():
    data = random_sequence(1)
    with pytest.raises(ValueError, match="context level"):
        feature_screen(data, level=7, reorderings=19, seed=1)
    with pytest.raises(ValueError, match="reorderings"):
        feature_screen(data, level=10, reorderings=0, seed=1)
    with pytest.raises(ValueError, match="seed"):
        feature_screen(data, level=10, reorderings=19, seed=-1)


def test_too_few_reorderings_are_reported():
    report = verify_features(random_sequence(2), level=10, reorderings=9, seed=1, permutations=99)
    assert any("too few" in warning for warning in report["warnings"])


def test_verification_never_joins_segments():
    """Moving a segment later in time cannot change a within-segment screen."""
    numbers = np.random.default_rng(9).integers(0, 10, 80).tolist()
    near = build_sequence(history(numbers, periods=[*range(1, 41), *range(42, 82)]), order="period")
    far = build_sequence(
        history(numbers, periods=[*range(1, 41), *range(900, 940)]), order="period"
    )
    first = feature_screen(near, level=10, reorderings=19, seed=1)
    second = feature_screen(far, level=10, reorderings=19, seed=1)
    assert first["pairs"] == second["pairs"]
    assert first["rows"] == 60

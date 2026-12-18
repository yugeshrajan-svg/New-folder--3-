import json

import numpy as np
import pytest
from pattern_helpers import history, sequence

from wingo_ai_research.domain import ResultRecord
from wingo_ai_research.pattern_analysis import analyze_patterns


def by_id(report):
    return {item["id"]: item for item in report["hypotheses"]}


def test_report_is_deterministic_json_safe_and_covers_every_requested_analysis():
    numbers = np.random.default_rng(11).integers(0, 10, 130).tolist()
    periods = [*range(1, 61), *range(70, 140)]
    rows = history(numbers, periods=periods)
    first = analyze_patterns(rows, permutations=199)
    assert first == analyze_patterns(list(reversed(rows)), permutations=199)
    json.dumps(first, allow_nan=False)
    assert list(first["windows"]) == ["5", "10", "20", "50", "100", "500", "all"]
    assert first["windows"]["500"]["status"]["label"].startswith("INCOMPLETE · 130 of 500")
    assert first["windows"]["100"]["status"]["spans_missing_periods"]
    assert not first["windows"]["50"]["status"]["spans_missing_periods"]
    for field in ("number", "colour", "size"):
        assert set(first["windows"]["all"]["order_patterns"][field]["shapes"]) == {
            "ABAB",
            "AABB",
            "ABB",
            "ABBB",
        }
        for section in (
            "repeating_sequences",
            "dragon_streaks",
            "markov",
            "bayesian",
            "autocorrelation",
            "entropy",
            "drift",
        ):
            assert field in first[section]
        families = {h["family"] for h in first["hypotheses"] if h["field"] == field}
        assert families == {
            "shape",
            "repeat",
            "mirror",
            "streak",
            "autocorrelation",
            "markov",
            "drift",
        }


def test_planted_alternation_is_flagged_but_still_called_unverified():
    rng = np.random.default_rng(2)
    numbers = [int(rng.integers(0, 5)) + (5 if i % 2 else 0) for i in range(120)]
    report = analyze_patterns(history(numbers), permutations=1999)
    item = by_id(report)["size:shape:ABAB"]
    assert item["observed"] == 117
    assert item["holm_adjusted_p_value"] < 0.05
    assert item["verdict"] == "unusual in this sample · unverified hypothesis"
    assert by_id(report)["size:markov:1"]["verdict"].startswith("unusual")
    assert report["hypothesis_summary"]["unusual"] >= 2


def test_planted_shift_is_found_by_drift_not_by_order_tests():
    rng = np.random.default_rng(4)
    numbers = rng.integers(0, 5, 60).tolist() + rng.integers(5, 10, 60).tolist()
    periods = [*range(1, 61), *range(100, 160)]
    report = analyze_patterns(history(numbers, periods=periods), permutations=1999)
    assert by_id(report)["size:drift:change_point"]["verdict"].startswith("unusual")
    assert report["drift"]["size"]["change_point"]["first_period_after"] == "100"
    # Each segment is constant, so no reordering inside it can change any count.
    assert by_id(report)["size:shape:ABAB"]["status"] == "not_applicable"


def test_random_histories_are_rarely_flagged():
    flagged = 0
    for seed in range(12):
        numbers = np.random.default_rng(seed).integers(0, 10, 123).tolist()
        report = analyze_patterns(history(numbers), permutations=1999)
        flagged += report["hypothesis_summary"]["unusual"] > 0
    assert flagged <= 2


def test_gaps_remove_every_cross_segment_comparison():
    report = analyze_patterns(sequence([1, 8] * 15, periods=range(1, 60, 2)), permutations=99)
    everything = report["windows"]["all"]
    assert everything["status"]["breaks"] == 29
    for field in ("number", "colour", "size"):
        assert set(everything["order_patterns"][field]["shapes"].values()) == {0}
        assert everything["order_patterns"][field]["longest_streak"] == 1
        assert report["markov"][field]["first_order"]["transitions"] == 0
    assert all(lag["pairs"] == 0 for lag in report["autocorrelation"]["size"]["lags"])


@pytest.mark.parametrize("count", [0, 1, 4])
def test_tiny_histories_report_not_enough_data(count):
    report = analyze_patterns(history([1, 2, 3, 4][:count]), permutations=99)
    json.dumps(report, allow_nan=False)
    assert {item["status"] for item in report["hypotheses"]} == {"not_applicable"}
    assert {item["verdict"] for item in report["hypotheses"]} == {"not enough data"}
    assert report["hypothesis_summary"]["tested"] == 0


def test_labels_outside_the_profile_have_no_assumed_reference():
    rows = history([1, 2, 3])
    rows.append(
        ResultRecord("4", 4, "violet", "big", rows[0].timestamp, timestamp_kind="collection")
    )
    report = analyze_patterns(rows, permutations=99)
    assert report["bayesian"]["colour"]["bayes_factor_for_reference"] is None
    assert report["bayesian"]["number"]["bayes_factor_for_reference"] is not None
    assert any("standard-0-9" in warning for warning in report["warnings"])


def test_too_few_reorderings_are_called_out():
    numbers = np.random.default_rng(1).integers(0, 10, 60).tolist()
    report = analyze_patterns(history(numbers), permutations=99)
    assert any("reorderings" in warning for warning in report["warnings"])


@pytest.mark.parametrize(
    "options",
    [{"permutations": 0}, {"permutations": True}, {"seed": 1.5}, {"dragon_length": 1}],
)
def test_invalid_settings_are_refused(options):
    with pytest.raises(ValueError):
        analyze_patterns(history([1, 2, 3]), **options)

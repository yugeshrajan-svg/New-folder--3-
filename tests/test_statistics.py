import builtins
import itertools
import json
from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest

from wingo_ai_research.domain import ResultRecord
from wingo_ai_research.statistics import (
    _binary_runs_test,
    _holm_adjust,
    _runs_distribution,
    analyze_history,
)


def records(values, *, periods=None, sizes=None, colours=None, source="history.csv"):
    periods = periods or [str(index + 1) for index in range(len(values))]
    return [
        ResultRecord(
            period_id=period,
            number=number,
            colour=colours[index] if colours else ("red" if number % 2 == 0 else "green"),
            size=sizes[index] if sizes else ("big" if number >= 5 else "small"),
            timestamp=datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=index),
            data_source=source,
            timestamp_kind="collection",
        )
        for index, (period, number) in enumerate(zip(periods, values, strict=False))
    ]


def test_frequency_categories_membership_and_all_hot_cold_ties():
    rows = records(
        [0, 0, 1, 1, 5], colours=["red+violet", "red+violet", "green", "green", "green+violet"]
    )
    report = analyze_history(rows)
    assert report["frequencies"]["number"]["0"] == {"count": 2, "proportion": 2 / 5}
    assert len(report["frequencies"]["number"]) == 10
    assert report["frequencies"]["colour"]["violet"]["count"] == 0
    assert report["frequencies"]["colour_membership"]["violet"]["count"] == 3
    assert sum(entry["count"] for entry in report["frequencies"]["colour"].values()) == 5
    assert report["hot_cold"]["hot_numbers"] == [0, 1]
    assert report["hot_cold"]["cold_numbers"] == [2, 3, 4, 6, 7, 8, 9]
    assert report["frequencies"]["size"]["big"]["count"] == 1


def test_gaps_never_connect_streaks_patterns_or_transitions():
    report = analyze_history(
        records(
            [1, 1, 1, 1],
            periods=["1", "2", "4", "5"],
            colours=["green"] * 4,
        )
    )
    assert report["sequence"]["segment_count"] == 2
    assert report["sequence"]["missing_periods"] == 1
    assert report["sequence"]["contiguous_pairs"] == 2
    assert report["transitions"]["number"]["pair_count"] == 2
    assert report["transitions"]["number"]["counts"]["1"]["1"] == 2
    assert report["streaks"]["colour"]["longest"] == 2
    assert report["patterns"]["colour"]["AAAA"]["count"] == 0
    assert report["patterns"]["colour"]["four_round_windows"] == 0


def test_source_changes_are_conservative_sequence_boundaries():
    rows = records([1, 1], source="source1.csv") + records(
        [1, 1], periods=["3", "4"], source="source2.csv"
    )
    report = analyze_history(rows)
    assert report["sequence"]["source_boundaries"] == 1
    assert report["streaks"]["colour"]["longest"] == 2
    assert report["transitions"]["number"]["pair_count"] == 2


def test_transition_proportions_have_observed_support_and_null_empty_rows():
    report = analyze_history(records([0, 1, 0, 2]))["transitions"]["number"]
    assert report["counts"]["0"]["1"] == report["counts"]["0"]["2"] == 1
    assert report["source_support"]["0"] == 2
    assert report["empirical_conditional_proportions"]["0"]["1"] == 0.5
    assert sum(report["empirical_conditional_proportions"]["0"].values()) == 1
    assert all(value is None for value in report["empirical_conditional_proportions"]["2"].values())
    assert "not calibrated" in report["interpretation"]


def test_patterns_separate_abab_aabb_aaaa_and_count_overlapping_windows():
    report = analyze_history(records([0, 1, 0, 1, 0, 1]))["patterns"]["number"]
    assert report["four_round_windows"] == 3
    assert report["ABAB"]["count"] == 3
    assert report["AABB"]["count"] == report["AAAA"]["count"] == 0
    report = analyze_history(records([1, 1, 2, 2]))["patterns"]["number"]
    assert report["AABB"]["count"] == 1
    assert report["AAAA"]["count"] == 0
    report = analyze_history(records([1, 1, 1, 1]))["patterns"]["number"]
    assert report["AAAA"]["count"] == 1
    assert report["ABAB"]["count"] == report["AABB"]["count"] == 0


def test_empty_report_is_json_serializable_without_invented_probabilities():
    report = analyze_history([])
    assert report["record_count"] == 0
    assert report["hot_cold"]["hot_numbers"] == []
    assert all(value["proportion"] is None for value in report["frequencies"]["number"].values())
    assert report["streaks"]["colour"]["longest"] == 0
    assert report["transitions"]["number"]["pair_count"] == 0
    assert all(test["p_value"] is None for test in report["randomness_tests"]["tests"])
    json.dumps(report, allow_nan=False)


def test_collection_times_do_not_claim_verified_chronology():
    report = analyze_history(records([1, 2, 3]))
    assert report["sequence"]["chronology_verified"] is False
    assert report["sequence"]["warnings"]
    with pytest.raises(ValueError):
        analyze_history(records([1, 2]), order="event")


def test_duplicate_period_aliases_are_not_analyzed_as_independent_rounds():
    with pytest.raises(ValueError):
        analyze_history(records([1, 2], periods=["001", "1"]))


@pytest.mark.parametrize("n", range(1, 9))
def test_exact_runs_distribution_matches_exhaustive_binary_permutations(n):
    for ones in range(n + 1):
        runs = Counter()
        for sequence in itertools.product((0, 1), repeat=n):
            if sum(sequence) == ones:
                runs[1 + sum(a != b for a, b in zip(sequence, sequence[1:], strict=False))] += 1
        total = sum(runs.values())
        actual = _runs_distribution(ones, n - ones)
        assert sum(actual.values()) == pytest.approx(1)
        assert actual == pytest.approx({run: count / total for run, count in runs.items()})


def test_segmented_runs_exact_tail_matches_bruteforce_convolution():
    segments = (
        tuple(records([0, 5, 0, 5], sizes=["small", "big", "small", "big"])),
        tuple(records([0, 0, 5], sizes=["small", "small", "big"])),
    )
    report = _binary_runs_test(segments)
    counts = Counter()
    for first in itertools.product((0, 1), repeat=4):
        if sum(first) != 2:
            continue
        for second in itertools.product((0, 1), repeat=3):
            if sum(second) != 1:
                continue
            total_runs = sum(
                1 + sum(a != b for a, b in zip(s, s[1:], strict=False)) for s in (first, second)
            )
            counts[total_runs] += 1
    total = sum(counts.values())
    expected = sum(run * count / total for run, count in counts.items())
    variance = sum((run - expected) ** 2 * count / total for run, count in counts.items())
    observed = report["observed_runs"]
    p_value = sum(
        count / total
        for run, count in counts.items()
        if abs(run - expected) + 1e-12 >= abs(observed - expected)
    )
    assert report["status"] == "performed"
    assert report["expected_runs"] == pytest.approx(expected)
    assert report["conditional_variance"] == pytest.approx(variance)
    assert report["p_value"] == pytest.approx(p_value)


def test_degenerate_and_large_runs_do_not_get_fabricated_pvalues():
    report = _binary_runs_test((tuple(records([1] * 20)),))
    assert report["status"] == "not_applicable"
    assert report["p_value"] is None
    large = _binary_runs_test((tuple(records([0, 5] * 501)),))
    assert large["status"] == "not_applicable"
    assert large["p_value"] is None
    assert "bounded" in large["reason"]


def test_known_uniform_sample_and_exact_binomial_pvalues():
    report = analyze_history(records(list(range(10)) * 10))
    tests = {test["id"]: test for test in report["randomness_tests"]["tests"]}
    assert tests["number_uniform_chi_square"]["statistic"] == 0
    assert tests["number_uniform_chi_square"]["p_value"] == 1
    assert tests["size_fair_binomial"]["p_value"] == 1
    assert all(test["holm_adjusted_p_value"] is not None for test in tests.values())


def test_small_samples_mark_chi_square_not_applicable():
    report = analyze_history(records([1, 2, 3]))
    chi = report["randomness_tests"]["tests"][0]
    assert chi["status"] == "not_applicable"
    assert chi["p_value"] is None


def test_holm_adjustment_is_monotone_and_excludes_unperformed_tests():
    tests = [
        {"status": "performed", "p_value": 0.02},
        {"status": "performed", "p_value": 0.01},
        {"status": "performed", "p_value": 0.9},
        {"status": "not_applicable", "p_value": None},
    ]
    _holm_adjust(tests, 0.05)
    assert [test["holm_adjusted_p_value"] for test in tests] == [0.04, 0.03, 0.9, None]
    assert tests[0]["reject_null_after_holm"] is True
    assert tests[2]["reject_null_after_holm"] is False
    assert "randomness is not established" in tests[2]["conclusion"]


def test_descriptive_stats_survive_missing_optional_scipy(monkeypatch):
    original = builtins.__import__

    def unavailable(name, *args, **kwargs):
        if name == "scipy.stats":
            raise ImportError("test missing scipy")
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", unavailable)
    report = analyze_history(records([1, 1, 2]))
    assert report["frequencies"]["number"]["1"]["count"] == 2
    assert report["randomness_tests"]["tests"][0]["status"] == "dependency_unavailable"
    assert report["randomness_tests"]["tests"][1]["status"] == "dependency_unavailable"


@pytest.mark.parametrize("value", [0, 1, -0.1, 1.1, True, "0.05", float("nan")])
def test_invalid_significance_rejected(value):
    with pytest.raises(ValueError):
        analyze_history([], significance=value)


def test_seed_validation_rejects_boolean():
    with pytest.raises(ValueError, match="seed"):
        analyze_history([], seed=True)

"""Gap-aware descriptive statistics and limited, explicitly named null tests.

All transition proportions describe this sample. They are neither calibrated
predictions nor verified probabilities of a future game. No missing result is
imputed and every sequential calculation stays inside a sequence segment.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable
from itertools import groupby

from .domain import ResultRecord
from .research_sequence import SequenceReport, build_sequence

COLOUR_LABELS = ("red", "green", "violet", "red+violet", "green+violet")
SIZE_LABELS = ("small", "big")
TEST_REFERENCES = {
    "chi_square": "https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.chisquare.html",
    "binomial": "https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.binomtest.html",
    "runs": "https://www.itl.nist.gov/div898/handbook/eda/section3/eda35d.htm",
}
# Exact convolution is intentionally bounded; large histories still get their
# descriptive statistics without unbounded quadratic inference work.
MAX_EXACT_RUNS_RECORDS = 1000


def _frequency(values: Iterable, labels: Iterable) -> dict:
    counts = Counter(values)
    total = sum(counts.values())
    return {
        str(label): {"count": counts[label], "proportion": counts[label] / total if total else None}
        for label in labels
    }


def _streaks(segments: tuple, field: str) -> dict:
    runs = []
    length_counts: Counter = Counter()
    for segment_id, segment in enumerate(segments):
        for value, grouped in groupby(segment, key=lambda row: getattr(row, field)):
            rows = list(grouped)
            length_counts[len(rows)] += 1
            runs.append(
                {
                    "value": value,
                    "length": len(rows),
                    "start_period": rows[0].period_id,
                    "end_period": rows[-1].period_id,
                    "segment_id": segment_id,
                }
            )
    longest = max((run["length"] for run in runs), default=0)
    longest_runs = [run for run in runs if run["length"] == longest]
    return {
        "longest": longest,
        "longest_streaks": longest_runs[:20],
        "longest_streaks_truncated": len(longest_runs) > 20,
        "streak_count": len(runs),
        "length_counts": {str(length): count for length, count in sorted(length_counts.items())},
        "definition": "Maximal equal-label run; a missing period or source boundary ends the run.",
    }


def _patterns(segments: tuple, field: str) -> dict:
    counts = {"ABAB": 0, "AABB": 0, "AAAA": 0}
    examples = {pattern: [] for pattern in counts}
    repeated_pairs = windows = 0
    ngrams = {width: Counter() for width in (2, 3, 4)}
    for segment in segments:
        values = [getattr(row, field) for row in segment]
        repeated_pairs += sum(
            first == second for first, second in zip(values, values[1:], strict=False)
        )
        for width, counter in ngrams.items():
            for start in range(len(values) - width + 1):
                counter[tuple(values[start : start + width])] += 1
        for start in range(len(values) - 3):
            a, b, c, d = values[start : start + 4]
            windows += 1
            pattern = (
                "AAAA"
                if a == b == c == d
                else "ABAB"
                if a == c and b == d and a != b
                else "AABB"
                if a == b and c == d and a != c
                else None
            )
            if pattern is not None:
                counts[pattern] += 1
                if len(examples[pattern]) < 10:
                    examples[pattern].append(
                        {
                            "values": [a, b, c, d],
                            "start_period": segment[start].period_id,
                            "end_period": segment[start + 3].period_id,
                        }
                    )
    frequent = {}
    for width, counter in ngrams.items():
        repeated = [
            {"values": list(values), "count": count}
            for values, count in sorted(counter.items(), key=lambda item: (-item[1], item[0]))
            if count >= 2
        ]
        frequent[str(width)] = {"patterns": repeated[:20], "truncated": len(repeated) > 20}
    return {
        "four_round_windows": windows,
        "ABAB": {"count": counts["ABAB"], "examples": examples["ABAB"]},
        "AABB": {"count": counts["AABB"], "examples": examples["AABB"]},
        "AAAA": {"count": counts["AAAA"], "examples": examples["AAAA"]},
        "adjacent_equal_pairs": repeated_pairs,
        "repeated_ngrams": frequent,
        "definition": (
            "Four-round windows may overlap. A and B must differ in ABAB/AABB; "
            "AAAA is counted separately. N-grams need at least two occurrences. "
            "Every window consists of observed consecutive numeric periods within one segment."
        ),
    }


def _transitions(segments: tuple, field: str, labels: tuple) -> dict:
    counts = {str(first): {str(second): 0 for second in labels} for first in labels}
    total = 0
    for segment in segments:
        for first, second in zip(segment, segment[1:], strict=False):
            counts[str(getattr(first, field))][str(getattr(second, field))] += 1
            total += 1
    probabilities = {}
    support = {}
    for first, row in counts.items():
        support[first] = sum(row.values())
        probabilities[first] = {
            second: count / support[first] if support[first] else None
            for second, count in row.items()
        }
    return {
        "labels": [str(value) for value in labels],
        "pair_count": total,
        "counts": counts,
        "source_support": support,
        "empirical_conditional_proportions": probabilities,
        "interpretation": (
            "Observed next-label relative frequencies within contiguous segments. "
            "These are retrospective estimates, not calibrated or verified future probabilities. "
            "A row without observed outgoing transitions contains null values."
        ),
    }


def _choose(n: int, k: int) -> int:
    return math.comb(n, k) if 0 <= k <= n else 0


def _runs_distribution(first_count: int, second_count: int) -> dict[int, float]:
    """Exact conditional distribution of binary runs, given label counts.

    For 2k runs, two starting-label arrangements each have k runs of each
    label. For 2k+1 runs, the starting/ending label has k+1 runs. Counts are
    positive compositions into runs divided by C(n1+n2,n1).
    """
    if first_count == 0 or second_count == 0:
        return {1: 1.0}
    denominator = math.comb(first_count + second_count, first_count)
    distribution = {}
    for k in range(1, min(first_count, second_count) + 1):
        ways = 2 * _choose(first_count - 1, k - 1) * _choose(second_count - 1, k - 1)
        if ways:
            distribution[2 * k] = ways / denominator
    for k in range(0, min(first_count, second_count) + 1):
        ways = _choose(first_count - 1, k) * _choose(second_count - 1, k - 1) + _choose(
            first_count - 1, k - 1
        ) * _choose(second_count - 1, k)
        if ways:
            distribution[2 * k + 1] = ways / denominator
    return distribution


def _binary_runs_test(segments: tuple) -> dict:
    observed = 0
    mean = variance = 0.0
    counts = []
    total = sum(len(segment) for segment in segments)
    for segment in segments:
        n = len(segment)
        if not n:
            continue
        big = sum(row.size == "big" for row in segment)
        small = n - big
        observed += 1 + sum(a.size != b.size for a, b in zip(segment, segment[1:], strict=False))
        mean += 1 + 2 * big * small / n
        if n > 1:
            variance += 2 * big * small * (2 * big * small - n) / (n * n * (n - 1))
        counts.append((big, small))
    report = {
        "id": "segmented_size_runs",
        "name": "Gap-aware conditional binary runs test",
        "null_hypothesis": (
            "Within each observed contiguous segment, Big/Small labels have random ordering "
            "conditional on that segment's Big/Small counts; segments are permuted independently."
        ),
        "observed_runs": observed,
        "expected_runs": mean,
        "conditional_variance": variance,
        "segments": len(counts),
        "sample_size": total,
        "statistic": (observed - mean) / math.sqrt(variance) if variance > 0 else None,
        "statistic_name": "standardized runs deviation (descriptive; p-value is exact)",
        "reference": TEST_REFERENCES["runs"],
    }
    if variance <= 0:
        return {
            **report,
            "status": "not_applicable",
            "p_value": None,
            "reason": "The conditional runs count has zero variance; no random ordering remains.",
        }
    if total > MAX_EXACT_RUNS_RECORDS:
        return {
            **report,
            "status": "not_applicable",
            "p_value": None,
            "reason": (
                f"Exact convolution is bounded to {MAX_EXACT_RUNS_RECORDS} records. "
                "No unsupported large-sample p-value is substituted."
            ),
        }
    distribution = {0: 1.0}
    for big, small in counts:
        combined: dict[int, float] = {}
        for previous, previous_probability in distribution.items():
            for runs, probability in _runs_distribution(big, small).items():
                combined[previous + runs] = combined.get(previous + runs, 0.0) + (
                    previous_probability * probability
                )
        distribution = combined
    distance = abs(observed - mean)
    p_value = min(
        1.0,
        sum(
            probability
            for runs, probability in distribution.items()
            if abs(runs - mean) + 1e-12 >= distance
        ),
    )
    return {
        **report,
        "status": "performed",
        "p_value": p_value,
        "method": (
            "Exact per-segment binary-run distributions, convolved across segments. "
            "Two-sided tail uses absolute deviation from the conditional expected total runs."
        ),
    }


def _holm_adjust(tests: list[dict], significance: float) -> None:
    performed = sorted(
        (test for test in tests if test["status"] == "performed"), key=lambda test: test["p_value"]
    )
    previous = 0.0
    for index, test in enumerate(performed):
        adjusted = max(previous, min(1.0, (len(performed) - index) * test["p_value"]))
        previous = adjusted
        test["holm_adjusted_p_value"] = adjusted
        test["reject_null_after_holm"] = adjusted < significance
        test["conclusion"] = (
            "Reject this specified null at the chosen family-wise significance level."
            if adjusted < significance
            else (
                "Insufficient evidence to reject this specified null; "
                "randomness is not established."
            )
        )
    for test in tests:
        if test["status"] != "performed":
            test["holm_adjusted_p_value"] = None
            test["reject_null_after_holm"] = None


def _randomness_tests(records: tuple, segments: tuple, significance: float) -> dict:
    number_counts = Counter(row.number for row in records)
    big = sum(row.size == "big" for row in records)
    n = len(records)
    chi_square = {
        "id": "number_uniform_chi_square",
        "name": "Number uniformity chi-square test",
        "sample_size": n,
        "degrees_of_freedom": 9,
        "null_hypothesis": (
            "Observed numbers are independent draws from a uniform 0–9 distribution."
        ),
        "expected_count_per_number": n / 10,
        "reference": TEST_REFERENCES["chi_square"],
    }
    binomial = {
        "id": "size_fair_binomial",
        "name": "Big/Small exact binomial test",
        "sample_size": n,
        "big_count": big,
        "null_big_probability": 0.5,
        "null_hypothesis": "Observed size labels are independent Bernoulli draws with P(Big)=0.5.",
        "reference": TEST_REFERENCES["binomial"],
    }
    try:
        from scipy.stats import binomtest, chisquare
    except ImportError:
        chi_square.update(status="dependency_unavailable", p_value=None, reason="Install scipy.")
        binomial.update(status="dependency_unavailable", p_value=None, reason="Install scipy.")
    else:
        if n / 10 < 5 or min((number_counts[number] for number in range(10)), default=0) < 5:
            chi_square.update(
                status="not_applicable",
                p_value=None,
                reason=(
                    "Conservative chi-square validity check: observed and expected "
                    "counts must all be >=5."
                ),
            )
        else:
            result = chisquare([number_counts[number] for number in range(10)])
            chi_square.update(
                status="performed", statistic=float(result.statistic), p_value=float(result.pvalue)
            )
        if n:
            result = binomtest(big, n, p=0.5, alternative="two-sided")
            binomial.update(
                status="performed", statistic=float(result.statistic), p_value=float(result.pvalue)
            )
        else:
            binomial.update(status="not_applicable", p_value=None, reason="No observations.")
    tests = [chi_square, binomial, _binary_runs_test(segments)]
    _holm_adjust(tests, significance)
    return {
        "significance": significance,
        "multiple_testing": "Holm family-wise adjustment across the performed tests only.",
        "tests": tests,
        "limitations": [
            "Specified fair/uniform null distributions are research assumptions; "
            "they are not verified game rules.",
            "A p-value is not a probability that the game is random, fair, or predictable.",
            "Failure to reject a null does not verify randomness or "
            "validate future prediction scores.",
            "Small, selected historical samples and nonrandom missing periods can bias inference.",
            "The three tests address limited marginal/order properties, "
            "not every form of dependence.",
        ],
    }


def analyze_history(
    records: Iterable[ResultRecord] | SequenceReport,
    *,
    order: str = "period",
    significance: float = 0.05,
    seed: int = 1729,
) -> dict:
    """Return JSON-serializable sample statistics without training a model.

    Period ordering is an explicit, unverified proxy when event times are
    absent. Event order is accepted only through the sequence validator. Every
    adjacent pair, streak and pattern stops at missing periods/source changes.
    """
    if type(significance) not in (int, float) or not 0 < significance < 1:
        raise ValueError("significance must be strictly between zero and one")
    if type(seed) is not int:
        raise ValueError("seed must be an integer")
    sequence = (
        records if isinstance(records, SequenceReport) else build_sequence(records, order=order)
    )
    rows = sequence.records
    segments = sequence.segments
    numbers = _frequency((row.number for row in rows), range(10))
    maximum = max((entry["count"] for entry in numbers.values()), default=0)
    minimum = min((entry["count"] for entry in numbers.values()), default=0)
    memberships = {
        colour: {
            "count": sum(colour in row.colour.split("+") for row in rows),
            "proportion": sum(colour in row.colour.split("+") for row in rows) / len(rows)
            if rows
            else None,
        }
        for colour in ("red", "green", "violet")
    }
    return {
        "record_count": len(rows),
        "sequence": {
            "order": sequence.order,
            "chronology_verified": sequence.chronology_verified,
            "warnings": list(sequence.warnings),
            "segment_count": sequence.segment_count,
            "missing_periods": sequence.missing_periods,
            "gap_boundaries": sequence.gap_boundaries,
            "source_boundaries": sequence.source_boundaries,
            "contiguous_pairs": sum(max(0, len(segment) - 1) for segment in segments),
        },
        "frequencies": {
            "number": numbers,
            "colour": _frequency((row.colour for row in rows), COLOUR_LABELS),
            "colour_membership": memberships,
            "size": _frequency((row.size for row in rows), SIZE_LABELS),
            "colour_definition": (
                "Colour-label categories are mutually exclusive. Membership counts include each "
                "stated component of combined labels, so membership totals may exceed record count."
            ),
        },
        "hot_cold": {
            "hot_numbers": [
                number for number in range(10) if numbers[str(number)]["count"] == maximum
            ]
            if rows
            else [],
            "hot_count": maximum,
            "cold_numbers": [
                number for number in range(10) if numbers[str(number)]["count"] == minimum
            ]
            if rows
            else [],
            "cold_count": minimum,
            "definition": (
                "Highest/lowest historical count across all 0–9 labels, "
                "retaining all ties; not a forecast."
            ),
        },
        "streaks": {field: _streaks(segments, field) for field in ("number", "colour", "size")},
        "patterns": {field: _patterns(segments, field) for field in ("number", "colour", "size")},
        "transitions": {
            "number": _transitions(segments, "number", tuple(range(10))),
            "colour": _transitions(segments, "colour", COLOUR_LABELS),
            "size": _transitions(segments, "size", SIZE_LABELS),
        },
        "randomness_tests": _randomness_tests(rows, segments, float(significance)),
        "seed": seed,
        "seed_usage": (
            "Current tests are deterministic exact/asymptotic calculations; "
            "no Monte Carlo draw is used."
        ),
        "interpretation": (
            "Historical descriptions only. Transition proportions and hot/cold labels "
            "do not establish "
            "a prediction edge, calibrated probabilities, or any future accuracy."
        ),
        "references": TEST_REFERENCES,
    }

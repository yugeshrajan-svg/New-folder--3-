import math

import numpy as np
import pytest
from pattern_helpers import sequence

from wingo_ai_research.pattern_models import (
    MIN_GROUP,
    bayesian_labels,
    change_point_scan,
    dependence_g,
    entropy_summary,
    lag_association,
    markov_chain,
    markov_order_evidence,
    recent_window_g,
)
from wingo_ai_research.pattern_sequences import encode
from wingo_ai_research.statistics import analyze_history

SIZES = ("small", "big")
NUMBERS = tuple(range(10))


def size_data(numbers, **kwargs):
    built = sequence(numbers, **kwargs)
    return built, encode(built.segments, "size", SIZES)


def test_first_order_matrix_matches_hand_count_and_phase_2():
    # small small big small big big
    built = sequence([1, 2, 7, 3, 8, 9])
    chain = markov_chain(built.segments, "size", SIZES, 1)
    rows = {tuple(row["context"]): row for row in chain["rows"]}
    assert rows[("small",)]["counts"] == {"small": 1, "big": 2}
    assert rows[("small",)]["proportions"] == pytest.approx({"small": 1 / 3, "big": 2 / 3})
    assert rows[("big",)]["counts"] == {"small": 1, "big": 1}
    assert chain["transitions"] == 5
    phase_2 = analyze_history(built)["transitions"]["size"]
    assert rows[("small",)]["counts"] == phase_2["counts"]["small"]


def test_second_order_uses_the_previous_two_and_never_crosses_gaps():
    built = sequence([1, 7, 2, 8, 3, 9], periods=[1, 2, 3, 4, 10, 11])
    chain = markov_chain(built.segments, "size", SIZES, 2)
    rows = {tuple(row["context"]): row for row in chain["rows"]}
    assert chain["transitions"] == 2
    assert rows[("small", "big")]["counts"] == {"small": 1, "big": 0}
    assert rows[("big", "small")]["counts"] == {"small": 0, "big": 1}
    assert len(rows) == 4
    assert chain["contexts_observed"] == 2


def test_unseen_contexts_are_null_and_thin_ones_are_labelled():
    chain = markov_chain(sequence([1, 2] * 6).segments, "size", SIZES, 1)
    rows = {tuple(row["context"]): row for row in chain["rows"]}
    assert rows[("big",)]["support_label"] == "unseen"
    assert rows[("big",)]["proportions"] == {"small": None, "big": None}
    assert rows[("small",)]["support"] == 11
    assert rows[("small",)]["support_label"] == "supported"
    numbers = markov_chain(sequence([1, 2] * 6).segments, "number", NUMBERS, 1)
    assert {row["support_label"] for row in numbers["rows"]} == {"unseen", "low support"}


def test_markov_order_must_be_one_or_two():
    with pytest.raises(ValueError):
        markov_chain(sequence([1, 2]).segments, "size", SIZES, 3)


def test_order_evidence_prefers_the_process_that_made_the_data():
    alternating = markov_order_evidence(sequence([1, 8] * 40).segments, "size", SIZES)
    assert alternating["preferred_order"] == 1
    assert alternating["evidence"] == "strong evidence that the last result matters"
    # small small big big ... is only predictable from the previous two results.
    pairs = markov_order_evidence(sequence([1, 2, 8, 9] * 20).segments, "size", SIZES)
    assert pairs["preferred_order"] == 2
    assert pairs["evidence"] == "strong evidence that the last two results matter"
    total = sum(row["posterior_probability"] for row in pairs["orders"])
    assert total == pytest.approx(1)


@pytest.mark.parametrize("field, labels", [("number", NUMBERS), ("size", SIZES)])
def test_order_evidence_rarely_claims_memory_in_noise(field, labels):
    evidence = [
        markov_order_evidence(
            sequence(np.random.default_rng(seed).integers(0, 10, 123).tolist()).segments,
            field,
            labels,
        )["evidence"]
        for seed in range(60)
    ]
    assert sum("matter" in text for text in evidence) <= 3


def test_order_evidence_matches_closed_form():
    # Targets with two predecessors: big, small, big -> starting shares 0.6 big, 0.4 small.
    result = markov_order_evidence(
        sequence([1, 2, 8, 3, 9]).segments, "size", SIZES, minimum_targets=1
    )
    assert result["targets"] == 3
    values = [math.exp(row["log_marginal_likelihood"]) for row in result["orders"]]
    assert values[0] == pytest.approx(0.6 * 0.6 * 0.4)
    # After small: big twice, from weights 0.8 / 1.2. After big: small once.
    assert values[1] == pytest.approx((1.2 / 2) * (2.2 / 3) * (0.8 / 2))


def test_order_evidence_refuses_tiny_samples():
    result = markov_order_evidence(sequence([1, 2, 3]).segments, "size", SIZES)
    assert result["status"] == "not_enough_data"
    assert result["preferred_order"] is None


def test_bayesian_posterior_and_bayes_factor_closed_form():
    result = bayesian_labels({"small": 2, "big": 8}, SIZES, {"small": 0.5, "big": 0.5})
    big = result["labels"]["big"]
    assert big["posterior_mean"] == pytest.approx(9 / 12)
    assert big["interval_95"][0] < 0.75 < big["interval_95"][1]
    assert 0.9 < big["probability_above_reference"] < 1
    # P(data | fair) / P(data | unknown share) = 0.5^10 / B(9, 3).
    expected = 0.5**10 / (math.gamma(9) * math.gamma(3) / math.gamma(12))
    assert result["bayes_factor_for_reference"] == pytest.approx(expected)
    assert result["evidence"] == "inconclusive"


def test_bayesian_without_reference_or_data_stays_explicit():
    no_reference = bayesian_labels({"small": 2, "big": 8}, SIZES, None)
    assert no_reference["bayes_factor_for_reference"] is None
    assert no_reference["labels"]["big"]["probability_above_reference"] is None
    empty = bayesian_labels({}, SIZES, {"small": 0.5, "big": 0.5})
    assert empty["status"] == "not_enough_data"


def test_lag_association_finds_alternation_and_respects_gaps():
    built, data = size_data([1, 8] * 30)
    values, pairs = lag_association(data.codes[None, :], data, 2, 3, nominal=False)
    assert pairs.tolist() == [59, 58, 57]
    assert values[0] == pytest.approx([-1, 1, -1], abs=1e-9)
    _, gapped = size_data([1, 8, 1, 8], periods=[1, 2, 10, 11])
    _, pairs = lag_association(gapped.codes[None, :], gapped, 2, 2, nominal=False)
    assert pairs.tolist() == [2, 0]


def test_nominal_lag_association_is_zero_centred_agreement():
    codes = np.array([[0, 1, 2, 0, 1, 2, 0, 1, 2]], dtype=np.int16)
    data = encode(sequence([1] * 9).segments, "number", NUMBERS)
    values, _ = lag_association(codes, data, 3, 3, nominal=True)
    assert values[0][2] == pytest.approx(1)  # always equal three later
    assert values[0][0] == pytest.approx(-0.5)  # never equal next: (0 - 1/3) / (1 - 1/3)


def test_dependence_g_equals_mutual_information():
    _, data = size_data([1, 8] * 10)
    # 19 transitions, perfectly determined: G = 2 N H(next).
    share = 10 / 19
    entropy = -(share * math.log(share) + (1 - share) * math.log(1 - share))
    assert dependence_g(data.codes[None, :], data, 2, 1)[0] == pytest.approx(2 * 19 * entropy)


def test_entropy_summary_identities():
    built, data = size_data([1, 8] * 10)
    summary = entropy_summary(data, SIZES, {"small": 0.5, "big": 0.5})
    assert summary["entropy_bits"] == pytest.approx(1)
    assert summary["reference_entropy_bits"] == pytest.approx(1)
    assert summary["conditional_entropy_bits"] == pytest.approx(0, abs=1e-12)
    _, constant = size_data([1, 1, 1])
    assert entropy_summary(constant, SIZES, None)["entropy_bits"] == 0
    _, empty = size_data([])
    assert entropy_summary(empty, SIZES, None)["entropy_bits"] is None


def test_recent_window_g_matches_two_by_two_formula():
    _, data = size_data([1] * 30 + [8] * 30)
    g, distance = recent_window_g(data.codes[None, :], 2, 30)
    assert g[0] == pytest.approx(2 * 60 * math.log(2))
    assert distance[0] == pytest.approx(1)


def test_change_point_scan_locates_a_planted_shift():
    _, data = size_data([1] * 40 + [8] * 60)
    statistic, position = change_point_scan(data.codes[None, :], 2)
    assert position[0] == 40
    assert statistic[0] > 100
    short, position = change_point_scan(np.zeros((1, 2 * MIN_GROUP - 1), dtype=np.int16), 2)
    assert math.isnan(short[0])


def test_change_point_scan_agrees_with_brute_force():
    codes = np.random.default_rng(1).integers(0, 4, (3, 90)).astype(np.int16)
    statistic, position = change_point_scan(codes, 4)
    for row in range(3):
        values = {
            split: recent_window_g(codes[row : row + 1], 4, 90 - split)[0][0]
            for split in range(MIN_GROUP, 90 - MIN_GROUP + 1)
        }
        assert statistic[row] == pytest.approx(max(values.values()))
        assert values[int(position[row])] == pytest.approx(max(values.values()))

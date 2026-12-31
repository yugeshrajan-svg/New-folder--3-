"""The vectorized engine is checked against a slow, literal reference implementation."""

import math
from collections import Counter

import numpy as np
import pytest
from pattern_helpers import history, sequence

from wingo_ai_research.colour import MEMBERSHIPS, memberships
from wingo_ai_research.feature_engine import (
    CATALOGUE,
    CONTEXT_LEVELS,
    GROUPS,
    compute_features,
    dataset_features,
    decode,
)
from wingo_ai_research.features import build_features

COLOURS = ("red", "green", "violet", "red+violet", "green+violet")
NAMES = [feature.name for feature in CATALOGUE]


def entropy(values):
    counts = Counter(values)
    return sum(-c / len(values) * math.log2(c / len(values)) for c in counts.values()) + 0.0


def run_back(flags):
    length = 0
    for flag in reversed(flags):
        if not flag:
            break
        length += 1
    return length


def equal_streak(values):
    return run_back([value == values[-1] for value in values])


def longest(values, same):
    best = current = 0
    previous = object()
    for value in values:
        current = current + 1 if same(previous, value) else int(same(value, value))
        best = max(best, current)
        previous = value
    return best


SHAPES = {
    "ABAB": lambda w: w[0] == w[2] and w[1] == w[3] and w[0] != w[1],
    "AABB": lambda w: w[0] == w[1] and w[2] == w[3] and w[0] != w[2],
    "ABB": lambda w: w[0] != w[1] == w[2],
    "ABBB": lambda w: w[0] != w[1] == w[2] == w[3],
    "mirror_ABA": lambda w: w[0] == w[2] != w[1],
    "mirror_ABBA": lambda w: w[0] == w[3] and w[1] == w[2] and w[0] != w[1],
}


def reference(past):
    """Every feature from a plain list of earlier records; the target is not even passed in."""
    out = {}
    for lag in range(1, 11):
        row = past[-lag] if lag <= len(past) else None
        out[f"lag_{lag}_number"] = row.number if row else None
        out[f"lag_{lag}_exact_colour"] = row.colour if row else None
        out[f"lag_{lag}_size"] = row.size if row else None
        for member in MEMBERSHIPS:
            out[f"lag_{lag}_member_{member}"] = (
                int(member in memberships(row.colour)) if row else None
            )
    for size in (5, 10, 20, 50, 100, 500):
        if len(past) < size:
            out.update({f.name: None for f in CATALOGUE if f.window == size})
            continue
        window = past[-size:]
        numbers = [row.number for row in window]
        colours = [row.colour for row in window]
        sizes = [row.size for row in window]
        tag = f"_w{size}"
        counts = Counter(numbers)
        for k in range(10):
            out[f"share_number_{k}{tag}"] = counts[k] / size
            since = next((i for i, n in enumerate(reversed(numbers), 1) if n == k), size + 1)
            out[f"rounds_since_number_{k}{tag}"] = since
            out[f"after_last_number_{k}{tag}"] = sum(
                a == numbers[-1] and b == k for a, b in zip(numbers, numbers[1:], strict=False)
            )
        out[f"last_number_previous_gap{tag}"] = next(
            (i for i, n in enumerate(reversed(numbers[:-1]), 1) if n == numbers[-1]), size
        )
        for colour in COLOURS:
            name = colour.replace("+", "_")
            out[f"share_exact_colour_{name}{tag}"] = colours.count(colour) / size
            out[f"after_last_exact_colour_{name}{tag}"] = sum(
                a == colours[-1] and b == colour for a, b in zip(colours, colours[1:], strict=False)
            )
        for member in MEMBERSHIPS:
            flags = [member in memberships(colour) for colour in colours]
            out[f"share_member_{member}{tag}"] = sum(flags) / size
            out[f"streak_member_{member}{tag}"] = run_back(flags)
            out[f"longest_streak_member_{member}{tag}"] = max(
                (len(part) for part in "".join("x" if f else " " for f in flags).split()), default=0
            )
        out[f"share_size_big{tag}"] = sizes.count("big") / size
        for a in ("small", "big"):
            out[f"after_last_size_{a}{tag}"] = sum(
                x == sizes[-1] and y == a for x, y in zip(sizes, sizes[1:], strict=False)
            )
            for b in ("small", "big"):
                out[f"pair_size_{a}_{b}{tag}"] = sum(
                    (x, y) == (a, b) for x, y in zip(sizes, sizes[1:], strict=False)
                ) / (size - 1)
        for field, values in (("number", numbers), ("exact_colour", colours), ("size", sizes)):
            for shape, test in SHAPES.items():
                width = 3 if shape in ("ABB", "mirror_ABA") else 4
                starts = range(size - width + 1)
                out[f"rate_{shape}_{field}{tag}"] = sum(
                    bool(test(values[s : s + width])) for s in starts
                ) / len(starts)
            out[f"entropy_{field}{tag}"] = entropy(values)
            out[f"streak_{field}{tag}"] = equal_streak(values)
            out[f"longest_streak_{field}{tag}"] = longest(values, lambda a, b: a == b)
        mean = sum(numbers) / size
        out[f"number_mean{tag}"] = mean
        out[f"number_std{tag}"] = math.sqrt(sum((n - mean) ** 2 for n in numbers) / size)
        out[f"distinct_numbers{tag}"] = len(counts)
        every = [counts[k] for k in range(10)]
        out[f"hot_count{tag}"], out[f"cold_count{tag}"] = max(every), min(every)
        out[f"hot_ties{tag}"] = every.count(max(every))
        out[f"cold_ties{tag}"] = every.count(min(every))
        out[f"last_number_is_hot{tag}"] = int(counts[numbers[-1]] == max(every))
        out[f"last_number_is_cold{tag}"] = int(counts[numbers[-1]] == min(every))
    return out


def decoded(matrix):
    return [
        {f.name: decode(f, value) for f, value in zip(CATALOGUE, row, strict=True)}
        for row in matrix
    ]


@pytest.mark.parametrize(("seed", "length", "high"), [(1, 130, 10), (2, 60, 3), (3, 540, 10)])
def test_engine_matches_the_literal_reference(seed, length, high):
    rows = tuple(history(np.random.default_rng(seed).integers(0, high, length).tolist()))
    actual = decoded(compute_features(rows))
    for index in {0, 1, 4, 5, 9, 10, 11, 19, 20, 49, 50, length // 2, length - 1}:
        if index >= length:
            continue
        expected = reference(list(rows[:index]))
        assert set(expected) == set(NAMES)
        for name in NAMES:
            if expected[name] is None or isinstance(expected[name], str):
                assert actual[index][name] == expected[name], (index, name)
            else:
                assert actual[index][name] == pytest.approx(expected[name], abs=1e-9), (index, name)


def test_future_results_never_change_earlier_features():
    numbers = np.random.default_rng(4).integers(0, 10, 90).tolist()
    original = compute_features(tuple(history(numbers)))
    for cut in (1, 10, 33, 89):
        changed = numbers[:cut] + [9 - n for n in numbers[cut:]]
        altered = compute_features(tuple(history(changed)))
        # Row `cut` is the first changed outcome: its own features must not move either.
        np.testing.assert_array_equal(original[: cut + 1], altered[: cut + 1])
        # Later rows do see the change; the last result has no later row.
        changes = not np.array_equal(original, altered, equal_nan=True)
        assert changes == (cut < len(numbers) - 1)


def test_previous_results_do_change_features():
    numbers = [1] * 12
    changed = [1] * 11 + [8]
    first = compute_features(tuple(history([*numbers, 3])))
    second = compute_features(tuple(history([*changed, 3])))
    assert not np.array_equal(first[-1], second[-1], equal_nan=True)


def test_partial_calculation_equals_full_calculation():
    rows = tuple(history(np.random.default_rng(6).integers(0, 10, 620).tolist()))
    full = compute_features(rows)
    for start in (0, 3, 100, 555, 619, 620):
        np.testing.assert_array_equal(compute_features(rows, start=start), full[start:])


def test_catalogue_is_fixed_unique_and_covers_every_group():
    assert len(NAMES) == len(set(NAMES)) == 618
    assert {feature.group for feature in CATALOGUE} == set(GROUPS)
    assert CONTEXT_LEVELS == (5, 10, 20, 50, 100, 500)
    assert all(feature.description for feature in CATALOGUE)


def test_persisted_feature_references_resolve_against_the_current_catalogue():
    """A model checkpoint stores each selected column as a feature name, optionally
    with '= label' (learning_models.column_name). If the catalogue ever renamed or
    dropped a feature, an old checkpoint's stored names would silently stop
    matching it; this locks in that every reference the engine can produce today
    resolves, and that the check itself would actually catch a stale one."""
    from wingo_ai_research.learning_models import column_name

    by_name = {feature.name: feature for feature in CATALOGUE}

    def resolves(stored_name: str) -> bool:
        base, _, label = stored_name.partition(" = ")
        feature = by_name.get(base)
        if feature is None:
            return False
        return not label or (feature.labels is not None and label in feature.labels)

    for position, feature in enumerate(CATALOGUE):
        if feature.labels:
            for code in range(len(feature.labels)):
                assert resolves(column_name((position, code)))
        else:
            assert resolves(column_name((position, None)))

    # The failure mode this guards against: a stale or renamed reference must not resolve.
    assert not resolves("no_such_feature_w5")
    assert not resolves(f"{CATALOGUE[0].name} = not_a_real_label")


def test_features_are_blank_exactly_until_enough_history_exists():
    matrix = compute_features(tuple(history(np.random.default_rng(7).integers(0, 10, 25).tolist())))
    for column, feature in enumerate(CATALOGUE):
        blank = np.isnan(matrix[:, column])
        assert blank[: feature.context].all(), feature.name
        assert not blank[feature.context :].any(), feature.name


def test_dataset_features_need_no_more_history_than_the_level():
    sizes = {level: len(dataset_features(level)) for level in CONTEXT_LEVELS}
    assert sizes == {5: 123, 10: 229, 20: 305, 50: 381, 100: 457, 500: 533}
    for level in CONTEXT_LEVELS:
        assert all(CATALOGUE[index].context <= level for index in dataset_features(level))
    with pytest.raises(ValueError):
        dataset_features(7)


def test_shared_columns_agree_with_phase_2_features():
    built = sequence(np.random.default_rng(9).integers(0, 10, 40).tolist())
    phase_2 = build_features(built, lags=3, rolling_window=5)
    new = decoded(compute_features(built.segments[0]))[5:]
    for old, row in zip(phase_2.rows, new, strict=True):
        assert old.features["lag_2_number"] == row["lag_2_number"]
        assert old.features["lag_3_colour"] == row["lag_3_exact_colour"]
        assert old.features["rolling_number_mean"] == pytest.approx(row["number_mean_w5"])
        assert old.features["rolling_number_std"] == pytest.approx(row["number_std_w5"])
        for k in range(10):
            assert old.features[f"rolling_number_{k}_frequency"] == row[f"share_number_{k}_w5"]


def test_empty_segment():
    assert compute_features(()).shape == (0, 618)

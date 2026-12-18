import numpy as np
import pytest
from pattern_helpers import sequence

from wingo_ai_research.pattern_sequences import (
    BLOCKS,
    MIRRORS,
    SHAPES,
    block_repeat_counts,
    dragon_streaks,
    encode,
    longest_runs,
    mirror_counts,
    repeating_sequences,
    shape_counts,
)
from wingo_ai_research.statistics import analyze_history

NUMBERS = tuple(range(10))


def coded(numbers, **kwargs):
    return encode(sequence(numbers, **kwargs).segments, "number", NUMBERS)


def shapes(numbers, **kwargs):
    data = coded(numbers, **kwargs)
    return {name: int(shape_counts(data.codes[None, :], data, name)[0]) for name in SHAPES}


def mirrors(numbers, **kwargs):
    data = coded(numbers, **kwargs)
    return {width: int(mirror_counts(data.codes[None, :], data, width)[0]) for width in MIRRORS}


@pytest.mark.parametrize(
    ("numbers", "expected"),
    [
        ([1, 2, 1, 2], {"ABAB": 1, "AABB": 0, "ABB": 0, "ABBB": 0}),
        ([1, 1, 2, 2], {"ABAB": 0, "AABB": 1, "ABB": 1, "ABBB": 0}),
        ([1, 2, 2, 3], {"ABAB": 0, "AABB": 0, "ABB": 1, "ABBB": 0}),
        ([1, 2, 2, 2], {"ABAB": 0, "AABB": 0, "ABB": 1, "ABBB": 1}),
        ([4, 4, 4, 4], {"ABAB": 0, "AABB": 0, "ABB": 0, "ABBB": 0}),
        ([1, 2], {"ABAB": 0, "AABB": 0, "ABB": 0, "ABBB": 0}),
        ([], {"ABAB": 0, "AABB": 0, "ABB": 0, "ABBB": 0}),
    ],
)
def test_shape_definitions(numbers, expected):
    assert shapes(numbers) == expected


def test_shapes_never_cross_a_missing_period():
    assert shapes([1, 2, 1, 2], periods=[1, 2, 4, 5])["ABAB"] == 0
    assert shapes([1, 2, 2, 2], periods=[1, 3, 4, 5])["ABBB"] == 0


def test_shapes_agree_with_phase_2_counts_on_gapped_history():
    rng = np.random.default_rng(3)
    numbers = rng.integers(0, 10, 200).tolist()
    periods = np.cumsum(rng.choice([1, 1, 1, 1, 5], 200)).tolist()
    built = sequence(numbers, periods=periods)
    phase_2 = analyze_history(built)["patterns"]
    for field, labels in (("number", NUMBERS), ("size", ("small", "big"))):
        data = encode(built.segments, field, labels)
        for name in ("ABAB", "AABB"):
            assert (
                int(shape_counts(data.codes[None, :], data, name)[0])
                == (phase_2[field][name]["count"])
            )


def test_mirror_patterns_read_the_same_both_ways_and_are_not_constant():
    assert mirrors([1, 2, 1]) == {3: 1, 4: 0, 5: 0, 6: 0}
    assert mirrors([1, 2, 2, 1]) == {3: 0, 4: 1, 5: 0, 6: 0}
    assert mirrors([1, 2, 3, 2, 1]) == {3: 1, 4: 0, 5: 1, 6: 0}
    assert mirrors([1, 2, 3, 3, 2, 1]) == {3: 0, 4: 1, 5: 0, 6: 1}
    assert mirrors([7, 7, 7, 7, 7, 7]) == {3: 0, 4: 0, 5: 0, 6: 0}
    assert mirrors([1, 2, 2, 1], periods=[1, 2, 4, 5]) == {3: 0, 4: 0, 5: 0, 6: 0}


def test_block_repeats_exclude_shorter_cycles():
    def blocks(numbers, **kwargs):
        data = coded(numbers, **kwargs)
        return {w: int(block_repeat_counts(data.codes[None, :], data, w)[0]) for w in BLOCKS}

    assert blocks([1, 2, 3, 1, 2, 3]) == {3: 1, 4: 0}
    assert blocks([1, 2, 3, 4, 1, 2, 3, 4]) == {3: 0, 4: 1}
    assert blocks([1, 2, 1, 2, 1, 2, 1, 2]) == {3: 0, 4: 0}
    assert blocks([5] * 8) == {3: 0, 4: 0}
    assert blocks([1, 2, 3, 1, 2, 3], periods=[1, 2, 3, 5, 6, 7]) == {3: 0, 4: 0}


def test_batched_rows_are_counted_independently():
    data = coded([1, 2, 1, 2])
    batch = np.array([[1, 2, 1, 2], [1, 1, 2, 2], [3, 3, 3, 3]], dtype=data.codes.dtype)
    assert shape_counts(batch, data, "ABAB").tolist() == [1, 0, 0]
    assert longest_runs(batch, data).tolist() == [1, 2, 4]


def test_longest_run_stops_at_gaps():
    data = coded([1, 1, 1, 1, 1], periods=[1, 2, 4, 5, 6])
    assert longest_runs(data.codes[None, :], data).tolist() == [3]
    assert longest_runs(coded([]).codes[None, :], coded([])).tolist() == [0]


def test_repeating_sequences_count_within_segments_and_give_chance_expectation():
    built = sequence(
        [1, 2, 3, 9, 1, 2, 3, 8, 1, 2, 3], periods=[1, 2, 3, 4, 5, 6, 7, 8, 20, 21, 22]
    )
    result = repeating_sequences(built.segments, "number", NUMBERS)
    top = result["by_width"]["3"]["sequences"][0]
    assert top["values"] == [1, 2, 3]
    assert top["count"] == 3
    assert top["first_period"] == "1"
    assert top["last_period"] == "20"
    # Seven windows; each of 1, 2 and 3 has sample share 3/11.
    assert result["by_width"]["3"]["windows"] == 7
    assert top["expected_if_independent"] == pytest.approx(7 * (3 / 11) ** 3)
    assert result["by_width"]["4"]["sequences"] == []
    assert result["longest_repeated_width"] == 3


def test_dragon_streaks_report_length_boundaries_and_continuations():
    # Big x6, then small x2 | gap | small x5 running to the end of the history.
    numbers = [9, 8, 7, 6, 9, 8, 1, 2, 3, 4, 1, 2, 3]
    periods = [1, 2, 3, 4, 5, 6, 7, 8, 20, 21, 22, 23, 24]
    result = dragon_streaks(sequence(numbers, periods=periods).segments, "size", min_length=5)
    assert [(d["value"], d["length"]) for d in result["dragons"]] == [("big", 6), ("small", 5)]
    assert result["dragons"][0]["start_period"] == "1"
    assert result["dragons"][0]["end_period"] == "6"
    assert not result["dragons"][0]["cut_off_by_gap_or_end"]
    assert result["dragons"][1]["cut_off_by_gap_or_end"]
    assert result["longest"] == 6
    assert result["current"] == {"value": "small", "length": 5, "end_period": "24"}
    # Reached 5 in a row with an observed next result: once (big), and it continued.
    reached = {row["length"]: row for row in result["continuation"]}
    assert reached[5] == {
        "length": 5,
        "next_observed": 1,
        "continued": 1,
        "continuation_rate": 1.0,
    }
    assert reached[6]["continued"] == 0


def test_dragon_length_must_be_at_least_two():
    with pytest.raises(ValueError):
        dragon_streaks(sequence([1, 1]).segments, "size", min_length=1)


def test_empty_history_is_safe():
    built = sequence([])
    assert dragon_streaks(built.segments, "size")["current"] is None
    assert (
        repeating_sequences(built.segments, "size", ("small", "big"))["longest_repeated_width"]
        is None
    )

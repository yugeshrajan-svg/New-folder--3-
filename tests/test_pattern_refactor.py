"""Per-position matches must agree with the Phase 3A counts they now share code with."""

import numpy as np
from pattern_helpers import sequence

from wingo_ai_research.pattern_sequences import (
    MIRRORS,
    SHAPES,
    encode,
    label_runs,
    mirror_counts,
    mirror_matches,
    shape_counts,
    shape_matches,
)


def test_matches_sum_to_counts_in_one_segment():
    numbers = np.random.default_rng(0).integers(0, 3, 80).tolist()
    data = encode(sequence(numbers).segments, "number", tuple(range(10)))
    batch = data.codes[None, :]
    for name in SHAPES:
        assert shape_matches(batch, name).sum() == shape_counts(batch, data, name)[0]
    for width in MIRRORS:
        assert mirror_matches(batch, width).sum() == mirror_counts(batch, data, width)[0]


def test_matches_handle_short_histories():
    assert shape_matches(np.zeros((1, 2), dtype=int), "ABAB").shape == (1, 0)
    assert mirror_matches(np.zeros((1, 0), dtype=int), 3).shape == (1, 0)


def test_label_runs_accept_any_key():
    runs = label_runs(sequence([1, 3, 2], periods=[1, 2, 3]).segments, lambda row: row.number % 2)
    assert [(run["value"], run["length"]) for run in runs] == [(1, 2), (0, 1)]

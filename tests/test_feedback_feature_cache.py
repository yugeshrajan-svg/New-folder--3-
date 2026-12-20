"""Exact feature reconstruction stays verified while repeated review work is bounded."""

from dataclasses import replace

import numpy as np
from pattern_helpers import history

from wingo_ai_research import feedback_verification as verification
from wingo_ai_research.feature_engine import CATALOGUE_VERSION, compute_features
from wingo_ai_research.research_sequence import build_sequence


def test_cached_reconstruction_matches_all_values_and_invalidates_changed_inputs(monkeypatch):
    verification._past_features.cache_clear()
    records = tuple(history([1, 8, 2, 7, 3, 6, 4, 5, 0, 9, 1, 2]))
    expected = compute_features(records, start=len(records) - 1)[0]
    calls = []

    def counted(*args, **kwargs):
        calls.append(True)
        return compute_features(*args, **kwargs)

    monkeypatch.setattr(verification, "compute_features", counted)
    first = verification._past_features(records, CATALOGUE_VERSION)
    second = verification._past_features(records, CATALOGUE_VERSION)
    np.testing.assert_equal(first, expected)
    assert second is first and len(calls) == 1
    assert not first.flags.writeable

    corrected = (
        *records[:-2],
        replace(records[-2], number=9, colour="green", size="big"),
        records[-1],
    )
    rebuilt = verification._past_features(corrected, CATALOGUE_VERSION)
    np.testing.assert_equal(rebuilt, compute_features(corrected, start=len(corrected) - 1)[0])
    assert len(calls) == 2
    assert not np.array_equal(first, rebuilt, equal_nan=True)
    verification._past_features(records, CATALOGUE_VERSION + "-next")
    assert len(calls) == 3
    assert verification._past_features.cache_info().maxsize == 1024
    verification._past_features.cache_clear()


def test_late_import_windows_remain_distinct_across_review_instances():
    verification._past_features.cache_clear()
    records = tuple(history([1, 8, 2, 7, 3, 6, 4, 5, 0, 9, 1, 2]))
    sequence = build_sequence(records, order="period")
    imported = {row.period_id: row.timestamp.isoformat() for row in records}
    for skipped in [(2,), (3,), (2,)]:
        reader = verification._History(sequence, imported)
        actual = reader.at(len(records) - 1, skipped)
        available = [row for index, row in enumerate(records) if index not in skipped]
        rebuilt = build_sequence(available, order="period")
        item = rebuilt.items[-1]
        expected = compute_features(
            rebuilt.segments[item.segment_id], start=item.position_in_segment
        )[0]
        np.testing.assert_equal(actual, expected)
    assert verification._past_features.cache_info().hits == 1
    assert verification._past_features.cache_info().misses == 2
    verification._past_features.cache_clear()

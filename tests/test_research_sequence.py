from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from wingo_ai_research.domain import ResultRecord
from wingo_ai_research.research_sequence import ChronologyError, build_sequence


def record(period, *, minute=0, kind="event", source="history.csv"):
    return ResultRecord(
        str(period),
        2,
        "red",
        "small",
        datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=minute),
        data_source=source,
        timestamp_kind=kind,
    )


def test_event_mode_sorts_actual_event_timestamps():
    sequence = build_sequence([record(3, minute=2), record(1), record(2, minute=1)])
    assert [row.period_id for row in sequence.records] == ["1", "2", "3"]
    assert sequence.chronology_verified
    assert sequence.segment_count == 1
    assert [item.position_in_segment for item in sequence.items] == [0, 1, 2]


@pytest.mark.parametrize("unknown", [1, 2])
def test_collection_times_cannot_establish_event_chronology(unknown):
    rows = [
        record(i + 1, minute=i, kind="collection" if i < unknown else "event") for i in range(2)
    ]
    with pytest.raises(ChronologyError, match="Collection times cannot establish"):
        build_sequence(rows)


def test_event_timestamp_ties_are_ambiguous_even_when_periods_differ():
    with pytest.raises(ChronologyError, match="Tied event timestamps"):
        build_sequence([record(1), record(2)])


def test_explicit_period_proxy_ignores_capture_order_and_preserves_long_ids():
    first = "0000" + "9" * 55
    second = str(int(first) + 1)
    sequence = build_sequence(
        [
            record(second, minute=0, kind="collection"),
            record(first, minute=10, kind="collection"),
        ],
        order="period",
    )
    assert [row.period_id for row in sequence.records] == [first, second]
    assert not sequence.chronology_verified
    assert sequence.segment_count == 1
    assert any("unverified proxy" in warning for warning in sequence.warnings)


@pytest.mark.parametrize(
    "periods, message",
    [(["001", "1"], "Numeric period aliases"), (["1", "1"], "Duplicate period ID")],
)
def test_ambiguous_identities_are_never_silently_merged(periods, message):
    with pytest.raises(ChronologyError, match=message):
        build_sequence(
            [record(period, minute=i) for i, period in enumerate(periods)], order="period"
        )


def test_gap_starts_new_segment_and_large_gap_is_not_materialized():
    sequence = build_sequence([record(1), record(2), record(5), record(10**50)], order="period")
    assert [[row.period_id for row in group] for group in sequence.segments] == [
        ["1", "2"],
        ["5"],
        [str(10**50)],
    ]
    assert sequence.missing_periods == 10**50 - 4
    assert sequence.gap_boundaries == 2
    assert len(sequence.items) == 4


def test_event_order_period_reversal_is_a_boundary_not_a_transition():
    sequence = build_sequence([record(2), record(1, minute=1), record(3, minute=2)])
    assert len(sequence.segments) == 3
    assert sequence.gap_boundaries == 2
    assert sequence.missing_periods == 0


def test_different_source_sequences_are_separated_conservatively():
    sequence = build_sequence([record(1), record(2, source="different.csv")], order="period")
    assert sequence.source_boundaries == 1
    assert sequence.segment_count == 2
    known_same_source = build_sequence(
        sequence.records, order="period", break_on_source_change=False
    )
    assert known_same_source.segment_count == 1


def test_sequence_is_an_immutable_snapshot_of_input_iteration():
    rows = [record(1), record(2)]
    sequence = build_sequence(rows, order="period")
    rows.append(record(3))
    assert len(sequence.records) == 2
    changed = replace(sequence.records[0], number=8)
    assert sequence.records[0].number == 2
    assert changed.number == 8


def test_empty_history_has_no_segments_or_gaps():
    sequence = build_sequence([], order="period")
    assert sequence.items == sequence.segments == ()
    assert sequence.segment_count == sequence.missing_periods == 0
    assert not build_sequence([]).chronology_verified


@pytest.mark.parametrize("kwargs", [{"order": "capture"}, {"break_on_source_change": 1}])
def test_invalid_order_options_are_rejected(kwargs):
    with pytest.raises(ValueError):
        build_sequence([], **kwargs)


def test_noncanonical_input_type_is_rejected():
    with pytest.raises(ValueError, match="ResultRecord"):
        build_sequence([{"period": "1"}], order="period")

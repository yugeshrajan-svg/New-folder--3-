from datetime import UTC, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pytest

from wingo_ai_research.validation import RowValidationError, resolve_timezone, validate_record


def row(**changes):
    values = {
        "period_id": "00012345678901234567",
        "number": "5",
        "colour": "green",
        "size": "big",
        "timestamp": "2026-01-01T05:30:00+05:30",
    }
    values.update(changes)
    return values


def test_preserves_period_and_normalizes_timestamp():
    result = validate_record(row())
    assert result.record.period_id == "00012345678901234567"
    assert result.record.timestamp == datetime(2026, 1, 1, tzinfo=UTC)
    assert not result.timestamp_was_naive


def test_naive_timestamp_uses_explicit_timezone_and_reports_assumption():
    result = validate_record(
        row(timestamp="2026-01-01 05:30:00"),
        naive_timezone=timezone(timedelta(hours=5, minutes=30)),
    )
    assert result.timestamp_was_naive
    assert result.record.timestamp == datetime(2026, 1, 1, tzinfo=UTC)
    assert validate_record(row(timestamp="2026-01-01 05:30:00")).record.timestamp.hour == 5


@pytest.mark.parametrize(
    "value,canonical",
    [
        (" GREEN ", "green"),
        ("Purple", "violet"),
        ("violet + RED", "red+violet"),
        ("purple+green", "green+violet"),
    ],
)
def test_colour_aliases(value, canonical):
    assert validate_record(row(colour=value)).record.colour == canonical


@pytest.mark.parametrize(
    "field,value",
    [
        ("period_id", ""),
        ("period_id", "1.2"),
        ("period_id", "1e5"),
        ("period_id", "²"),
        ("period_id", "１２３"),
        ("period_id", "1" * 65),
        ("number", "-1"),
        ("number", "10"),
        ("number", "1.0"),
        ("number", "NaN"),
        ("number", "1e0"),
        ("number", True),
        ("number", "²"),
        ("colour", "blue"),
        ("colour", "red+green"),
        ("colour", "red+red"),
        ("colour", ""),
        ("size", "large"),
        ("timestamp", "2026-01-01"),
        ("timestamp", "yesterday"),
        ("timestamp", "2026-02-30T12:00:00Z"),
        ("timestamp", "2026-01-01T12:00:00+99:99"),
        ("timestamp", "2026-01-01T12:00:00+05:99"),
        ("timestamp", "2026-01-01T12:00:00+01:60"),
        ("timestamp", "2026-01-01T12:00:00.1234567Z"),
    ],
)
def test_invalid_fields_are_rejected(field, value):
    with pytest.raises(RowValidationError) as caught:
        validate_record(row(**{field: value}))
    assert field in {problem.field for problem in caught.value.problems}


def test_all_field_errors_are_reported_together():
    with pytest.raises(RowValidationError) as caught:
        validate_record({})
    assert {p.field for p in caught.value.problems} == {
        "period_id",
        "number",
        "colour",
        "size",
        "timestamp",
    }


def test_does_not_infer_game_rules():
    record = validate_record(row(number="0", colour="green", size="big")).record
    assert (record.number, record.colour, record.size) == (0, "green", "big")


def test_timestamp_supports_z_and_microseconds():
    assert (
        validate_record(row(timestamp="2026-01-01T00:00:00.123456Z")).record.timestamp.microsecond
        == 123456
    )


def test_unknown_timezone_is_actionable():
    with pytest.raises(ValueError, match="Unknown timezone"):
        resolve_timezone("Not/AZone")


@pytest.mark.parametrize(
    "timestamp,reason",
    [
        ("2026-03-08T02:30:00", "does not exist"),
        ("2026-11-01T01:30:00", "ambiguous"),
    ],
)
def test_dst_naive_times_must_have_unambiguous_offset(timestamp, reason):
    try:
        zone = ZoneInfo("America/New_York")
    except ZoneInfoNotFoundError:
        pytest.skip("tzdata is needed for named-zone validation on Windows")
    with pytest.raises(RowValidationError, match=reason):
        validate_record(row(timestamp=timestamp), naive_timezone=zone)

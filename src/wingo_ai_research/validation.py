"""Validation and canonicalization independent of any particular game rules.

Only structural constraints are checked. A number does not imply a colour or a
size: exported histories may use different rule sets.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .domain import ResultRecord


@dataclass(frozen=True)
class ValidationProblem:
    field: str
    message: str


class RowValidationError(ValueError):
    """One or more fields could not be validated."""

    def __init__(self, problems: list[ValidationProblem]) -> None:
        self.problems = tuple(problems)
        super().__init__("; ".join(f"{p.field}: {p.message}" for p in problems))


@dataclass(frozen=True)
class ValidatedRecord:
    record: ResultRecord
    timestamp_was_naive: bool


_PERIOD = re.compile(r"[0-9]{1,64}\Z")
_INTEGER = re.compile(r"[0-9]{1,20}\Z")
_ISO_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt ][0-9]{2}:[0-9]{2}"
    r"(?::[0-9]{2}(?:\.[0-9]{1,6})?)?(?:[Zz]|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])?\Z"
)
_COLOUR_ORDER = {"red": 0, "green": 1, "violet": 2}
_COLOURS = {"red", "green", "violet", "red+violet", "green+violet"}


def resolve_timezone(value: str | tzinfo) -> tzinfo:
    """Resolve the explicitly selected timezone for timestamps without offsets."""
    if isinstance(value, tzinfo):
        return value
    if not isinstance(value, str) or not value.strip():
        raise ValueError("naive_timezone must be a timezone name or tzinfo object")
    name = value.strip()
    if name.upper() in {"UTC", "Z", "ETC/UTC"}:
        return UTC
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(
            f"Unknown timezone {name!r}. Install tzdata for named timezones on Windows."
        ) from exc


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("must be text")
    return value.strip()


def _period(value: object) -> str:
    text = _text(value)
    if _PERIOD.fullmatch(text) is None:
        raise ValueError("must contain 1 to 64 ASCII digits; leading zeros are preserved")
    return text


def _number(value: object) -> int:
    text = _text(value)
    if _INTEGER.fullmatch(text) is None or not 0 <= int(text) <= 9:
        raise ValueError("must be a whole number from 0 to 9")
    return int(text)


def _colour(value: object) -> str:
    text = _text(value).casefold()
    parts = [part.strip() for part in text.split("+")]
    parts = ["violet" if part == "purple" else part for part in parts]
    if any(part not in _COLOUR_ORDER for part in parts) or len(parts) != len(set(parts)):
        raise ValueError("must be red, green, violet, red+violet, or green+violet")
    canonical = "+".join(sorted(parts, key=_COLOUR_ORDER.__getitem__))
    if canonical not in _COLOURS:
        raise ValueError("must be red, green, violet, red+violet, or green+violet")
    return canonical


def _size(value: object) -> str:
    text = _text(value).casefold()
    if text not in {"small", "big"}:
        raise ValueError("must be small or big")
    return text


def _localize_naive(value: datetime, selected_timezone: tzinfo) -> datetime:
    """Reject ambiguous/nonexistent wall times instead of guessing a DST fold."""
    candidates: list[datetime] = []
    for fold in (0, 1):
        candidate = value.replace(tzinfo=selected_timezone, fold=fold)
        restored = candidate.astimezone(UTC).astimezone(selected_timezone)
        if restored.replace(tzinfo=None) == value:
            candidates.append(candidate)
    if not candidates:
        raise ValueError("local time does not exist in the selected timezone; include an offset")
    if len({candidate.utcoffset() for candidate in candidates}) > 1:
        raise ValueError("local time is ambiguous in the selected timezone; include an offset")
    return candidates[0]


def _timestamp(value: object, selected_timezone: tzinfo) -> tuple[datetime, bool]:
    text = _text(value)
    if _ISO_TIMESTAMP.fullmatch(text) is None:
        raise ValueError("must be an ISO 8601 date and time, optionally with Z or a ±HH:MM offset")
    try:
        parsed = datetime.fromisoformat(text[:-1] + "+00:00" if text[-1:] in {"Z", "z"} else text)
        was_naive = parsed.tzinfo is None or parsed.utcoffset() is None
        if was_naive:
            parsed = _localize_naive(parsed, selected_timezone)
        return parsed.astimezone(UTC), was_naive
    except (ValueError, OverflowError) as exc:
        raise ValueError(f"invalid timestamp: {exc}") from exc


def validate_record(
    values: Mapping[str, object], *, naive_timezone: str | tzinfo = "UTC"
) -> ValidatedRecord:
    """Validate one canonical-header row and normalize it into a ResultRecord.

    All failing fields are reported together. A naive timestamp uses the caller's
    selected timezone (UTC by default), with that assumption exposed in the return
    value. The period is deliberately never converted to a floating point number.
    """
    selected_timezone = resolve_timezone(naive_timezone)
    problems: list[ValidationProblem] = []
    clean: dict[str, object] = {}
    for field, parser in (
        ("period_id", _period),
        ("number", _number),
        ("colour", _colour),
        ("size", _size),
    ):
        try:
            clean[field] = parser(values.get(field))
        except ValueError as exc:
            problems.append(ValidationProblem(field, str(exc)))
    was_naive = False
    try:
        clean["timestamp"], was_naive = _timestamp(values.get("timestamp"), selected_timezone)
    except ValueError as exc:
        problems.append(ValidationProblem("timestamp", str(exc)))
    if problems:
        raise RowValidationError(problems)
    record = ResultRecord(
        period_id=clean["period_id"],  # type: ignore[arg-type]
        number=clean["number"],  # type: ignore[arg-type]
        colour=clean["colour"],  # type: ignore[arg-type]
        size=clean["size"],  # type: ignore[arg-type]
        timestamp=clean["timestamp"],  # type: ignore[arg-type]
    )
    return ValidatedRecord(record, was_naive)

"""Small, framework-independent types shared by importers and storage."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

MAX_PERIOD_DIGITS = 64
COLOURS = frozenset({"red", "green", "violet", "red+violet", "green+violet"})
SIZES = frozenset({"small", "big"})


@dataclass(frozen=True, slots=True)
class ResultRecord:
    """A validated result, with its original period identity and UTC timestamp.

    Labels are canonical values, not inferred rules: no relationship between
    a number and its colour or size is assumed. CSV importers normalize aliases
    before constructing a record.
    """

    period_id: str
    number: int
    colour: str
    size: str
    timestamp: datetime
    collection_timestamp: datetime | None = field(default=None, compare=False)
    data_source: str = field(default="", compare=False)
    timestamp_kind: str = field(default="event", compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.period_id, str):
            raise ValueError("Period ID must be a string of ASCII digits.")
        period_id = self.period_id.strip()
        if (
            not period_id
            or len(period_id) > MAX_PERIOD_DIGITS
            or not period_id.isascii()
            or not period_id.isdigit()
        ):
            raise ValueError(f"Period ID must contain 1 to {MAX_PERIOD_DIGITS} ASCII digits.")
        if type(self.number) is not int or not 0 <= self.number <= 9:
            raise ValueError("Number must be an integer from 0 to 9.")
        if not isinstance(self.colour, str) or self.colour not in COLOURS:
            raise ValueError("Colour must be red, green, violet, red+violet or green+violet.")
        if not isinstance(self.size, str) or self.size not in SIZES:
            raise ValueError("Size must be small or big.")
        if not isinstance(self.timestamp, datetime):
            raise ValueError("Timestamp must be a timezone-aware datetime.")
        try:
            if self.timestamp.tzinfo is None or self.timestamp.utcoffset() is None:
                raise ValueError("Timestamp must include a timezone.")
            timestamp = self.timestamp.astimezone(UTC)
        except (OverflowError, TypeError) as exc:
            raise ValueError("Timestamp cannot be normalized to UTC.") from exc
        object.__setattr__(self, "period_id", period_id)
        object.__setattr__(self, "timestamp", timestamp)
        if self.collection_timestamp is not None:
            if not isinstance(self.collection_timestamp, datetime):
                raise ValueError("Collection timestamp must be a timezone-aware datetime.")
            try:
                if (
                    self.collection_timestamp.tzinfo is None
                    or self.collection_timestamp.utcoffset() is None
                ):
                    raise ValueError("Collection timestamp must include a timezone.")
                collected = self.collection_timestamp.astimezone(UTC)
            except (OverflowError, TypeError) as exc:
                raise ValueError("Collection timestamp cannot be normalized to UTC.") from exc
            object.__setattr__(self, "collection_timestamp", collected)
        if not isinstance(self.data_source, str) or len(self.data_source) > 4096:
            raise ValueError("Data source must be text containing at most 4096 characters.")
        if "\x00" in self.data_source:
            raise ValueError("Data source must not contain NUL bytes.")
        if not isinstance(self.timestamp_kind, str) or self.timestamp_kind not in {
            "event",
            "collection",
        }:
            raise ValueError("Timestamp kind must be event or collection.")

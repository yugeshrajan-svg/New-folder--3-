"""Small, framework-independent types shared by importers and storage."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime

MAX_PERIOD_DIGITS = 64
COLOURS = frozenset({"red", "green", "violet", "red+violet", "green+violet"})
SIZES = frozenset({"small", "big"})
_HISTORY_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")


def history_identifier(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not _HISTORY_ID.fullmatch(value):
        raise ValueError(
            f"{field_name} must be 1–128 characters using letters, digits, . _ : or -."
        )
    return value


@dataclass(frozen=True, slots=True)
class HistoricalBatch:
    """Validated provenance for one externally received batch."""

    source_id: str
    collected_at: datetime
    game_id: str | None = None
    batch_id: str | None = None
    payload_sha256: str | None = None
    invalid_rows: int = 0

    def __post_init__(self) -> None:
        history_identifier(self.source_id, "Source ID")
        if self.game_id is not None:
            history_identifier(self.game_id, "Game ID")
        if self.batch_id is not None:
            history_identifier(self.batch_id, "Batch ID")
            if not isinstance(self.payload_sha256, str) or not re.fullmatch(
                r"[0-9a-f]{64}", self.payload_sha256
            ):
                raise ValueError("An identified batch needs a SHA-256 payload digest.")
        if not isinstance(self.collected_at, datetime) or self.collected_at.utcoffset() is None:
            raise ValueError("Collection timestamp must include a timezone.")
        try:
            object.__setattr__(self, "collected_at", self.collected_at.astimezone(UTC))
        except (ValueError, OverflowError) as exc:
            raise ValueError("Collection timestamp cannot be normalized to UTC.") from exc
        if type(self.invalid_rows) is not int or self.invalid_rows < 0:
            raise ValueError("Invalid-row count must be a nonnegative integer.")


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

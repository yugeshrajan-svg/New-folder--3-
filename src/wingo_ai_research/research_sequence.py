"""Explicit ordering and gap boundaries for retrospective research.

Collection time is never substituted for event chronology. Numeric period
ordering is available only through the caller's explicit ``order='period'``
choice, and is reported as an unverified ordering proxy.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from itertools import pairwise

from .domain import ResultRecord
from .periods import period_distance


class ChronologyError(ValueError):
    """History cannot establish the requested unambiguous event order."""


@dataclass(frozen=True, slots=True)
class SequenceItem:
    record: ResultRecord
    segment_id: int
    position_in_segment: int


@dataclass(frozen=True, slots=True)
class SequenceReport:
    items: tuple[SequenceItem, ...]
    order: str
    chronology_verified: bool
    warnings: tuple[str, ...]
    missing_periods: int
    gap_boundaries: int
    source_boundaries: int

    @property
    def records(self) -> tuple[ResultRecord, ...]:
        return tuple(item.record for item in self.items)

    @property
    def segments(self) -> tuple[tuple[ResultRecord, ...], ...]:
        grouped: list[list[ResultRecord]] = []
        for item in self.items:
            if item.position_in_segment == 0:
                grouped.append([])
            grouped[-1].append(item.record)
        return tuple(tuple(group) for group in grouped)

    @property
    def segment_count(self) -> int:
        return self.items[-1].segment_id + 1 if self.items else 0


def build_sequence(
    records: Iterable[ResultRecord],
    *,
    order: str = "event",
    break_on_source_change: bool = True,
) -> SequenceReport:
    """Return ordered, contiguous segments without inventing missing rounds.

    Event mode requires source event timestamps for every record and refuses
    ties. It sorts by these timestamps, not database/import order. The
    ``chronology_verified`` flag means event-time ordering is available from
    the supplied records; it does not authenticate a website's timestamps.

    Period mode sorts exact digit strings numerically using Python integers,
    while preserving leading zeros and supporting up to 64 digits. It never
    calls collection times event times and always reports an ordering warning.

    Any numeric non-successor (gap or reversal) starts a new segment. By
    default, different source labels also start a segment because they may
    represent different games. Callers who independently establish a common
    source sequence can explicitly turn that conservative boundary off.
    Duplicate identities and numeric aliases must be reconciled first.
    """
    if order not in {"event", "period"}:
        raise ValueError("order must be 'event' or 'period'")
    if type(break_on_source_change) is not bool:
        raise ValueError("break_on_source_change must be a boolean")
    history = tuple(records)
    numeric_ids: dict[int, str] = {}
    for record in history:
        if not isinstance(record, ResultRecord):
            raise ValueError("Sequence inputs must be ResultRecord instances")
        numeric = int(record.period_id)
        if numeric in numeric_ids:
            previous = numeric_ids[numeric]
            if previous == record.period_id:
                raise ChronologyError(f"Duplicate period ID {record.period_id}; deduplicate first")
            raise ChronologyError(
                f"Numeric period aliases {previous!r} and {record.period_id!r}; reconcile first"
            )
        numeric_ids[numeric] = record.period_id
    sorted_ids = [numeric_ids[key] for key in sorted(numeric_ids)]
    missing = sum(
        max((period_distance(left, right) or 0) - 1, 0) for left, right in pairwise(sorted_ids)
    )
    warnings: list[str] = []
    if order == "event":
        unknown = sum(record.timestamp_kind != "event" for record in history)
        if unknown:
            raise ChronologyError(
                f"{unknown} record(s) lack event timestamps. Collection times cannot establish "
                "event chronology; choose order='period' explicitly for an unverified proxy."
            )
        history = tuple(sorted(history, key=lambda record: record.timestamp))
        if any(a.timestamp == b.timestamp for a, b in pairwise(history)):
            raise ChronologyError("Tied event timestamps leave event chronology ambiguous")
    else:
        history = tuple(sorted(history, key=lambda record: int(record.period_id)))
        warnings.append(
            "Numeric period order is an explicit unverified proxy for event chronology. "
            "Collection timestamps are not event times; source event order needs verification."
        )
    items: list[SequenceItem] = []
    segment_id = position = gap_boundaries = source_boundaries = 0
    previous: ResultRecord | None = None
    for record in history:
        if previous is not None:
            gap = period_distance(previous.period_id, record.period_id) != 1
            source = break_on_source_change and record.data_source != previous.data_source
            gap_boundaries += int(gap)
            source_boundaries += int(source)
            if gap or source:
                segment_id += 1
                position = 0
            else:
                position += 1
        items.append(SequenceItem(record, segment_id, position))
        previous = record
    if gap_boundaries:
        warnings.append(
            f"{gap_boundaries} nonconsecutive observed transition(s) split the history; "
            "no streak, pattern, transition, or lag crosses these boundaries."
        )
    if source_boundaries:
        warnings.append(
            f"{source_boundaries} source change(s) split the history conservatively; "
            "source equivalence has not been assumed."
        )
    return SequenceReport(
        tuple(items),
        order,
        order == "event" and bool(history),
        tuple(warnings),
        missing,
        gap_boundaries,
        source_boundaries,
    )

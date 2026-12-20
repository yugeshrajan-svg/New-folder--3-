"""Last-N-records windows with explicit completeness and missing-period labels.

A window is made of recorded results. Frequencies may therefore describe a
window that spans missing periods, but the window says so, and it keeps its
segments apart so that order-based analysis never joins them.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from .dataset_audit import classification_issues, expected_labels
from .domain import ResultRecord
from .periods import period_distance
from .research_sequence import SequenceReport
from .statistics import COLOUR_LABELS, SIZE_LABELS

WINDOW_SIZES = (5, 10, 20, 50, 100, 500)
NUMBER_LABELS = tuple(range(10))
FIELDS = ("number", "colour", "size")


@dataclass(frozen=True, slots=True)
class WindowView:
    """The latest ``requested`` records (or all of them) split at every break."""

    segments: tuple[tuple[ResultRecord, ...], ...]
    status: dict

    @property
    def records(self) -> tuple[ResultRecord, ...]:
        return tuple(row for segment in self.segments for row in segment)


def colour_space(records: Iterable[ResultRecord]) -> tuple[str, ...]:
    """Standalone violet is a possible label only in histories that contain it."""
    if any(row.colour == "violet" for row in records):
        return COLOUR_LABELS
    return tuple(label for label in COLOUR_LABELS if label != "violet")


def field_labels(field: str, records: Iterable[ResultRecord]) -> tuple:
    if field == "number":
        return NUMBER_LABELS
    if field == "size":
        return SIZE_LABELS
    if field == "colour":
        return colour_space(records)
    raise ValueError("field must be number, colour or size")


def reference_distribution(field: str, records: Iterable[ResultRecord]) -> dict | None:
    """Label shares if each number were equally likely; an assumption, not a verified rule.

    Colour and size shares follow from the declared standard-0-9 profile. When
    stored labels disagree with that profile there is no defensible reference.
    """
    records = list(records)
    if field == "number":
        return {str(number): 1 / len(NUMBER_LABELS) for number in NUMBER_LABELS}
    if classification_issues(records):
        return None
    position = {"colour": 0, "size": 1}[field]
    counts = Counter(expected_labels(number)[position] for number in NUMBER_LABELS)
    return {label: counts[label] / 10 for label in field_labels(field, records)}


def _plural(count: int, word: str) -> str:
    return f"{count:,} {word}{'' if count == 1 else 'S' if word.isupper() else 's'}"


class _Breaks:
    """Prefix counts of every boundary, using Python integers for 64-digit period IDs."""

    def __init__(self, sequence: SequenceReport):
        self.breaks, self.gaps, self.missing, self.sources, self.reversals = [], [], [], [], []
        self.unquantified = []
        breaks = gaps = missing = sources = reversals = 0
        unquantified = 0
        previous = None
        for item in sequence.items:
            if previous is not None and item.segment_id != previous.segment_id:
                distance = period_distance(previous.record.period_id, item.record.period_id)
                unquantified += distance is None
                step = distance if distance is not None else 1
                breaks += 1
                gaps += step > 1
                missing += max(step - 1, 0)
                reversals += step < 1
                sources += item.record.data_source != previous.record.data_source
            for values, value in (
                (self.breaks, breaks),
                (self.gaps, gaps),
                (self.missing, missing),
                (self.sources, sources),
                (self.reversals, reversals),
                (self.unquantified, unquantified),
            ):
                values.append(value)
            previous = item

    def status(self, start: int, stop: int, requested: int | None) -> dict:
        records = stop - start

        def inside(values: list[int]) -> int:
            return values[stop - 1] - values[start] if records else 0

        complete = requested is None or records == requested
        missing = inside(self.missing)
        gaps, sources = inside(self.gaps), inside(self.sources)
        reversals = inside(self.reversals)
        if requested is None:
            parts = ["All history", _plural(records, "record")]
        else:
            parts = [
                "Complete" if complete else "INCOMPLETE",
                f"{records:,} of {requested:,} records",
            ]
        parts.append(
            f"SPANS {_plural(missing, 'MISSING PERIOD')} in {_plural(gaps, 'break')}"
            if missing
            else "no missing periods"
        )
        if sources:
            parts.append(f"SPANS {_plural(sources, 'SOURCE CHANGE')}")
        if reversals:
            parts.append(f"SPANS {_plural(reversals, 'PERIOD REVERSAL')}")
        if inside(self.unquantified):
            parts.append(f"SPANS {_plural(inside(self.unquantified), 'UNQUANTIFIED BOUNDARY')}")
        return {
            "requested": requested,
            "records": records,
            "complete": complete,
            "spans_missing_periods": missing > 0,
            "missing_periods": missing,
            "breaks": inside(self.breaks),
            "source_changes": sources,
            "period_reversals": reversals,
            "unquantified_boundaries": inside(self.unquantified),
            "label": " · ".join(parts),
        }


def _check_size(size: int | None) -> None:
    if size is not None and (type(size) is not int or size < 1):
        raise ValueError("window size must be a positive integer, or None for all history")


def window_view(sequence: SequenceReport, size: int | None) -> WindowView:
    """Return the latest ``size`` records, or everything when ``size`` is None."""
    _check_size(size)
    total = len(sequence.items)
    start = 0 if size is None else max(total - size, 0)
    segments: list[list[ResultRecord]] = []
    previous_segment = None
    for item in sequence.items[start:]:
        if item.segment_id != previous_segment:
            segments.append([])
            previous_segment = item.segment_id
        segments[-1].append(item.record)
    return WindowView(
        tuple(tuple(segment) for segment in segments),
        _Breaks(sequence).status(start, total, size),
    )


def _shares(counts: Counter, labels: Iterable) -> dict:
    labels = tuple(labels)
    total = sum(counts[label] for label in labels)
    return {
        str(label): {
            "count": counts[label],
            "proportion": counts[label] / total if total else None,
        }
        for label in labels
    }


def _hot_cold(counts: Counter) -> dict:
    values = [counts[number] for number in NUMBER_LABELS]
    hot, cold = max(values), min(values)
    observed = hot > 0
    return {
        "hot_numbers": [n for n in NUMBER_LABELS if counts[n] == hot] if observed else [],
        "hot_count": hot,
        "cold_numbers": [n for n in NUMBER_LABELS if counts[n] == cold] if observed else [],
        "cold_count": cold,
    }


def summarize_window(view: WindowView) -> dict:
    records = view.records
    numbers = Counter(row.number for row in records)
    return {
        "status": view.status,
        "start_period": records[0].period_id if records else None,
        "end_period": records[-1].period_id if records else None,
        "frequencies": {
            "number": _shares(numbers, NUMBER_LABELS),
            "colour": _shares(Counter(row.colour for row in records), colour_space(records)),
            "size": _shares(Counter(row.size for row in records), SIZE_LABELS),
        },
        "hot_cold": _hot_cold(numbers),
    }


def rolling_columns(sequence: SequenceReport) -> list[str]:
    return [
        "window",
        "end_period",
        "start_period",
        "records",
        "complete",
        "spans_missing_periods",
        "missing_periods",
        "breaks",
        "source_changes",
        "label",
        "hot_numbers",
        "cold_numbers",
        *(f"number_{number}" for number in NUMBER_LABELS),
        *(f"colour_{label.replace('+', '_')}" for label in colour_space(sequence.records)),
        *(f"size_{label}" for label in SIZE_LABELS),
    ]


def rolling_rows(sequence: SequenceReport, sizes: Iterable[int] = WINDOW_SIZES) -> Iterator[dict]:
    """Yield one row per window size and ending record, warm-up rows included and labelled."""
    records = sequence.records
    breaks = _Breaks(sequence)
    colours = colour_space(records)
    for size in sizes:
        _check_size(size)
        counts = {field: Counter() for field in FIELDS}
        for index, record in enumerate(records):
            start = max(index + 1 - size, 0)
            for field in FIELDS:
                counts[field][getattr(record, field)] += 1
                if index >= size:
                    counts[field][getattr(records[index - size], field)] -= 1
            status = breaks.status(start, index + 1, size)
            hot_cold = _hot_cold(counts["number"])
            yield {
                "window": size,
                "end_period": record.period_id,
                "start_period": records[start].period_id,
                **{
                    key: status[key]
                    for key in (
                        "records",
                        "complete",
                        "spans_missing_periods",
                        "missing_periods",
                        "breaks",
                        "source_changes",
                        "label",
                    )
                },
                "hot_numbers": hot_cold["hot_numbers"],
                "cold_numbers": hot_cold["cold_numbers"],
                **{f"number_{number}": counts["number"][number] for number in NUMBER_LABELS},
                **{
                    f"colour_{label.replace('+', '_')}": counts["colour"][label]
                    for label in colours
                },
                **{f"size_{label}": counts["size"][label] for label in SIZE_LABELS},
            }

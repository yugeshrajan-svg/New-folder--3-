"""Order patterns inside unbroken segments: shapes, mirrors, repeats and streaks.

Counting functions take a ``(batch, records)`` matrix of label codes, so the
observed history and its random reorderings always go through the same code.
A comparison that would reach across a segment boundary is masked out.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from itertools import groupby
from operator import attrgetter

import numpy as np

SHAPES = ("ABAB", "AABB", "ABB", "ABBB")
MIRRORS = (3, 4, 5, 6)
BLOCKS = (3, 4)
REPEAT_WIDTHS = (3, 4, 5, 6)
DEFAULT_DRAGON_LENGTH = 5
_TOP_SEQUENCES = 10


@dataclass(frozen=True, slots=True)
class Encoded:
    codes: np.ndarray
    segment_ids: np.ndarray

    def same_segment(self, span: int) -> np.ndarray:
        """For each start, whether the record ``span`` places later is in the same segment."""
        if span >= len(self.segment_ids):
            return np.zeros(0, dtype=bool)
        return self.segment_ids[: len(self.segment_ids) - span] == self.segment_ids[span:]


def encode(segments: tuple, field: str, labels: tuple) -> Encoded:
    index = {label: code for code, label in enumerate(labels)}
    codes = [index[getattr(row, field)] for segment in segments for row in segment]
    ids = [number for number, segment in enumerate(segments) for _ in segment]
    return Encoded(np.array(codes, dtype=np.int16), np.array(ids, dtype=np.int64))


def _columns(batch: np.ndarray, width: int) -> list[np.ndarray]:
    starts = batch.shape[1] - width + 1
    return [batch[:, offset : offset + starts] for offset in range(width)]


def _count(matches: np.ndarray, data: Encoded, width: int) -> np.ndarray:
    return (matches & data.same_segment(width - 1)).sum(axis=1)


def shape_matches(batch: np.ndarray, name: str) -> np.ndarray:
    """Whether each starting position begins the shape; A and B always differ."""
    width = len(name)
    if name not in SHAPES:
        raise ValueError(f"unknown shape {name!r}")
    if batch.shape[1] < width:
        return np.zeros((batch.shape[0], 0), dtype=bool)
    cells = _columns(batch, width)
    a, b = cells[name.index("A")], cells[name.index("B")]
    matches = a != b
    for letter, cell in zip(name, cells, strict=True):
        matches = matches & (cell == (a if letter == "A" else b))
    return matches


def shape_counts(batch: np.ndarray, data: Encoded, name: str) -> np.ndarray:
    """Overlapping occurrences inside unbroken segments."""
    return _count(shape_matches(batch, name), data, len(name))


def mirror_matches(batch: np.ndarray, width: int) -> np.ndarray:
    """Positions that read the same in both directions and contain at least two labels."""
    if batch.shape[1] < width:
        return np.zeros((batch.shape[0], 0), dtype=bool)
    cells = _columns(batch, width)
    matches = np.ones(cells[0].shape, dtype=bool)
    varied = np.zeros(cells[0].shape, dtype=bool)
    for offset in range(width // 2):
        matches &= cells[offset] == cells[width - 1 - offset]
    for cell in cells[1:]:
        varied |= cell != cells[0]
    return matches & varied


def mirror_counts(batch: np.ndarray, data: Encoded, width: int) -> np.ndarray:
    return _count(mirror_matches(batch, width), data, width)


def block_repeat_counts(batch: np.ndarray, data: Encoded, block: int) -> np.ndarray:
    """A block repeated back to back (ABCABC, ABCDABCD).

    Blocks that are themselves a shorter cycle are excluded: constant runs are
    streaks, and ABABABAB is already counted as ABAB.
    """
    width = 2 * block
    if batch.shape[1] < width:
        return np.zeros(batch.shape[0], dtype=np.int64)
    cells = _columns(batch, width)
    matches = np.ones(cells[0].shape, dtype=bool)
    for offset in range(block):
        matches &= cells[offset] == cells[offset + block]
    for period in range(1, block):
        if block % period == 0:
            cycle = np.ones(cells[0].shape, dtype=bool)
            for offset in range(block - period):
                cycle &= cells[offset] == cells[offset + period]
            matches &= ~cycle
    return _count(matches, data, width)


def longest_runs(batch: np.ndarray, data: Encoded) -> np.ndarray:
    """Longest equal-label run in each row, never continuing past a segment boundary."""
    if batch.shape[1] == 0:
        return np.zeros(batch.shape[0], dtype=np.int64)
    longest = np.ones(batch.shape[0], dtype=np.int64)
    equal = (batch[:, 1:] == batch[:, :-1]) & data.same_segment(1)
    running = equal
    length = 1
    while running.size and (alive := running.any(axis=1)).any():
        length += 1
        longest[alive] = length
        running = running[:, :-1] & equal[:, length - 1 :]
    return longest


def repeating_sequences(segments: tuple, field: str, labels: tuple) -> dict:
    """Sequences seen at least twice, with the count independence alone would give."""
    values = [getattr(row, field) for segment in segments for row in segment]
    label_counts = Counter(values)
    share = {label: label_counts[label] / len(values) for label in labels} if values else {}
    by_width = {}
    longest = None
    for width in REPEAT_WIDTHS:
        seen: dict[tuple, list] = {}
        windows = 0
        for segment in segments:
            for start in range(len(segment) - width + 1):
                windows += 1
                key = tuple(getattr(row, field) for row in segment[start : start + width])
                entry = seen.setdefault(key, [0, segment[start].period_id, None])
                entry[0] += 1
                entry[2] = segment[start].period_id
        repeated = sorted(
            ((key, entry) for key, entry in seen.items() if entry[0] >= 2),
            key=lambda pair: (-pair[1][0], [labels.index(value) for value in pair[0]]),
        )
        if repeated:
            longest = width
        rows = []
        for key, (count, first, last) in repeated[:_TOP_SEQUENCES]:
            expected = float(windows)
            for value in key:
                expected *= share[value]
            rows.append(
                {
                    "values": list(key),
                    "count": count,
                    "expected_if_independent": expected,
                    "first_period": first,
                    "last_period": last,
                }
            )
        by_width[str(width)] = {
            "windows": windows,
            "repeated_sequences": len(repeated),
            "sequences": rows,
            "truncated": len(repeated) > len(rows),
        }
    return {
        "by_width": by_width,
        "longest_repeated_width": longest,
        "definition": (
            "Overlapping sequences seen at least twice inside unbroken segments. first_period "
            "and last_period are the starting periods of the first and last occurrence. The top "
            "entries were picked because they are frequent, so exceeding the expected count is "
            "not evidence on its own."
        ),
    }


def label_runs(segments: tuple, key: Callable) -> list[dict]:
    """Every maximal run of equal ``key`` values, never continuing past a segment."""
    runs = []
    for segment_id, segment in enumerate(segments):
        position = 0
        for value, grouped in groupby(segment, key=key):
            rows = list(grouped)
            runs.append(
                {
                    "value": value,
                    "length": len(rows),
                    "start_period": rows[0].period_id,
                    "end_period": rows[-1].period_id,
                    "segment_id": segment_id,
                    "cut_off_by_gap_or_end": position + len(rows) == len(segment),
                    "may_have_started_earlier": position == 0,
                }
            )
            position += len(rows)
    return runs


def dragon_streaks(segments: tuple, field: str, *, min_length: int = DEFAULT_DRAGON_LENGTH) -> dict:
    """Long same-label runs, and how often runs of each length went on to continue."""
    if type(min_length) is not int or min_length < 2:
        raise ValueError("dragon length must be an integer of at least 2")
    runs = label_runs(segments, attrgetter(field))
    longest = max((run["length"] for run in runs), default=0)
    continuation = []
    for length in range(1, longest + 1):
        continued = sum(run["length"] > length for run in runs)
        stopped = sum(run["length"] == length and not run["cut_off_by_gap_or_end"] for run in runs)
        observed = continued + stopped
        continuation.append(
            {
                "length": length,
                "next_observed": observed,
                "continued": continued,
                "continuation_rate": continued / observed if observed else None,
            }
        )
    return {
        "min_length": min_length,
        "dragons": [run for run in runs if run["length"] >= min_length],
        "longest": longest,
        "current": {key: runs[-1][key] for key in ("value", "length", "end_period")}
        if runs
        else None,
        "continuation": continuation,
        "definition": (
            f"A dragon is a same-label run of {min_length} or more inside one segment. "
            "Continuation counts use only streaks whose next result was recorded."
        ),
    }

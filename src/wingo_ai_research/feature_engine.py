"""Automatic past-only features for one unbroken segment at a time.

Row ``t`` describes what was known before result ``t``. Every calculation
below ends at index ``t - 1``; the result being described is never read. A
feature that needs more past results than the segment has is NaN, never
estimated. ``_generate`` is the only definition of the features: the fixed
catalogue is what it yields for an empty segment.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from dataclasses import dataclass

import numpy as np

from .colour import MEMBERSHIPS, memberships
from .domain import ResultRecord
from .pattern_sequences import SHAPES, mirror_matches, shape_matches
from .pattern_windows import WINDOW_SIZES
from .statistics import COLOUR_LABELS, SIZE_LABELS

CONTEXT_LEVELS = WINDOW_SIZES
MAX_LAG = 10
MAX_CONTEXT = max(CONTEXT_LEVELS)
GROUPS = {
    "previous_results": "The last 1 to 10 results",
    "rolling_shares": "Share of each label in the window",
    "recurrence": "Rounds since each number appeared",
    "transitions": "Which labels followed which in the window",
    "pattern_rates": "How often each pattern occurred in the window",
    "distribution": "Entropy, average, spread and variety",
    "hot_cold": "Highest and lowest number counts",
    "streaks": "Current and longest streaks",
}
_MIRRORS = {"mirror_ABA": 3, "mirror_ABBA": 4}
# Raise this whenever a calculation changes without renaming its feature.
_ENGINE_VERSION = "1"
_CHUNK = 4096


@dataclass(frozen=True, slots=True)
class Feature:
    name: str
    group: str
    context: int
    description: str
    window: int | None = None
    labels: tuple[str, ...] | None = None
    # Capped at its window, so a larger window already contains this value.
    nested: bool = False


@dataclass(frozen=True, slots=True)
class Codes:
    """Label codes for consecutive results of one segment."""

    numbers: np.ndarray
    colours: np.ndarray
    sizes: np.ndarray

    def __len__(self) -> int:
        return len(self.numbers)

    def take(self, index) -> Codes:
        return Codes(self.numbers[index], self.colours[index], self.sizes[index])


MEMBER_TABLE = np.array(
    [[member in memberships(label) for member in MEMBERSHIPS] for label in COLOUR_LABELS]
)


def encode_records(records: tuple[ResultRecord, ...]) -> Codes:
    return Codes(
        np.array([row.number for row in records], dtype=np.int64),
        np.array([COLOUR_LABELS.index(row.colour) for row in records], dtype=np.int64),
        np.array([SIZE_LABELS.index(row.size) for row in records], dtype=np.int64),
    )


def _one_hot(codes: np.ndarray, size: int) -> np.ndarray:
    return codes[:, None] == np.arange(size)


def _blank(values: np.ndarray, window: int) -> np.ndarray:
    values = np.array(values, dtype=float)
    values[:window] = np.nan
    return values


def _cumulative(flags: np.ndarray) -> np.ndarray:
    """``result[t]`` counts flags at indices below ``t``."""
    total = np.zeros((len(flags) + 1, *flags.shape[1:]), dtype=np.int32)
    np.cumsum(flags, axis=0, out=total[1:])
    return total


def _window_counts(cumulative: np.ndarray, window: int, width: int = 1) -> np.ndarray:
    """Events wholly inside the ``window`` results before each row.

    ``cumulative`` flags the index where an event of ``width`` results ends.
    """
    n = len(cumulative) - 1
    counts = np.zeros((n, *cumulative.shape[1:]), dtype=np.int64)
    if n > window:
        counts[window:] = cumulative[window:n] - cumulative[width - 1 : n - window + width - 1]
    return counts


def _entropy(counts: np.ndarray, window: int) -> np.ndarray:
    share = counts / window
    return -(share * np.log2(np.where(share > 0, share, 1.0))).sum(axis=1) + 0.0


def _runs(continues: np.ndarray, holds: np.ndarray) -> np.ndarray:
    """Length of the run ending at each index; zero where ``holds`` is false."""
    index = np.arange(len(holds))
    starts = np.where(continues, -1, index)
    return np.where(holds, index - np.maximum.accumulate(starts) + 1, 0) if len(holds) else index


def _longest(runs: np.ndarray, window: int) -> np.ndarray:
    """Longest run inside each window; a run that began earlier counts only its inside part."""
    n = len(runs)
    longest = np.zeros(n, dtype=np.int64)
    if n > window:
        views = np.lib.stride_tricks.sliding_window_view(runs, window)[: n - window]
        inside = np.arange(1, window + 1)
        for start in range(0, len(views), _CHUNK):
            part = views[start : start + _CHUNK]
            longest[window + start : window + start + len(part)] = np.minimum(part, inside).max(1)
    return longest


def _generate(codes: Codes, levels: tuple[int, ...]) -> Iterator[tuple[Feature, np.ndarray]]:
    n = len(codes)
    numbers, colours, sizes = codes.numbers, codes.colours, codes.sizes
    members = MEMBER_TABLE[colours]
    index = np.arange(n)

    def lagged(values: np.ndarray, lag: int) -> np.ndarray:
        result = np.full(n, np.nan)
        result[lag:] = values[: max(n - lag, 0)]
        return result

    for lag in range(1, MAX_LAG + 1):
        ago = "the latest result" if lag == 1 else f"the result {lag} rounds back"
        for name, values, labels, text in (
            ("number", numbers, None, "Number"),
            ("exact_colour", colours, COLOUR_LABELS, "Exact colour"),
            ("size", sizes, SIZE_LABELS, "Big or Small"),
        ):
            yield (
                Feature(
                    f"lag_{lag}_{name}",
                    "previous_results",
                    lag,
                    f"{text} of {ago}",
                    labels=labels,
                ),
                lagged(values, lag),
            )
        for column, member in enumerate(MEMBERSHIPS):
            yield (
                Feature(
                    f"lag_{lag}_member_{member}",
                    "previous_results",
                    lag,
                    f"1 if {ago} includes {member}",
                ),
                lagged(members[:, column], lag),
            )

    last = np.maximum(index - 1, 0)
    fields = (
        ("number", numbers, 10, tuple(map(str, range(10)))),
        ("exact_colour", colours, len(COLOUR_LABELS), COLOUR_LABELS),
        ("size", sizes, len(SIZE_LABELS), SIZE_LABELS),
    )
    label_flags = {name: _one_hot(values, size) for name, values, size, _ in fields}
    label_totals = {name: _cumulative(flags) for name, flags in label_flags.items()}
    member_totals = _cumulative(members)

    pair_totals = {}
    for name, values, size, _ in fields:
        pairs = np.zeros((n, size * size), dtype=bool)
        if n > 1:
            pairs[index[1:], values[:-1] * size + values[1:]] = True
        pair_totals[name] = _cumulative(pairs)

    pattern_totals = {}
    for name, values, _, _ in fields:
        for shape in (*SHAPES, *_MIRRORS):
            width = _MIRRORS.get(shape, len(shape))
            batch = values[None, :]
            matches = (
                mirror_matches(batch, width) if shape in _MIRRORS else shape_matches(batch, shape)
            )[0]
            ends = np.zeros(n, dtype=bool)
            ends[width - 1 :][: len(matches)] = matches
            pattern_totals[shape, name] = (_cumulative(ends), width)

    runs = {}
    for name, values, _, _ in fields:
        same = np.zeros(n, dtype=bool)
        same[1:] = values[1:] == values[:-1]
        runs[name] = _runs(same, np.ones(n, dtype=bool))
    for column, member in enumerate(MEMBERSHIPS):
        holds = members[:, column]
        same = np.zeros(n, dtype=bool)
        same[1:] = holds[1:] & holds[:-1]
        runs[f"member_{member}"] = _runs(same, holds)

    # Latest index at or before each position where every number was seen; -1 if never.
    seen = np.where(label_flags["number"], index[:, None], -1)
    seen = np.maximum.accumulate(seen, axis=0) if n else seen
    before = np.full((n, 10), -1)
    before[1:] = seen[:-1]
    since = index[:, None] - before
    # For the number at each index, how many rounds earlier it appeared before that.
    repeat = index - before[index, numbers]
    repeat_before = np.where(before[index, numbers] < 0, MAX_CONTEXT + 1, repeat)[last]

    for window in levels:
        tag = f"_w{window}"
        within = f"in the last {window}"

        def feature(name, group, text, values, *, nested=False, window=window, tag=tag):
            return (
                Feature(f"{name}{tag}", group, window, text, window=window, nested=nested),
                _blank(values, window),
            )

        counts = {name: _window_counts(total, window) for name, total in label_totals.items()}
        member_counts = _window_counts(member_totals, window)
        for name, _, _, labels in fields[:2]:
            for code, label in enumerate(labels):
                yield feature(
                    f"share_{name}_{label.replace('+', '_')}",
                    "rolling_shares",
                    f"Share of {name.replace('_', ' ')} {label} {within}",
                    counts[name][:, code] / window,
                )
        for column, member in enumerate(MEMBERSHIPS):
            yield feature(
                f"share_member_{member}",
                "rolling_shares",
                f"Share of results that include {member} {within}",
                member_counts[:, column] / window,
            )
        yield feature(
            "share_size_big",
            "rolling_shares",
            f"Share of Big {within}",
            counts["size"][:, SIZE_LABELS.index("big")] / window,
        )

        for number in range(10):
            yield feature(
                f"rounds_since_number_{number}",
                "recurrence",
                f"Rounds since {number} appeared; {window + 1} means not {within}",
                np.minimum(since[:, number], window + 1),
                nested=True,
            )
        yield feature(
            "last_number_previous_gap",
            "recurrence",
            f"Rounds between the latest number and its previous appearance; "
            f"{window} means none {within}",
            np.minimum(repeat_before, window),
            nested=True,
        )

        for name, values, size, labels in fields:
            pairs = _window_counts(pair_totals[name], window, 2)
            if name == "size":
                for first, a in enumerate(labels):
                    for second, b in enumerate(labels):
                        yield feature(
                            f"pair_size_{a}_{b}",
                            "transitions",
                            f"Share of {a} followed by {b} {within}",
                            pairs[:, first * size + second] / (window - 1),
                        )
            followed = pairs.reshape(n, size, size)[index, values[last]] if n else pairs
            for code, label in enumerate(labels):
                yield feature(
                    f"after_last_{name}_{label.replace('+', '_')}",
                    "transitions",
                    f"Times {label} followed the current latest {name.replace('_', ' ')} {within}",
                    followed[:, code],
                )

        for (shape, name), (total, width) in pattern_totals.items():
            yield feature(
                f"rate_{shape}_{name}",
                "pattern_rates",
                f"Share of positions {within} that form {shape.replace('_', ' ')} "
                f"by {name.replace('_', ' ')}",
                _window_counts(total, window, width) / (window - width + 1),
            )

        for name, _, _, _ in fields:
            yield feature(
                f"entropy_{name}",
                "distribution",
                f"Entropy of {name.replace('_', ' ')} {within}, in bits",
                _entropy(counts[name], window),
            )
        mean = counts["number"] @ np.arange(10) / window
        square = counts["number"] @ np.arange(10) ** 2 / window
        yield feature("number_mean", "distribution", f"Average number {within}", mean)
        yield feature(
            "number_std",
            "distribution",
            f"Standard deviation of the numbers {within}",
            np.sqrt(np.maximum(square - mean**2, 0.0)),
        )
        yield feature(
            "distinct_numbers",
            "distribution",
            f"How many different numbers appeared {within}",
            (counts["number"] > 0).sum(axis=1),
        )

        high, low = counts["number"].max(axis=1), counts["number"].min(axis=1)
        latest = counts["number"][index, numbers[last]]
        for name, text, values in (
            ("hot_count", "Count of the hottest number", high),
            ("cold_count", "Count of the coldest number", low),
            ("hot_ties", "Numbers tied as hottest", (counts["number"].T == high).sum(axis=0)),
            ("cold_ties", "Numbers tied as coldest", (counts["number"].T == low).sum(axis=0)),
            ("last_number_is_hot", "1 if the latest number is a hottest one", latest == high),
            ("last_number_is_cold", "1 if the latest number is a coldest one", latest == low),
        ):
            yield feature(name, "hot_cold", f"{text} {within}", values)

        for name, lengths in runs.items():
            label = (
                f"results including {name.removeprefix('member_')}"
                if name.startswith("member_")
                else f"the same {name.replace('_', ' ')}"
            )
            yield feature(
                f"streak_{name}",
                "streaks",
                f"Current streak of {label}, up to {window}",
                np.minimum(lengths[last], window),
                nested=True,
            )
            yield feature(
                f"longest_streak_{name}",
                "streaks",
                f"Longest streak of {label} {within}",
                _longest(lengths, window),
            )


_EMPTY = Codes(*(np.zeros(0, dtype=np.int64) for _ in range(3)))
CATALOGUE = tuple(feature for feature, _ in _generate(_EMPTY, CONTEXT_LEVELS))
CATALOGUE_VERSION = hashlib.sha256(
    "\n".join((_ENGINE_VERSION, *(feature.name for feature in CATALOGUE))).encode()
).hexdigest()[:16]


def dataset_features(level: int) -> list[int]:
    """Catalogue positions usable, without blanks, once ``level`` past results exist."""
    if level not in CONTEXT_LEVELS:
        raise ValueError(f"context level must be one of {CONTEXT_LEVELS}")
    return [
        position
        for position, feature in enumerate(CATALOGUE)
        if feature.context <= level and (not feature.nested or feature.window == level)
    ]


def compute_codes(codes: Codes, *, levels: tuple[int, ...] = CONTEXT_LEVELS) -> np.ndarray:
    """Feature matrix for one segment, in catalogue order for the chosen windows."""
    return np.column_stack([values for _, values in _generate(codes, levels)])


def compute_features(records: tuple[ResultRecord, ...], *, start: int = 0) -> np.ndarray:
    """Features for ``records[start:]`` of one unbroken segment.

    Nothing looks back further than the largest window, so a partial
    calculation reads only that much earlier history.
    """
    offset = max(start - MAX_CONTEXT, 0)
    if start >= len(records):
        return np.zeros((0, len(CATALOGUE)))
    return compute_codes(encode_records(records[offset:]))[start - offset :]


def decode(feature: Feature, value: float) -> int | float | str | None:
    """Stored number to its readable value: a label, a whole number, a decimal or blank."""
    if np.isnan(value):
        return None
    if feature.labels:
        return feature.labels[int(value)]
    return int(value) if float(value).is_integer() else float(value)

"""Past-only features and ordered walk-forward fold definitions.

These helpers prepare data; they do not fit an estimator or preprocessing
transformer. Categorical encoding/scaling must later be fitted inside each
training fold. One-step retrospective testing may use an earlier test round's
observed result after that round has completed, never a future result.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from math import sqrt

from .domain import COLOURS, SIZES
from .research_sequence import SequenceReport

FeatureValue = int | float | str


@dataclass(frozen=True, slots=True)
class FeatureRow:
    target_period_id: str
    target_timestamp: datetime | None
    event_timestamp_available: bool
    segment_id: int
    features: dict[str, FeatureValue]
    number: int
    colour: str
    size: str


@dataclass(frozen=True, slots=True)
class FeatureDataset:
    rows: tuple[FeatureRow, ...]
    feature_names: tuple[str, ...]
    excluded_warmup_rows: int
    order: str
    chronology_verified: bool
    warnings: tuple[str, ...]
    lags: int
    rolling_window: int

    def to_frame(self):
        """Return only predictor columns; targets/IDs/timestamps are separate.

        Pandas is imported lazily so validation/storage and basic feature
        preparation remain available in a minimal desktop installation.
        """
        import pandas as pd

        return pd.DataFrame([row.features for row in self.rows], columns=self.feature_names)

    def targets_frame(self):
        """Return target/ordering metadata, deliberately separate from X."""
        import pandas as pd

        return pd.DataFrame(
            [
                {
                    "target_period_id": row.target_period_id,
                    "target_timestamp": row.target_timestamp,
                    "event_timestamp_available": row.event_timestamp_available,
                    "segment_id": row.segment_id,
                    "target_number": row.number,
                    "target_colour": row.colour,
                    "target_size": row.size,
                }
                for row in self.rows
            ],
            columns=[
                "target_period_id",
                "target_timestamp",
                "event_timestamp_available",
                "segment_id",
                "target_number",
                "target_colour",
                "target_size",
            ],
        )


@dataclass(frozen=True, slots=True)
class WalkForwardFold:
    train_indices: range
    test_indices: range

    @property
    def train_start(self) -> int:
        return self.train_indices.start

    @property
    def train_stop(self) -> int:
        return self.train_indices.stop

    @property
    def test_start(self) -> int:
        return self.test_indices.start

    @property
    def test_stop(self) -> int:
        return self.test_indices.stop


def _positive_integer(name: str, value: int) -> None:
    if type(value) is not int or value < 1:
        raise ValueError(f"{name} must be a positive integer")


def build_features(
    sequence: SequenceReport, *, lags: int = 3, rolling_window: int = 5
) -> FeatureDataset:
    """Build a row only after a complete contiguous past context exists.

    For each target at index t, lag/rolling fields read only completed records
    with indices less than t in the same segment. The target outcome is stored
    as a label and never contributes to its own feature values. A source change
    or missing period resets warm-up. No rows are synthesized or imputed.
    """
    if not isinstance(sequence, SequenceReport):
        raise ValueError("sequence must be a SequenceReport")
    _positive_integer("lags", lags)
    _positive_integer("rolling_window", rolling_window)
    feature_names: list[str] = []
    for lag in range(1, lags + 1):
        feature_names.extend((f"lag_{lag}_number", f"lag_{lag}_colour", f"lag_{lag}_size"))
    feature_names.extend(("rolling_number_mean", "rolling_number_std"))
    feature_names.extend(f"rolling_number_{number}_count" for number in range(10))
    feature_names.extend(f"rolling_number_{number}_frequency" for number in range(10))
    feature_names.extend(f"rolling_colour_{colour}_count" for colour in sorted(COLOURS))
    feature_names.extend(f"rolling_size_{size}_count" for size in sorted(SIZES))
    required_context = max(lags, rolling_window)
    rows: list[FeatureRow] = []
    excluded = 0
    for segment_id, segment in enumerate(sequence.segments):
        for position, target in enumerate(segment):
            if position < required_context:
                excluded += 1
                continue
            values: dict[str, FeatureValue] = {}
            for lag in range(1, lags + 1):
                past = segment[position - lag]
                values[f"lag_{lag}_number"] = past.number
                values[f"lag_{lag}_colour"] = past.colour
                values[f"lag_{lag}_size"] = past.size
            window = segment[position - rolling_window : position]
            number_counts = Counter(row.number for row in window)
            colour_counts = Counter(row.colour for row in window)
            size_counts = Counter(row.size for row in window)
            mean = sum(row.number for row in window) / rolling_window
            values["rolling_number_mean"] = mean
            values["rolling_number_std"] = sqrt(
                sum((row.number - mean) ** 2 for row in window) / rolling_window
            )
            values.update(
                {f"rolling_number_{number}_count": number_counts[number] for number in range(10)}
            )
            values.update(
                {
                    f"rolling_number_{number}_frequency": number_counts[number] / rolling_window
                    for number in range(10)
                }
            )
            values.update(
                {
                    f"rolling_colour_{colour}_count": colour_counts[colour]
                    for colour in sorted(COLOURS)
                }
            )
            values.update(
                {f"rolling_size_{size}_count": size_counts[size] for size in sorted(SIZES)}
            )
            available = target.timestamp_kind == "event"
            rows.append(
                FeatureRow(
                    target.period_id,
                    target.timestamp if available else None,
                    available,
                    segment_id,
                    values,
                    target.number,
                    target.colour,
                    target.size,
                )
            )
    warnings = (
        *sequence.warnings,
        "Predictor columns exclude target outcomes and ordering metadata. Fit encoders, "
        "scalers, calibration, and model selection only on each training fold.",
        "Features assume one-step evaluation: an earlier completed test result may become "
        "past context for the next test round; this is not a multi-step forecast.",
    )
    return FeatureDataset(
        tuple(rows),
        tuple(feature_names),
        excluded,
        sequence.order,
        sequence.chronology_verified,
        warnings,
        lags,
        rolling_window,
    )


def walk_forward_folds(
    dataset: FeatureDataset,
    *,
    min_train_size: int,
    test_size: int = 1,
    step: int | None = None,
    max_train_size: int | None = None,
) -> tuple[WalkForwardFold, ...]:
    """Define non-shuffled folds with all train rows strictly before test rows.

    A final partial test fold is kept. Default step equals test_size, so test
    folds do not overlap. Explicit smaller steps intentionally overlap tests;
    a downstream evaluator must identify those repeated retrospective targets.
    Index ranges stay compact; expanding training histories are not copied
    into quadratic-size tuples. Stop boundaries are exclusive, as in slicing.
    Ordering retains the dataset's chronology caveat; period-proxy folds do
    not establish source event chronology on their own.
    """
    if not isinstance(dataset, FeatureDataset):
        raise ValueError("dataset must be a FeatureDataset")
    _positive_integer("min_train_size", min_train_size)
    _positive_integer("test_size", test_size)
    step = test_size if step is None else step
    _positive_integer("step", step)
    if max_train_size is not None:
        _positive_integer("max_train_size", max_train_size)
        if max_train_size < min_train_size:
            raise ValueError("max_train_size must be at least min_train_size")
    folds: list[WalkForwardFold] = []
    for test_start in range(min_train_size, len(dataset.rows), step):
        train_start = 0 if max_train_size is None else max(test_start - max_train_size, 0)
        folds.append(
            WalkForwardFold(
                range(train_start, test_start),
                range(test_start, min(test_start + test_size, len(dataset.rows))),
            )
        )
    return tuple(folds)

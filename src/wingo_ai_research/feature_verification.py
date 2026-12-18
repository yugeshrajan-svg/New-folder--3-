"""Check generated features and stored history against chance.

Existing tests are reused, not repeated: Phase 2 supplies the chi-square,
binomial and runs tests and the random baseline; Phase 3A supplies the
independence tests. New here are confidence intervals and one screen that
compares every feature with every next outcome.

The screen trains nothing. It reorders the results inside each segment,
rebuilds every feature from the reordered results, and asks how often the
strongest link anywhere would be as strong as the links actually seen. That
answers the question for thousands of pairs at once.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterator

import numpy as np

from .colour import MEMBERSHIPS, membership_counts, memberships
from .dataset_audit import classification_issues, expected_labels
from .domain import ResultRecord
from .evaluation import run_uniform_baseline
from .feature_engine import (
    CATALOGUE,
    CONTEXT_LEVELS,
    MEMBER_TABLE,
    Codes,
    compute_codes,
    dataset_features,
    encode_records,
)
from .pattern_analysis import CONSISTENT, NOT_ENOUGH, UNUSUAL, analyze_patterns
from .pattern_models import MIN_GROUP
from .pattern_windows import reference_distribution
from .research_sequence import SequenceReport
from .statistics import COLOUR_LABELS, SIZE_LABELS, analyze_history

DEFAULT_LEVEL = 10
DEFAULT_REORDERINGS = 999
_LARGE_HISTORY = 5_000
_LARGE_HISTORY_REORDERINGS = 199
CHUNK = 4096
# A pair is tested only if this many rows differ from the feature's lowest value and from its
# highest, and the outcome both happens and fails to happen at least MIN_OUTCOME_ROWS times.
MIN_FEATURE_ROWS = 10
MIN_OUTCOME_ROWS = 5
OUTCOMES = (
    *(f"next number is {number}" for number in range(10)),
    "next is Big",
    *(f"next includes {member}" for member in MEMBERSHIPS),
)


def wilson_interval(count: int, total: int, confidence: float) -> tuple[float, float] | None:
    if not total:
        return None
    from scipy.stats import binomtest

    interval = binomtest(count, total).proportion_ci(confidence, method="wilson")
    return float(interval.low), float(interval.high)


def confidence_intervals(records: list[ResultRecord], *, significance: float = 0.05) -> list[dict]:
    """Wilson intervals for every label share, alone and simultaneous within each field."""
    records = list(records)
    total = len(records)
    standard = not classification_issues(records)
    colours = Counter(row.colour for row in records)
    sizes = Counter(row.size for row in records)
    numbers = Counter(str(row.number) for row in records)
    expected_members = Counter(
        member for number in range(10) for member in memberships(expected_labels(number)[0])
    )
    fields = {
        "number": (
            {str(number): numbers[str(number)] for number in range(10)},
            reference_distribution("number", records),
        ),
        "exact_colour": (
            {label: colours[label] for label in COLOUR_LABELS},
            reference_distribution("colour", records),
        ),
        "colour_membership": (
            membership_counts(records),
            {member: expected_members[member] / 10 for member in MEMBERSHIPS} if standard else None,
        ),
        "size": (
            {label: sizes[label] for label in SIZE_LABELS},
            reference_distribution("size", records),
        ),
    }
    rows = []
    for field, (counts, references) in fields.items():
        for label, count in counts.items():
            # Exact violet alone does not occur under the declared profile.
            reference = None if references is None else references.get(label, 0.0)
            wide = wilson_interval(count, total, 1 - significance / len(counts))
            rows.append(
                {
                    "field": field,
                    "label": label,
                    "count": count,
                    "records": total,
                    "share": count / total if total else None,
                    "interval_95": wilson_interval(count, total, 1 - significance),
                    "simultaneous_95": wide,
                    "reference": reference,
                    "reference_inside": None
                    if wide is None or reference is None
                    else wide[0] - 1e-12 <= reference <= wide[1] + 1e-12,
                }
            )
    return rows


class _Screen:
    """Correlations between one training set's features and the next outcomes."""

    def __init__(self, segments: list[Codes], level: int):
        self.segments = [codes for codes in segments if len(codes) > level]
        self.level = level
        self.levels = tuple(size for size in CONTEXT_LEVELS if size <= level)
        self.rows = sum(len(codes) - level for codes in self.segments)
        positions = dataset_features(level)
        self.feature_names = [CATALOGUE[position].name for position in positions]
        # Colours have no order, so each earlier colour becomes one yes/no column per label.
        source, code, names = [], [], []
        for position in positions:
            feature = CATALOGUE[position]
            options = enumerate(feature.labels) if len(feature.labels or ()) > 2 else [(-1, "")]
            for value, label in options:
                source.append(position)
                code.append(value)
                names.append((feature.name, label))
        self.names = names
        self._source, self._code = np.array(source), np.array(code)

    def _blocks(self, segments: list[Codes]) -> Iterator[tuple[np.ndarray, np.ndarray]]:
        for codes in segments:
            for start in range(self.level, len(codes), CHUNK):
                part = codes.take(slice(start - self.level, start + CHUNK))
                # Windows up to ``level`` come first in the catalogue, so positions still match.
                values = compute_codes(part, levels=self.levels)[self.level :, self._source]
                labelled = self._code >= 0
                values[:, labelled] = values[:, labelled] == self._code[labelled]
                target = part.take(slice(self.level, None))
                yield (
                    values,
                    np.column_stack(
                        [
                            target.numbers[:, None] == np.arange(10),
                            target.sizes == SIZE_LABELS.index("big"),
                            MEMBER_TABLE[target.colours],
                        ]
                    ).astype(float),
                )

    def correlations(self, segments: list[Codes]) -> np.ndarray:
        """One row per feature column, one column per outcome; NaN without enough variation."""
        columns = len(self.names)
        low, high = np.full(columns, np.inf), np.full(columns, -np.inf)
        at_low, at_high = np.zeros(columns, dtype=int), np.zeros(columns, dtype=int)
        sum_x, sum_xx = np.zeros(columns), np.zeros(columns)
        sum_y, sum_xy = np.zeros(len(OUTCOMES)), np.zeros((columns, len(OUTCOMES)))
        for x, y in self._blocks(segments):
            low_here, high_here = x.min(axis=0), x.max(axis=0)
            at_low = np.where(low_here < low, 0, at_low)
            at_high = np.where(high_here > high, 0, at_high)
            low, high = np.minimum(low, low_here), np.maximum(high, high_here)
            at_low += (x == low).sum(axis=0)
            at_high += (x == high).sum(axis=0)
            sum_x += x.sum(axis=0)
            sum_xx += (x * x).sum(axis=0)
            sum_y += y.sum(axis=0)
            sum_xy += x.T @ y
        n = self.rows
        varied = np.minimum(n - at_low, n - at_high) >= MIN_FEATURE_ROWS
        both = np.minimum(sum_y, n - sum_y) >= MIN_OUTCOME_ROWS
        spread_x = np.sqrt(np.maximum(sum_xx / n - (sum_x / n) ** 2, 0))
        spread_y = np.sqrt(np.maximum(sum_y / n * (1 - sum_y / n), 0))
        result = np.full(sum_xy.shape, np.nan)
        usable = varied[:, None] & both[None, :]
        shared = sum_xy / n - np.outer(sum_x / n, sum_y / n)
        result[usable] = (shared[usable]) / np.outer(spread_x, spread_y)[usable]
        return result


def _check(level: int, reorderings: int | None, seed: int) -> None:
    dataset_features(level)
    if reorderings is not None and (type(reorderings) is not int or reorderings < 1):
        raise ValueError("reorderings must be a positive integer")
    if type(seed) is not int or seed < 0:
        raise ValueError("seed must be a non-negative integer")


def feature_screen(
    sequence: SequenceReport,
    *,
    level: int = DEFAULT_LEVEL,
    reorderings: int | None = None,
    seed: int = 1729,
    significance: float = 0.05,
) -> dict:
    """Compare every feature with every next outcome, adjusted for all pairs together."""
    _check(level, reorderings, seed)
    segments = [encode_records(segment) for segment in sequence.segments]
    screen = _Screen(segments, level)
    if reorderings is None:
        reorderings = (
            DEFAULT_REORDERINGS if screen.rows <= _LARGE_HISTORY else _LARGE_HISTORY_REORDERINGS
        )
    pairs_possible = len(screen.names) * len(OUTCOMES)
    result = {
        "status": "not_applicable",
        "reason": None,
        "level": level,
        "rows": screen.rows,
        "features": len(screen.feature_names),
        "feature_names": screen.feature_names,
        "columns": len(screen.names),
        "outcomes": list(OUTCOMES),
        "random_reorderings": reorderings,
        "seed": seed,
        "significance": significance,
        "pairs_tested": 0,
        "pairs_without_enough_variation": pairs_possible,
        "unusual": 0,
        "unadjusted_below_significance": 0,
        "verdict": NOT_ENOUGH,
        "pairs": [],
    }
    if screen.rows < MIN_GROUP:
        result["reason"] = (
            f"Needs at least {MIN_GROUP} rows with {level} past results; found {screen.rows}."
        )
        return result

    rng = np.random.default_rng(seed)
    links = np.empty((reorderings + 1, len(screen.names), len(OUTCOMES)))
    links[0] = screen.correlations(screen.segments)
    for index in range(1, reorderings + 1):
        links[index] = screen.correlations(
            [codes.take(rng.permutation(len(codes))) for codes in screen.segments]
        )
    tested = ~np.isnan(links[0])
    if not tested.any():
        result["reason"] = "No feature and outcome both vary enough to compare."
        return result

    # Centre and spread include the real order, so every ordering is treated alike.
    known = ~np.isnan(links)
    count = known.sum(axis=0)
    filled = np.where(known, links, 0.0)
    centre = filled.sum(axis=0) / np.maximum(count, 1)
    distance = np.where(known, links - centre, 0.0)
    spread = np.sqrt((distance**2).sum(axis=0) / np.maximum(count, 1))
    strength = np.divide(
        np.abs(distance), spread, out=np.zeros_like(distance), where=spread > 1e-12
    )
    strongest = np.sort(strength[1:].max(axis=(1, 2)))
    at_least = reorderings - np.searchsorted(strongest, strength[0] - 1e-9)
    adjusted = (1 + at_least) / (reorderings + 1)
    single = (1 + (strength[1:] >= strength[0] - 1e-9).sum(axis=0)) / (reorderings + 1)

    pairs = []
    for row, column in np.argwhere(tested):
        name, label = screen.names[row]
        pairs.append(
            {
                "feature": name,
                "label": label,
                "outcome": OUTCOMES[column],
                "correlation": float(links[0, row, column]),
                "chance_average": float(centre[row, column]),
                "strength": float(strength[0, row, column]),
                "p_value": float(single[row, column]),
                "adjusted_p_value": float(adjusted[row, column]),
                "verdict": UNUSUAL if adjusted[row, column] < significance else CONSISTENT,
            }
        )
    # Rounded so that exact ties keep one order regardless of floating-point noise.
    pairs.sort(
        key=lambda item: (
            -round(item["strength"], 9),
            item["feature"],
            item["label"],
            item["outcome"],
        )
    )
    unusual = sum(item["verdict"] == UNUSUAL for item in pairs)
    result.update(
        status="performed",
        pairs_tested=len(pairs),
        pairs_without_enough_variation=pairs_possible - len(pairs),
        unusual=unusual,
        unadjusted_below_significance=sum(item["p_value"] < significance for item in pairs),
        verdict=UNUSUAL if unusual else CONSISTENT,
        pairs=pairs,
    )
    return result


def _standard_tests(sequence: SequenceReport, patterns: dict, significance: float) -> list[dict]:
    """Phase 2 and Phase 3A results in one shape, keeping each phase's own adjustment."""
    phase2 = analyze_history(sequence, significance=significance)["randomness_tests"]["tests"]
    independence = [
        item for item in patterns["hypotheses"] if item["family"] in ("markov", "autocorrelation")
    ]
    rows = []
    for source, items in (("Phase 2", phase2), ("Phase 3A", independence)):
        for item in items:
            performed = item["status"] == "performed"
            rows.append(
                {
                    "source": source,
                    "id": item["id"],
                    "name": item["name"],
                    "field": item.get("field", "size" if "size" in item["id"] else "number"),
                    "p_value": item["p_value"],
                    "adjusted_p_value": item["holm_adjusted_p_value"],
                    "verdict": NOT_ENOUGH
                    if not performed
                    else UNUSUAL
                    if item["reject_null_after_holm"]
                    else CONSISTENT,
                    "reason": item.get("reason"),
                }
            )
    return rows


def _random_baseline(sequence: SequenceReport, level: int, seed: int, significance: float) -> dict:
    """The Phase 2 random guesser on the same rounds, with the range chance would allow."""
    records = sequence.records
    classes = reference_distribution("colour", records)
    run = run_uniform_baseline(
        sequence,
        seed=seed,
        context_window=level,
        # The same declared labels, in the same order, as the Phase 2 reference.
        colour_classes=None
        if classes is None
        else [label for label in COLOUR_LABELS if classes.get(label)],
    )
    targets = []
    for target, summary in run.summaries().items():
        interval = wilson_interval(summary["correct"], summary["total"], 1 - significance)
        chance = 1 / len(run.class_spaces[target])
        targets.append(
            {
                "target": target,
                "total": summary["total"],
                "correct": summary["correct"],
                "accuracy": summary["accuracy"],
                "interval_95": interval,
                "chance_rate": chance,
                "chance_inside": None if interval is None else interval[0] <= chance <= interval[1],
            }
        )
    return {
        "model": run.model_name,
        "seed": seed,
        "context_window": level,
        "eligible_rounds": run.eligible_targets,
        "targets": targets,
        "note": "Random guesses, not added to the stored prediction ledger. Any later method must "
        "beat this range on new records, not on the records used to develop it.",
    }


def verify_features(
    sequence: SequenceReport,
    *,
    level: int = DEFAULT_LEVEL,
    reorderings: int | None = None,
    seed: int = 1729,
    permutations: int | None = None,
    significance: float = 0.05,
) -> dict:
    """Every check in one JSON-safe report."""
    _check(level, reorderings, seed)
    patterns = analyze_patterns(
        sequence, seed=seed, permutations=permutations, significance=significance
    )
    screen = feature_screen(
        sequence, level=level, reorderings=reorderings, seed=seed, significance=significance
    )
    tests = _standard_tests(sequence, patterns, significance)
    intervals = confidence_intervals(list(sequence.records), significance=significance)
    warnings = list(patterns["warnings"])
    if screen["status"] == "performed":
        if 1 / (screen["random_reorderings"] + 1) >= significance:
            warnings.append(
                f"{screen['random_reorderings']} reorderings are too few to flag any feature. "
                f"Use at least {math.ceil(1 / significance)}."
            )
        if screen["rows"] < 10 * screen["features"]:
            warnings.append(
                f"{screen['rows']} rows for {screen['features']} features: a model fitted to this "
                "set would mostly learn noise."
            )
    groups = {
        "standard_tests": [item["verdict"] for item in tests],
        "feature_screen": [screen["verdict"]],
    }
    verdicts = [verdict for group in groups.values() for verdict in group]
    return {
        "record_count": len(sequence.records),
        "settings": {
            "order": sequence.order,
            "level": level,
            "seed": seed,
            "significance": significance,
            "random_reorderings": screen["random_reorderings"],
            "pattern_reorderings": patterns["settings"]["random_reorderings"],
        },
        "standard_tests": tests,
        "confidence_intervals": intervals,
        "random_baseline": _random_baseline(sequence, level, seed, significance),
        "feature_screen": screen,
        "summary": {
            "checks": len(verdicts),
            "unusual": verdicts.count(UNUSUAL),
            "not_enough_data": verdicts.count(NOT_ENOUGH),
            "shares_outside_reference": sum(
                item["reference_inside"] is False for item in intervals
            ),
            "false_alarm_rule": (
                f"Phase 2 tests, Phase 3A tests and the feature screen are each held to a "
                f"{significance:.0%} chance of any false alarm, so up to {3 * significance:.0%} "
                "across all three."
            ),
        },
        "warnings": warnings,
        "interpretation": (
            "These checks describe past records. A link marked unusual is a research hypothesis "
            "to confirm on new records, not a prediction rule, and 'consistent with chance' does "
            "not prove the results are random."
        ),
    }

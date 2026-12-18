"""Phase 3 pattern analysis: one JSON-safe report read by the CLI, exporter and desktop tab.

Every pattern is a research hypothesis. Observed values are compared with
seeded random reorderings of the same records, and all comparisons share one
Holm adjustment. Nothing here is a prediction rule.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable

import numpy as np

from .dataset_audit import PROFILE_NAME
from .domain import ResultRecord
from .pattern_models import (
    MIN_GROUP,
    bayesian_labels,
    change_point_scan,
    dependence_g,
    entropy_summary,
    lag_association,
    markov_chain,
    markov_order_evidence,
    recent_window_g,
)
from .pattern_sequences import (
    BLOCKS,
    DEFAULT_DRAGON_LENGTH,
    MIRRORS,
    SHAPES,
    Encoded,
    block_repeat_counts,
    dragon_streaks,
    encode,
    longest_runs,
    mirror_counts,
    repeating_sequences,
    shape_counts,
)
from .pattern_windows import (
    FIELDS,
    WINDOW_SIZES,
    field_labels,
    reference_distribution,
    summarize_window,
    window_view,
)
from .research_sequence import SequenceReport, build_sequence
from .statistics import _holm_adjust

MAX_LAG = 10
DEFAULT_PERMUTATIONS = 4999
_LARGE_HISTORY = 20_000
_LARGE_HISTORY_PERMUTATIONS = 1999
# Matrix cells handled at once, which bounds memory for long histories.
_BATCH_CELLS = 2_000_000

UNUSUAL = "unusual in this sample · unverified hypothesis"
CONSISTENT = "consistent with chance"
NOT_ENOUGH = "not enough data"

_MIRROR_NAMES = {3: "ABA", 4: "ABBA", 5: "5 wide", 6: "6 wide"}
_BLOCK_NAMES = {3: "ABCABC", 4: "ABCDABCD"}


def _counts(batch: np.ndarray, data: Encoded) -> dict[str, np.ndarray]:
    """Every order-based count, keyed by the hypothesis it belongs to."""
    return {
        **{f"shape:{name}": shape_counts(batch, data, name) for name in SHAPES},
        **{f"repeat:{block}": block_repeat_counts(batch, data, block) for block in BLOCKS},
        **{f"mirror:{width}": mirror_counts(batch, data, width) for width in MIRRORS},
        "streak:longest": longest_runs(batch, data),
    }


def _order_patterns(data: Encoded) -> dict:
    values = {key: int(value[0]) for key, value in _counts(data.codes[None, :], data).items()}
    return {
        "shapes": {name: values[f"shape:{name}"] for name in SHAPES},
        "block_repeats": {_BLOCK_NAMES[block]: values[f"repeat:{block}"] for block in BLOCKS},
        "mirrors": {_MIRROR_NAMES[width]: values[f"mirror:{width}"] for width in MIRRORS},
        "longest_streak": values["streak:longest"],
    }


def _shuffles(rng: np.random.Generator, groups: np.ndarray, count: int):
    """Yield index batches that reorder records only within their group."""
    size = len(groups)
    batch = max(1, min(count, _BATCH_CELLS // max(size, 1)))
    while count > 0:
        rows = min(batch, count)
        yield np.argsort(rng.random((rows, size)) + groups, axis=1)
        count -= rows


def _p_two_sided(observed: float, shuffled: np.ndarray) -> float:
    centre = (shuffled.sum() + observed) / (len(shuffled) + 1)
    extreme = np.abs(shuffled - centre) >= abs(observed - centre) - 1e-9
    return float((1 + extreme.sum()) / (len(shuffled) + 1))


def _p_upper(observed: float, shuffled: np.ndarray) -> float:
    return float((1 + (shuffled >= observed - 1e-9).sum()) / (len(shuffled) + 1))


def _hypothesis(
    field: str,
    family: str,
    key: str,
    name: str,
    observed: float | None,
    shuffled: np.ndarray | None,
    support: int,
    *,
    two_sided: bool = True,
) -> dict:
    item = {
        "id": f"{field}:{family}:{key}",
        "field": field,
        "family": family,
        "name": name,
        "observed": observed,
        "expected_by_chance": None,
        "chance_range_95": None,
        "support": support,
        "p_value": None,
    }
    if support < MIN_GROUP or observed is None or shuffled is None:
        return {
            **item,
            "status": "not_applicable",
            "reason": f"Needs at least {MIN_GROUP} comparable positions; found {support}.",
        }
    low, high = np.quantile(shuffled, [0.025, 0.975])
    item.update(
        expected_by_chance=float(shuffled.mean()), chance_range_95=[float(low), float(high)]
    )
    if np.ptp(shuffled) <= 1e-9 and abs(observed - shuffled[0]) <= 1e-9:
        return {
            **item,
            "status": "not_applicable",
            "reason": "Reordering the records cannot change this value.",
        }
    test = _p_two_sided if two_sided else _p_upper
    return {**item, "status": "performed", "p_value": test(observed, shuffled), "reason": None}


class _FieldOrder:
    """Observed and reordered order-based statistics for one field."""

    def __init__(self, field: str, labels: tuple, data: Encoded):
        self.field, self.labels, self.data = field, labels, data
        self.collected: dict[str, list[np.ndarray]] = {}
        self.observed = self._measure(data.codes[None, :])
        _, self.pairs = self._lags(data.codes[None, :])

    def _lags(self, batch: np.ndarray):
        return lag_association(
            batch, self.data, len(self.labels), MAX_LAG, nominal=self.field == "colour"
        )

    def _measure(self, batch: np.ndarray) -> dict[str, np.ndarray]:
        return {
            **_counts(batch, self.data),
            "lags": self._lags(batch)[0],
            **{
                f"markov:{order}": dependence_g(batch, self.data, len(self.labels), order)
                for order in (1, 2)
            },
        }

    def add(self, index: np.ndarray) -> None:
        for key, values in self._measure(self.data.codes[index]).items():
            self.collected.setdefault(key, []).append(values)

    def finish(self) -> tuple[list[dict], dict]:
        shuffled = {key: np.concatenate(parts) for key, parts in self.collected.items()}
        windows = {span: int(self.data.same_segment(span).sum()) for span in range(1, 8)}
        hypotheses = []

        def add(family, key, name, support, *, two_sided=True):
            source = f"{family}:{key}"
            hypotheses.append(
                _hypothesis(
                    self.field,
                    family,
                    key,
                    name,
                    float(self.observed[source][0]),
                    shuffled.get(source),
                    support,
                    two_sided=two_sided,
                )
            )

        for name in SHAPES:
            add("shape", name, f"{name} count", windows[len(name) - 1])
        for block in BLOCKS:
            add("repeat", str(block), f"{_BLOCK_NAMES[block]} count", windows[2 * block - 1])
        for width in MIRRORS:
            add("mirror", str(width), f"Mirror {_MIRROR_NAMES[width]} count", windows[width - 1])
        add("streak", "longest", "Longest streak", windows[1])
        association, omnibus = self._association(shuffled.get("lags"))
        hypotheses.append(omnibus)
        for order, name in ((1, "Next depends on last result"), (2, "Next depends on last two")):
            add("markov", str(order), name, windows[order], two_sided=False)
        return hypotheses, association

    def _association(self, shuffled: np.ndarray | None) -> tuple[dict, dict]:
        observed = self.observed["lags"][0]
        usable = self.pairs >= MIN_GROUP
        rows = []
        for lag in range(1, MAX_LAG + 1):
            enough = bool(usable[lag - 1]) and shuffled is not None
            band = np.quantile(shuffled[:, lag - 1], [0.025, 0.975]) if enough else None
            rows.append(
                {
                    "lag": lag,
                    "pairs": int(self.pairs[lag - 1]),
                    "value": float(observed[lag - 1]) if enough else None,
                    "chance_range_95": [float(value) for value in band] if enough else None,
                }
            )
        statistic = reference = None
        if usable.any() and shuffled is not None:
            centre = shuffled[:, usable].mean(axis=0)
            weight = np.sqrt(self.pairs[usable])
            statistic = float((np.abs(observed[usable] - centre) * weight).max())
            reference = (np.abs(shuffled[:, usable] - centre) * weight).max(axis=1)
        omnibus = _hypothesis(
            self.field,
            "autocorrelation",
            "any_lag",
            f"Strongest link at any lag up to {MAX_LAG}",
            statistic,
            reference,
            int(self.pairs.max(initial=0)),
            two_sided=False,
        )
        kind = (
            "agreement beyond chance (colours have no order)"
            if self.field == "colour"
            else "autocorrelation"
        )
        return {"measure": kind, "lags": rows}, omnibus


class _FieldDrift:
    """Distribution changes over time; compares label shares, never adjacent rounds."""

    def __init__(self, field: str, labels: tuple, data: Encoded, sequence: SequenceReport):
        self.field, self.labels, self.codes = field, labels, data.codes
        self.sequence = sequence
        total = len(self.codes)
        self.eligible = [
            size for size in WINDOW_SIZES if size >= MIN_GROUP and total - size >= MIN_GROUP
        ]
        self.collected: dict[object, list[np.ndarray]] = {}
        self.observed = self._measure(self.codes[None, :])

    def _measure(self, batch: np.ndarray) -> dict:
        measured = {size: recent_window_g(batch, len(self.labels), size) for size in self.eligible}
        measured["scan"] = change_point_scan(batch, len(self.labels))
        return measured

    def add(self, index: np.ndarray) -> None:
        for key, (statistic, _) in self._measure(self.codes[index]).items():
            self.collected.setdefault(key, []).append(statistic)

    def finish(self) -> tuple[list[dict], dict]:
        total = len(self.codes)
        hypotheses, windows = [], []
        for size in WINDOW_SIZES:
            entry = {
                "window": size,
                "recent_records": min(size, total),
                "earlier_records": max(total - size, 0),
                "share_difference": None,
                "status": "not_applicable",
                "reason": None,
            }
            if size in self.eligible:
                statistic, distance = self.observed[size]
                entry.update(status="performed", share_difference=float(distance[0]))
                hypotheses.append(
                    _hypothesis(
                        self.field,
                        "drift",
                        f"latest_{size}",
                        f"Latest {size} differ from earlier records",
                        float(statistic[0]),
                        np.concatenate(self.collected[size]),
                        min(size, total - size),
                        two_sided=False,
                    )
                )
            elif total < size:
                entry["reason"] = f"incomplete ({total} of {size})"
            elif size < MIN_GROUP:
                entry["reason"] = f"needs a window of {MIN_GROUP} or more"
            else:
                entry["reason"] = f"only {total - size} earlier records, needs {MIN_GROUP}"
            windows.append(entry)
        statistic, position = self.observed["scan"]
        possible = not math.isnan(statistic[0])
        hypotheses.append(
            _hypothesis(
                self.field,
                "drift",
                "change_point",
                "Label shares change at some point",
                float(statistic[0]) if possible else None,
                np.concatenate(self.collected["scan"]) if possible else None,
                total // 2,
                two_sided=False,
            )
        )
        change = None
        if possible:
            split = int(position[0])
            records = self.sequence.records
            change = {
                "records_before": split,
                "records_after": total - split,
                "last_period_before": records[split - 1].period_id,
                "first_period_after": records[split].period_id,
                "shares_before": self._shares(self.codes[:split]),
                "shares_after": self._shares(self.codes[split:]),
                "note": "Strongest split in this sample; see its hypothesis before reading it "
                "as a real change.",
            }
        return hypotheses, {"windows": windows, "change_point": change}

    def _shares(self, codes: np.ndarray) -> dict:
        counts = np.bincount(codes, minlength=len(self.labels))
        return {
            str(label): float(count / len(codes))
            for label, count in zip(self.labels, counts, strict=True)
        }


def _check_settings(permutations, seed, dragon_length) -> None:
    if permutations is not None and (type(permutations) is not int or permutations < 1):
        raise ValueError("permutations must be a positive integer")
    if type(seed) is not int or seed < 0:
        raise ValueError("seed must be a non-negative integer")
    if type(dragon_length) is not int or dragon_length < 2:
        raise ValueError("dragon length must be an integer of at least 2")


def analyze_patterns(
    records: Iterable[ResultRecord] | SequenceReport,
    *,
    order: str = "period",
    seed: int = 1729,
    permutations: int | None = None,
    dragon_length: int = DEFAULT_DRAGON_LENGTH,
    significance: float = 0.05,
) -> dict:
    """Analyze recorded patterns without connecting segments or writing anything."""
    _check_settings(permutations, seed, dragon_length)
    if type(significance) not in (int, float) or not 0 < significance < 1:
        raise ValueError("significance must be strictly between zero and one")
    sequence = (
        records if isinstance(records, SequenceReport) else build_sequence(records, order=order)
    )
    rows, segments = sequence.records, sequence.segments
    if permutations is None:
        permutations = (
            DEFAULT_PERMUTATIONS if len(rows) <= _LARGE_HISTORY else _LARGE_HISTORY_PERMUTATIONS
        )
    labels = {field: field_labels(field, rows) for field in FIELDS}
    references = {field: reference_distribution(field, rows) for field in FIELDS}
    encoded = {field: encode(segments, field, labels[field]) for field in FIELDS}

    windows = {}
    for size in (*WINDOW_SIZES, None):
        view = window_view(sequence, size)
        summary = summarize_window(view)
        data = {field: encode(view.segments, field, labels[field]) for field in FIELDS}
        summary["order_patterns"] = {field: _order_patterns(data[field]) for field in FIELDS}
        summary["entropy"] = {
            field: entropy_summary(data[field], labels[field], references[field])
            for field in FIELDS
        }
        windows["all" if size is None else str(size)] = summary

    ordering = {field: _FieldOrder(field, labels[field], encoded[field]) for field in FIELDS}
    drifting = {
        field: _FieldDrift(field, labels[field], encoded[field], sequence) for field in FIELDS
    }
    if len(rows) >= MIN_GROUP:
        rng = np.random.default_rng(seed)
        for index in _shuffles(rng, encoded["number"].segment_ids, permutations):
            for item in ordering.values():
                item.add(index)
        for index in _shuffles(rng, np.zeros(len(rows)), permutations):
            for item in drifting.values():
                item.add(index)

    hypotheses, association, drift = [], {}, {}
    for field in FIELDS:
        found, association[field] = ordering[field].finish()
        shifted, drift[field] = drifting[field].finish()
        hypotheses += [*found, *shifted]
    _holm_adjust(hypotheses, float(significance))
    for item in hypotheses:
        item.pop("conclusion", None)
        item["verdict"] = (
            NOT_ENOUGH
            if item["status"] != "performed"
            else UNUSUAL
            if item["reject_null_after_holm"]
            else CONSISTENT
        )
    tested = sum(item["status"] == "performed" for item in hypotheses)

    warnings = list(sequence.warnings)
    if references["colour"] is None:
        warnings.append(
            f"Some stored labels disagree with the declared {PROFILE_NAME} rules, so no expected "
            "colour or size shares were assumed."
        )
    if tested and tested / (permutations + 1) >= significance:
        warnings.append(
            f"{permutations} random reorderings are too few for {tested} tests: nothing could be "
            f"flagged. Use at least {math.ceil(tested / significance)}."
        )
    return {
        "phase": "Phase 3 · Section 1 · Pattern analysis",
        "record_count": len(rows),
        "settings": {
            "order": sequence.order,
            "seed": seed,
            "random_reorderings": permutations,
            "dragon_length": dragon_length,
            "significance": significance,
            "window_sizes": list(WINDOW_SIZES),
        },
        "sequence": {
            "chronology_verified": sequence.chronology_verified,
            "segment_count": sequence.segment_count,
            "segment_lengths": [len(segment) for segment in segments],
            "missing_periods": sequence.missing_periods,
            "first_period": rows[0].period_id if rows else None,
            "last_period": rows[-1].period_id if rows else None,
        },
        "warnings": warnings,
        "references": references,
        "windows": windows,
        "repeating_sequences": {
            field: repeating_sequences(segments, field, labels[field]) for field in FIELDS
        },
        "dragon_streaks": {
            field: dragon_streaks(segments, field, min_length=dragon_length) for field in FIELDS
        },
        "markov": {
            field: {
                "first_order": markov_chain(segments, field, labels[field], 1),
                "second_order": markov_chain(segments, field, labels[field], 2),
                "memory": markov_order_evidence(segments, field, labels[field]),
            }
            for field in FIELDS
        },
        "bayesian": {
            field: bayesian_labels(
                Counter(getattr(row, field) for row in rows), labels[field], references[field]
            )
            for field in FIELDS
        },
        "autocorrelation": association,
        "entropy": {field: windows["all"]["entropy"][field] for field in FIELDS},
        "drift": drift,
        "hypotheses": hypotheses,
        "hypothesis_summary": {
            "tested": tested,
            "not_enough_data": len(hypotheses) - tested,
            "unusual": sum(item["verdict"] == UNUSUAL for item in hypotheses),
            "expected_false_alarms": (
                f"At most a {significance:.0%} chance of any false alarm across all tests (Holm)."
            ),
        },
        "interpretation": (
            "Historical patterns are research hypotheses about this sample, not verified "
            "prediction rules. 'Consistent with chance' does not prove randomness, and 'unusual' "
            "would need confirming on new records before meaning anything about future rounds."
        ),
    }

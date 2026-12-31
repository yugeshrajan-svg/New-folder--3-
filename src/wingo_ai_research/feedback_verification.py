"""Check recorded offline evaluations and review each champion at fixed checkpoints.

An evaluation is valid offline research only if its round was already stored,
its model was trained on earlier rounds, and its result was added after the
prediction was saved. ``audit`` checks the whole archive with a few SQL counts.
Rows that fail stay stored, because the archive is permanent, but reviews leave
them out.

Each prediction also archives all 618 inputs it was given. ``feature_checks``
rebuilds them from the history that was stored when the prediction was made, so
a later backfill does not count against it, and compares every value.

A review looks at the current champion's verified evaluations each time another
50 of them have a result. Review ``k`` tests at ``0.02 / (k (k + 1))``. These
levels add up to less than 0.02, the reviews' share of the champion's shared 5%
error budget (see ``error_budget``), however long it stays champion.
"""

from __future__ import annotations

import base64
import hashlib
import json
import zlib
from bisect import bisect_left
from collections import Counter
from collections.abc import Callable
from datetime import datetime
from functools import lru_cache

import numpy as np

from .colour import memberships
from .domain import ResultRecord
from .error_budget import level as budget_level
from .feature_engine import CATALOGUE_VERSION, MAX_CONTEXT, compute_features
from .learning_errors import CAUSES, FOUND, analyze_errors
from .learning_metrics import MIN_ROUNDS, TARGETS, scored, target_calibration
from .learning_metrics import target_scores as _target_scores
from .learning_models import EQUAL_CHANCES
from .research_sequence import SequenceReport, build_sequence
from .statistics import _holm_adjust

REVIEW_ROUNDS = MIN_ROUNDS
REVIEW_WINDOW = 1000
TITLES = {"number": "Number", "colour": "Exact colour", "size": "Big/Small"}
PROBLEMS = {
    "leakage": "predicted a round its model was trained on",
    "not_offline": "predicted a round that was not stored yet",
    "result_mismatch": "has an outcome that differs from stored history",
    "wrong_flag": "has a right-or-wrong mark that does not match its outcome",
    "result_before_prediction": "has an outcome recorded before the prediction",
    "input_mismatch": "has inputs that differ from the results stored before its round",
    "feature_mismatch": "has input features that differ from those rebuilt from stored history",
}
# Outcomes of ``feature_checks``. A snapshot is unverifiable when it predates the archived
# feature digest, used another feature catalogue, or belongs to a round that is not stored.
FEATURE_OUTCOMES = ("reproduced", "unverifiable", "differs")
# Error causes measured on the reviewed rounds. Calibration is tested per target instead.
_TESTED = ("pattern_assumption", "overfitting", "missing_periods", "distribution_change")
# Properties of the trained model, not of the reviewed rounds, so chance plays no part.
_PROPERTIES = ("training_records", "features", "class_imbalance")
_UNCLEAR = object()

_AUDIT = f"""SELECT
    COUNT(*) AS predictions,
    COUNT(r.prediction_id) AS evaluated,
    TOTAL(r.prediction_id IS NULL AND h.period_id IS NOT NULL
          AND julianday(h.imported_at) < julianday(p.predicted_at)) AS waiting,
    TOTAL(m.model_name != '{EQUAL_CHANCES}' AND m.training_last_period IS NOT NULL
          AND CAST(p.period_id AS INTEGER) <= CAST(m.training_last_period AS INTEGER)) AS leakage,
    TOTAL(h.period_id IS NULL
          OR julianday(h.imported_at) >= julianday(p.predicted_at)) AS not_offline,
    TOTAL(r.prediction_id IS NOT NULL AND (r.actual_number IS NOT h.number
          OR r.actual_colour IS NOT h.colour OR r.actual_size IS NOT h.size)) AS result_mismatch,
    TOTAL(r.number_correct != (p.predicted_number = r.actual_number)
          OR r.colour_correct != (p.predicted_colour = r.actual_colour)
          OR r.size_correct != (p.predicted_size = r.actual_size)) AS wrong_flag,
    TOTAL(julianday(r.evaluated_at) < julianday(p.predicted_at)) AS result_before_prediction,
    TOTAL(r.number_correct) AS number,
    TOTAL(r.colour_correct) AS colour,
    TOTAL(r.size_correct) AS size,
    {{features}} AS with_features
FROM learning_predictions p
JOIN learning_models m ON m.model_id = p.model_id
LEFT JOIN learning_results r ON r.prediction_id = p.id
LEFT JOIN results h ON h.period_id = p.period_id"""
_INCLUDED = """SELECT p.predicted_colour, r.actual_colour, r.colour_included, COUNT(*)
FROM learning_predictions p JOIN learning_results r ON r.prediction_id = p.id
GROUP BY 1, 2, 3"""


def learned_through(model: dict) -> str | None:
    """Last period a model learned from. Equal chances learns nothing, so it has none."""
    return None if model["model_name"] == EQUAL_CHANCES else model["training_last_period"]


def allowance(checkpoint: int) -> float:
    """Significance level of review ``checkpoint``; all reviews together stay below 2%."""
    return budget_level("review", checkpoint)


def _included(predicted: str, actual: str) -> int:
    return int(memberships(predicted) <= memberships(actual))


def audit(store, *, features: bool = False) -> dict:
    """Counts of every stored prediction, with the checks each one must pass. Only reads.

    ``features`` also counts predictions that archived all 618 inputs. Reading
    the archived inputs doubles the time, so routine checks after a batch skip it.
    """
    result = {
        "predictions": 0,
        "evaluated": 0,
        "waiting": 0,
        "with_features": 0,
        "targets": {target: {"correct": 0, "incorrect": 0} for target in TARGETS},
        "problems": {},
        "verified": True,
    }
    if not store.exists():
        return result
    with store.reader() as connection:
        count = "TOTAL(instr(p.input_snapshot, '\"catalogue_values\"') > 0)"
        row = dict(
            connection.execute(_AUDIT.format(features=count if features else "NULL")).fetchone()
        )
        included = connection.execute(_INCLUDED).fetchall()
    counts = {key: int(value or 0) for key, value in row.items()}
    counts["wrong_flag"] += sum(
        count for predicted, actual, flag, count in included if flag != _included(predicted, actual)
    )
    evaluated = counts["evaluated"]
    problems = {key: counts[key] for key in PROBLEMS if counts.get(key)}
    return {
        **result,
        **{key: counts[key] for key in ("predictions", "evaluated", "waiting")},
        "with_features": counts["with_features"] if features else None,
        "targets": {
            target: {"correct": counts[target], "incorrect": evaluated - counts[target]}
            for target in TARGETS
        },
        "problems": problems,
        "verified": not problems,
    }


def describe(problems: dict[str, int]) -> str:
    """One sentence for a notification."""
    parts = [
        f"{count:,} evaluation{'s' if count != 1 else ''} {PROBLEMS[key]}"
        for key, count in problems.items()
    ]
    total = sum(problems.values())
    kept = "It stays stored but is" if total == 1 else "They stay stored but are"
    return "; ".join(parts) + f". {kept} left out of reviews."


def _when(value: str) -> datetime:
    return datetime.fromisoformat(value)


def row_problems(row: dict, trained_through: int | None, numbers: dict[int, object]) -> list[str]:
    """Checks for one evaluation from ``LearningStore.review_rows``."""
    period = int(row["period_id"])
    found = []
    if trained_through is not None and period <= trained_through:
        found.append("leakage")
    if row["imported_at"] is None or _when(row["imported_at"]) >= _when(row["predicted_at"]):
        found.append("not_offline")
    actual = tuple(row[f"actual_{target}"] for target in TARGETS)
    stored = tuple(row[f"stored_{target}"] for target in TARGETS)
    if row["imported_at"] is not None and actual != stored:
        found.append("result_mismatch")
    marks = [row[f"{target}_correct"] for target in TARGETS] + [row["colour_included"]]
    expected = [int(row[f"predicted_{target}"] == row[f"actual_{target}"]) for target in TARGETS]
    expected.append(_included(row["predicted_colour"], row["actual_colour"]))
    if marks != expected:
        found.append("wrong_flag")
    if _when(row["evaluated_at"]) < _when(row["predicted_at"]):
        found.append("result_before_prediction")
    latest = json.loads(row["latest_numbers"]) if row["latest_numbers"] else []
    earlier = [numbers.get(period - 1 - lag) for lag in range(len(latest))]
    if _UNCLEAR not in earlier and latest != earlier:
        found.append("input_mismatch")
    return found


def stored_numbers(records) -> dict[int, object]:
    """Numbers by numeric period; periods stored under two spellings cannot be checked."""
    numbers: dict[int, object] = {}
    for record in records:
        key = int(record.period_id)
        numbers[key] = _UNCLEAR if key in numbers else record.number
    return numbers


def verified_rows(
    rows: list[dict],
    trained_through: str | None,
    numbers: dict[int, object],
    features: list[str] | None = None,
) -> tuple[list[dict], dict[str, int]]:
    """Rows that pass every check. ``features`` holds each row's ``feature_checks`` outcome.

    The full feature comparison counts only when the five latest numbers matched;
    otherwise the shorter check has already found the difference.
    """
    last = int(trained_through) if trained_through is not None else None
    kept, problems = [], Counter()
    for index, row in enumerate(rows):
        found = row_problems(row, last, numbers)
        if features and features[index] == "differs" and "input_mismatch" not in found:
            found.append("feature_mismatch")
        problems.update(found)
        if not found:
            kept.append(row)
    return kept, dict(problems)


# --- complete feature snapshots ----------------------------------------------------------

_BROKEN = object()


def _seconds(value: str) -> float:
    return datetime.fromisoformat(value).timestamp()


def _stored_values(stored) -> np.ndarray | object | None:
    if stored is None:
        return None
    try:
        if isinstance(stored, str):
            stored = json.loads(stored)
        content = zlib.decompress(base64.b64decode(stored["data"]))
        return np.frombuffer(content, stored["type"]).reshape(stored["shape"])
    except (KeyError, TypeError, ValueError, zlib.error):
        return _BROKEN


def _digest(values: np.ndarray) -> str:
    return hashlib.sha256(values.astype("<f8").tobytes()).hexdigest()


def _times(value) -> list[float]:
    if isinstance(value, str):
        value = json.loads(value) if value.startswith("[") else [value]
    return sorted({_seconds(item) for item in value})


@lru_cache(maxsize=1024)
def _past_features(records: tuple[ResultRecord, ...], catalogue_version: str) -> np.ndarray:
    """Reuse only an exact, immutable historical input window and engine version.

    Each review still compares every archived value. New/late/corrected history
    changes the window key; timestamps deciding which rounds were available are
    applied before this function is called. Never cache a verification verdict.
    """
    values = compute_features(records, start=len(records) - 1)[0].copy()
    values.setflags(write=False)
    return values


class _History:
    """The stored rounds in period order, with when each one was imported."""

    def __init__(self, sequence: SequenceReport, imported: dict[str, str]):
        self.sequence = sequence
        self.records = sequence.records
        self.periods = [int(record.period_id) for record in self.records]
        self.imported = [_seconds(imported[record.period_id]) for record in self.records]
        self.current: dict[int, np.ndarray] = {}
        self.earlier: dict[tuple, np.ndarray] = {}

    def index(self, period: int) -> int | None:
        index = bisect_left(self.periods, period)
        return index if index < len(self.periods) and self.periods[index] == period else None

    def window(self, index: int) -> range:
        return range(bisect_left(self.periods, self.periods[index] - MAX_CONTEXT), index + 1)

    def late(self, index: int, moment: float) -> tuple[int, ...]:
        """Earlier rounds in this round's reach that were imported after ``moment``."""
        return tuple(i for i in self.window(index)[:-1] if self.imported[i] >= moment)

    def prepare(self, indices: set[int]) -> None:
        """Features of these rounds from today's history, one unbroken run at a time."""
        segments = self.sequence.segments
        items = self.sequence.items
        wanted = sorted(index for index in indices if index not in self.current)
        runs: list[list[int]] = []
        for index in wanted:
            last = runs[-1][-1] if runs else None
            same = last is not None and items[last].segment_id == items[index].segment_id
            if same and items[index].position_in_segment - items[last].position_in_segment <= (
                MAX_CONTEXT
            ):
                runs[-1].append(index)
            else:
                runs.append([index])
        for run in runs:
            segment = segments[items[run[0]].segment_id]
            first = items[run[0]].position_in_segment
            end = items[run[-1]].position_in_segment + 1
            values = compute_features(segment[:end], start=first)
            for index in run:
                self.current[index] = values[items[index].position_in_segment - first]

    def at(self, index: int, late: tuple[int, ...]) -> np.ndarray:
        """Features of one round from the history stored before the later imports."""
        if not late:
            return self.current[index]
        key = (index, late)
        if key not in self.earlier:
            skipped = set(late)
            available = [self.records[i] for i in self.window(index) if i not in skipped]
            sequence = build_sequence(available, order="period")
            item = sequence.items[-1]
            segment = sequence.segments[item.segment_id]
            start = max(0, item.position_in_segment - MAX_CONTEXT)
            window = segment[start : item.position_in_segment + 1]
            self.earlier[key] = _past_features(window, CATALOGUE_VERSION)
        return self.earlier[key]


def _outcome(item: dict, expected: np.ndarray) -> str:
    if item.get("feature_list") != CATALOGUE_VERSION or not item.get("features_sha256"):
        return "unverifiable"
    values = _stored_values(item.get("catalogue_values"))
    if values is None:
        return "reproduced" if _digest(expected) == item["features_sha256"] else "differs"
    if values is _BROKEN or values.shape != expected.shape:
        return "differs"
    if _digest(values) != item["features_sha256"]:
        return "differs"  # the archived values and their digest disagree
    # Exact on one computer; the tolerance allows other processors' last-digit rounding.
    same = np.allclose(values, expected, rtol=1e-9, atol=1e-12, equal_nan=True)
    return "reproduced" if same else "differs"


# Sub-reasons for FEATURE_OUTCOMES == "differs"/"unverifiable", for root-cause reporting
# only. Never used to decide a verdict: _outcome() above remains the sole source of truth
# for whether a snapshot counts as reproduced, so this cannot silently change any result.
DIAGNOSES = (
    "no_catalogue_version",
    "no_archived_digest",
    "no_archived_values",
    "archived_values_broken",
    "shape_mismatch",
    "digest_mismatch",
    "value_mismatch",
    "reproduced",
)


def diagnose(item: dict, expected: np.ndarray) -> str:
    """Why ``_outcome`` returned what it did, for a human reading a reconciliation report.

    One of ``DIAGNOSES``. Reruns the same steps as ``_outcome`` so the two can
    never disagree about the verdict, only about how much detail is reported.
    """
    if item.get("feature_list") != CATALOGUE_VERSION:
        return "no_catalogue_version"
    if not item.get("features_sha256"):
        return "no_archived_digest"
    values = _stored_values(item.get("catalogue_values"))
    if values is None:
        return "reproduced" if _digest(expected) == item["features_sha256"] else "no_archived_values"
    if values is _BROKEN:
        return "archived_values_broken"
    if values.shape != expected.shape:
        return "shape_mismatch"
    if _digest(values) != item["features_sha256"]:
        return "digest_mismatch"
    same = np.allclose(values, expected, rtol=1e-9, atol=1e-12, equal_nan=True)
    return "reproduced" if same else "value_mismatch"


DIFFERENCE_KINDS = (
    "warmup_extension",  # every differing value: archived NaN, rebuilt a real number
    "context_retraction",  # every differing value: archived a real number, rebuilt NaN
    "value_revision",  # at least one differing value is non-NaN on both sides
    "mixed",
)


def kind_of_difference(stored: np.ndarray, expected: np.ndarray) -> str | None:
    """Classify a "value_mismatch" by its pattern, for root-cause reporting only.

    ``warmup_extension`` means the archived snapshot had fewer completed prior
    rounds in its unbroken run than the rebuild does now — a later import
    connected what were two separate runs at prediction time, not a changed
    value. ``value_revision`` means a position both sides had a real number for
    changed, which only a corrected/conflicting record could cause. Returns
    ``None`` when the two arrays do not actually differ (nothing to classify).
    """
    stored_nan = np.isnan(stored)
    expected_nan = np.isnan(expected)
    differing = ~np.isclose(
        np.where(stored_nan, 0.0, stored),
        np.where(expected_nan, 0.0, expected),
        rtol=1e-9,
        atol=1e-12,
    ) | (stored_nan != expected_nan)
    if not differing.any():
        return None
    d_stored_nan = stored_nan[differing]
    d_expected_nan = expected_nan[differing]
    only_warmup = bool(np.all(d_stored_nan & ~d_expected_nan))
    only_retraction = bool(np.all(d_expected_nan & ~d_stored_nan))
    if only_warmup:
        return "warmup_extension"
    if only_retraction:
        return "context_retraction"
    if bool(np.all(~d_stored_nan & ~d_expected_nan)):
        return "value_revision"
    return "mixed"


def feature_checks(
    items: list[dict],
    sequence: SequenceReport,
    imported: dict[str, str],
    values: Callable[[list[int]], dict[int, str]] | None = None,
    *,
    diagnostics: list[str] | None = None,
    difference_kinds: list[str | None] | None = None,
) -> list[str]:
    """Rebuild each prediction's 618 inputs and compare them with its archived snapshot.

    ``items`` need ``period_id``, ``predicted_at`` (one time or a JSON list),
    ``feature_list`` and ``features_sha256``; ``catalogue_values`` is optional.
    Inputs are rebuilt from the rounds imported before the prediction, so a
    round added later does not count against it. Without stored values the
    digest of all 618 must match exactly; ``values`` loads the stored values of
    rows whose digest differs, by ``id``, to allow another processor's rounding.
    Returns one of ``FEATURE_OUTCOMES`` per item. ``diagnostics``, if given, is
    filled with one entry per item from ``diagnose()`` — reporting detail only,
    never a second source of truth for the verdict itself.
    """
    history = _History(sequence, imported)
    plans = []
    for item in items:
        index = history.index(int(item["period_id"]))
        if index is None:
            plans.append(None)
            continue
        states = {history.late(index, moment) for moment in _times(item["predicted_at"])}
        plans.append((index, states))
    history.prepare({plan[0] for plan in plans if plan and () in plan[1]})
    outcomes = []
    for item, plan in zip(items, plans, strict=True):
        if plan is None:
            outcomes.append("unverifiable")
            if diagnostics is not None:
                diagnostics.append("no_catalogue_version")
            if difference_kinds is not None:
                difference_kinds.append(None)
            continue
        index, states = plan
        by_state = {late: _outcome(item, history.at(index, late)) for late in states}
        found = set(by_state.values())
        # One archived snapshot can serve several predictions; the worst outcome counts.
        chosen = next(outcome for outcome in FEATURE_OUTCOMES[::-1] if outcome in found)
        outcomes.append(chosen)
        worst_late = next(late for late, outcome in by_state.items() if outcome == chosen)
        if diagnostics is not None:
            diagnostics.append(diagnose(item, history.at(index, worst_late)))
        if difference_kinds is not None:
            stored = _stored_values(item.get("catalogue_values"))
            difference_kinds.append(
                kind_of_difference(stored, history.at(index, worst_late))
                if isinstance(stored, np.ndarray)
                else None
            )
    recheck = [
        index
        for index, (item, outcome) in enumerate(zip(items, outcomes, strict=True))
        if outcome == "differs" and item.get("catalogue_values") is None and "id" in item
    ]
    if values and recheck:
        stored = values([items[index]["id"] for index in recheck])
        again = [
            {**items[index], "catalogue_values": stored.get(items[index]["id"])}
            for index in recheck
        ]
        again_diagnostics: list[str] | None = [] if diagnostics is not None else None
        again_kinds: list[str | None] | None = [] if difference_kinds is not None else None
        again_outcomes = feature_checks(
            again, sequence, imported, diagnostics=again_diagnostics, difference_kinds=again_kinds
        )
        for position, index in enumerate(recheck):
            outcomes[index] = again_outcomes[position]
            if diagnostics is not None:
                diagnostics[index] = again_diagnostics[position]
            if difference_kinds is not None:
                difference_kinds[index] = again_kinds[position]
    return outcomes


def verify_features(store, result: dict) -> dict:
    """Add the rebuilt-feature comparison of every archived snapshot to an ``audit`` result."""
    from .self_learning import training_sequence

    snapshots = store.feature_snapshots() if store.exists() else []
    if not snapshots:
        return {**result, "features": feature_counts([])}
    sequence = training_sequence(store.repository.fetch_records())
    outcomes = feature_checks(snapshots, sequence, store.import_times())
    counts = feature_counts(outcomes, [item["predictions"] for item in snapshots])
    problems = dict(result["problems"])
    if counts["differs"]:
        problems["feature_mismatch"] = counts["differs"]
    return {**result, "features": counts, "problems": problems, "verified": not problems}


def feature_counts(outcomes: list[str], weights: list[int] | None = None) -> dict[str, int]:
    counts = dict.fromkeys(FEATURE_OUTCOMES, 0)
    for index, outcome in enumerate(outcomes):
        counts[outcome] += weights[index] if weights else 1
    return counts


def _calibration_p(fit: dict) -> float | None:
    """Chi-square test that stated probabilities match outcomes in every calibration bin.

    Using each bin's average probability overstates its variance a little, so the
    test errs towards "random variation".
    """
    from scipy.stats import chi2

    if fit["p_value"] is None:
        return None
    statistic, bins = 0.0, 0
    for row in fit["bins"]:
        expected = row["stated"] * row["rounds"]
        variance = row["rounds"] * row["stated"] * (1 - row["stated"])
        gap = row["happened"] * row["rounds"] - expected
        if variance <= 1e-12:
            if abs(gap) > 1e-9:
                return 0.0
            continue
        statistic += gap * gap / variance
        bins += 1
    return float(chi2.sf(statistic, bins)) if bins else 1.0


def _test(name: str, title: str, p_value: float | None) -> dict:
    return {
        "name": name,
        "title": title,
        "p_value": p_value,
        "status": "performed" if p_value is not None else "not performed",
    }


def review(model: dict, rows: list[dict], checkpoint: int, *, training_numbers) -> dict:
    """Separate systematic errors from random variation on one champion's verified rounds."""
    data = scored(rows)
    level = allowance(checkpoint)
    analysis = analyze_errors(model, data, training_numbers=training_numbers, skipped_rounds=0)
    tests, targets = [], {}
    for target in TARGETS:
        scores = _target_scores(data, target)
        fit = target_calibration(data, target)
        calibration_p = _calibration_p(fit)
        title = TITLES[target]
        tests.append(
            _test(
                f"{target}_chance",
                f"{title} accuracy differs from equal chances",
                scores["p_value"],
            )
        )
        tests.append(
            _test(
                f"{target}_calibration",
                f"{title} probabilities do not match outcomes",
                calibration_p,
            )
        )
        targets[target] = {
            **scores,
            "calibration": {
                "error": fit["error"],
                "error_if_perfect": fit["error_if_perfect"],
                "bins": fit["bins"],
                "p_value": calibration_p,
            },
        }
    for finding in analysis["findings"]:
        if finding["cause"] in _TESTED and finding["p_value"] is not None:
            tests.append(_test(finding["cause"], finding["title"], finding["p_value"]))
    _holm_adjust(tests, level)
    for test in tests:
        test.pop("conclusion", None)
        test["systematic"] = bool(test.pop("reject_null_after_holm"))
        test["adjusted_p_value"] = test.pop("holm_adjusted_p_value")
    found = {test["name"] for test in tests if test["systematic"]}
    for target, entry in targets.items():
        if f"{target}_chance" in found:
            better = entry["accuracy"] > entry["chance_rate"]
            entry["versus_chance"] = f"{'fewer' if better else 'more'} misses than equal chances"
        else:
            entry["versus_chance"] = "within random variation"
        entry["calibration"]["verdict"] = (
            "miscalibrated" if f"{target}_calibration" in found else "within random variation"
        )
        entry["systematic"] = bool({f"{target}_chance", f"{target}_calibration"} & found)
    systematic = [test["title"] for test in tests if test["systematic"]]
    properties = [
        finding["title"]
        for finding in analysis["findings"]
        if finding["cause"] in _PROPERTIES and finding["status"] == FOUND
    ]
    if systematic:
        conclusion = (
            f"Systematic: {'; '.join(systematic)}. Each passed this review's level of "
            f"{level:.2g}; every automatic check of this champion together raises a false "
            "alarm at most 5% of the time."
        )
    else:
        conclusion = (
            f"Within random variation: no difference passed this review's level of {level:.2g}."
        )
    if properties:
        conclusion += f" Model properties found: {', '.join(t.lower() for t in properties)}."
    return {
        "first_period": data.periods[0],
        "last_period": data.periods[-1],
        "rounds": len(data),
        "allowance": level,
        "targets": targets,
        "tests": tests,
        "systematic": systematic,
        "properties": properties,
        "random_variation": not systematic,
        "conclusion": conclusion,
        "causes_checked": [CAUSES[cause] for cause in _TESTED],
    }


def summary(details: dict | None) -> dict | None:
    """The part of a review a status line needs."""
    if not details:
        return None
    return {
        "checkpoint": details["marker"]["checkpoint"],
        "model_id": details["marker"]["model_id"],
        "rounds": details["rounds"],
        "last_period": details["last_period"],
        "allowance": details["allowance"],
        "random_variation": details["random_variation"],
        "systematic": details["systematic"],
        "excluded": details["verification"]["excluded"],
        "conclusion": details["conclusion"],
        "created_at": details.get("created_at"),
    }

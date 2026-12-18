"""Scores for stored predictions: accuracy, log loss, Brier score, confusion and calibration.

Number, exact colour and Big/Small are separate targets. Red, green and violet
overlap (0 is red+violet, 5 is green+violet), so they are also scored as three
independent yes/no questions, never as one exclusive choice.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from .colour import MEMBERSHIPS, memberships
from .dataset_audit import expected_labels
from .feature_engine import MEMBER_TABLE
from .feature_verification import wilson_interval
from .learning_models import NUMBERS, log_losses
from .statistics import COLOUR_LABELS, SIZE_LABELS

TARGETS = ("number", "colour", "size")
LABELS = {
    "number": tuple(str(number) for number in range(NUMBERS)),
    "colour": COLOUR_LABELS,
    "size": SIZE_LABELS,
}
WINDOWS = (10, 50, 100, 500, 1000)
MIN_ROUNDS = 50
SIGNIFICANCE = 0.05
_HISTORY_KEYS = ("accuracy", "interval_95", "chance_rate", "log_loss", "chance_log_loss")
_BIN_ROUNDS = 20
_MAX_BINS = 10
_DRAWS = 1000
_SEED = 1729


def _equal_chances(part: int, labels: tuple) -> np.ndarray:
    shares = np.zeros(len(labels))
    for number in range(NUMBERS):
        shares[labels.index(expected_labels(number)[part])] += 1 / NUMBERS
    return shares


# What each label gets when all ten numbers are equally likely under the declared rules.
REFERENCE = {
    "number": np.full(NUMBERS, 1 / NUMBERS),
    "colour": _equal_chances(0, COLOUR_LABELS),
    "size": _equal_chances(1, SIZE_LABELS),
}


def chance_baselines() -> list[dict]:
    """What equal chances score under each definition used in this project.

    Colour has no single chance level: it depends on whether the exact label
    must match or only one included colour.
    """
    rows = []
    for target, title in (
        ("number", "Number"),
        ("colour", "Exact colour"),
        ("size", "Big/Small"),
    ):
        shares = REFERENCE[target]
        possible = shares[shares > 0]  # "violet" alone never comes up under the declared rules
        best = np.flatnonzero(np.isclose(shares, shares.max()))
        rows.append(
            {
                "definition": title,
                "naming": "any label"
                if len(best) == len(shares)
                else " or ".join(LABELS[target][code] for code in best),
                "accuracy": float(shares.max()),
                "log_loss": float(-(possible * np.log(possible)).sum()),
                "brier": float(1 - (shares**2).sum()),
            }
        )
        if target == "colour":
            for code in np.flatnonzero((shares > 0) & ~np.isclose(shares, shares.max())):
                rows.append(
                    {**rows[-1], "naming": LABELS[target][code], "accuracy": float(shares[code])}
                )
    for member, share in zip(MEMBERSHIPS, REFERENCE["colour"] @ MEMBER_TABLE, strict=True):
        rows.append(
            {
                "definition": f"Result includes {member}",
                "naming": f"yes to {member}",
                "accuracy": float(share),
                "log_loss": float(-(share * np.log(share) + (1 - share) * np.log(1 - share))),
                "brier": float(share * (1 - share)),
            }
        )
    return rows


@dataclass(frozen=True, slots=True)
class Scored:
    """Verified predictions in period order; all labels are codes into ``LABELS``."""

    periods: tuple[str, ...]
    probabilities: dict[str, np.ndarray]
    predicted: dict[str, np.ndarray]
    actual: dict[str, np.ndarray]
    past_results: np.ndarray

    def __len__(self) -> int:
        return len(self.periods)

    def last(self, count: int) -> Scored:
        return self.part(slice(max(len(self) - count, 0), None))

    def part(self, index: slice) -> Scored:
        return Scored(
            self.periods[index],
            *(
                {target: values[index] for target, values in group.items()}
                for group in (self.probabilities, self.predicted, self.actual)
            ),
            self.past_results[index],
        )


def scored(rows: list[dict]) -> Scored:
    """Arrays from stored evaluation rows that already have a verified result."""

    def codes(prefix: str, target: str) -> np.ndarray:
        labels = LABELS[target]
        return np.array(
            [labels.index(str(row[f"{prefix}_{target}"])) for row in rows], dtype=np.int64
        )

    return Scored(
        tuple(row["period_id"] for row in rows),
        {
            target: np.array([row[f"{target}_probabilities"] for row in rows], dtype=float).reshape(
                len(rows), len(LABELS[target])
            )
            for target in TARGETS
        },
        {target: codes("predicted", target) for target in TARGETS},
        {target: codes("actual", target) for target in TARGETS},
        np.array([row["past_results"] for row in rows], dtype=np.int64),
    )


def brier(probabilities: np.ndarray, actual: np.ndarray) -> np.ndarray:
    return ((probabilities - np.eye(probabilities.shape[1])[actual]) ** 2).sum(axis=1)


def hit_distribution(chances: np.ndarray) -> np.ndarray:
    """Probability of 0, 1, 2, ... hits when round ``t`` hits with ``chances[t]``."""
    from scipy.stats import binom

    result = np.ones(1)
    for chance, count in zip(*np.unique(chances, return_counts=True), strict=True):
        result = np.convolve(result, binom.pmf(np.arange(count + 1), count, chance))
    return result


def chance_range(chances: np.ndarray, tail: float = SIGNIFICANCE) -> list[int]:
    """Hits that equal chances produce except with probability ``tail``."""
    cumulative = np.cumsum(hit_distribution(chances))
    return [int(np.searchsorted(cumulative, edge)) for edge in (tail / 2, 1 - tail / 2)]


def _against_chance(hits: int, chances: np.ndarray) -> dict:
    """How unusual ``hits`` is when the numbers are equally likely."""
    distribution = hit_distribution(chances)
    below, above = distribution[: hits + 1].sum(), distribution[hits:].sum()
    return {
        "chance_rate": float(chances.mean()),
        "chance_hits_95": chance_range(chances),
        "p_value": float(min(1.0, 2 * min(below, above))),
    }


def target_scores(data: Scored, target: str) -> dict:
    total = len(data)
    if not total:
        return {"evaluated": 0, "correct": 0, "incorrect": 0}
    probabilities, predicted = data.probabilities[target], data.predicted[target]
    actual, reference = data.actual[target], REFERENCE[target]
    hits = int((predicted == actual).sum())
    equal = np.tile(reference, (total, 1))
    return {
        "evaluated": total,
        "correct": hits,
        "incorrect": total - hits,
        "accuracy": hits / total,
        "interval_95": list(wilson_interval(hits, total, 1 - SIGNIFICANCE)),
        **_against_chance(hits, reference[predicted]),
        "log_loss": float(log_losses(probabilities, actual).mean()),
        "chance_log_loss": float(log_losses(equal, actual).mean()),
        "brier": float(brier(probabilities, actual).mean()),
        "chance_brier": float(brier(equal, actual).mean()),
    }


def rolling_scores(data: Scored, target: str) -> list[dict]:
    """The last 10 to 1,000 evaluated predictions; short windows are marked incomplete."""
    return [
        {
            "window": window,
            "complete": len(data) >= window,
            **target_scores(data.last(window), target),
        }
        for window in WINDOWS
    ]


def confusion(data: Scored, target: str) -> dict:
    """Rows are actual labels, columns are predicted labels."""
    size = len(LABELS[target])
    cells = np.bincount(
        data.actual[target] * size + data.predicted[target], minlength=size * size
    ).reshape(size, size)
    return {"labels": list(LABELS[target]), "actual_by_predicted": cells.tolist()}


def calibration(confidence: np.ndarray, happened: np.ndarray) -> dict:
    """Do things given probability p happen a share p of the time?

    Binned calibration error is above zero even for a perfect model, so it is
    compared with what the model's own probabilities would produce by chance.
    """
    total = len(confidence)
    result = {"evaluated": total, "bins": [], "error": None, "error_if_perfect": None}
    if total < MIN_ROUNDS:
        return {**result, "p_value": None, "verdict": "not enough data"}
    order = np.argsort(confidence, kind="stable")
    confidence, happened = confidence[order], happened[order].astype(float)
    starts = np.unique(
        np.linspace(0, total, min(_MAX_BINS, total // _BIN_ROUNDS) + 1).astype(int)[:-1]
    )
    # Equal probabilities always share a bin.
    starts = np.unique(np.searchsorted(confidence, confidence[starts] - 1e-12))
    sizes = np.diff([*starts, total])

    def error(outcomes: np.ndarray) -> np.ndarray:
        gaps = np.add.reduceat(outcomes - confidence, starts, axis=-1)
        return np.abs(gaps).sum(axis=-1) / total

    observed = float(error(happened))
    rng = np.random.default_rng(_SEED)
    perfect = np.concatenate(
        [error(rng.random((100, total)) < confidence) for _ in range(_DRAWS // 100)]
    )
    p_value = (1 + int((perfect >= observed - 1e-12).sum())) / (_DRAWS + 1)
    return {
        **result,
        "bins": [
            {"rounds": int(size), "stated": float(stated / size), "happened": float(hit / size)}
            for size, stated, hit in zip(
                sizes,
                np.add.reduceat(confidence, starts),
                np.add.reduceat(happened, starts),
                strict=True,
            )
        ],
        "error": observed,
        "error_if_perfect": float(perfect.mean()),
        "p_value": p_value,
        "verdict": "poorly calibrated" if p_value <= SIGNIFICANCE else "no miscalibration found",
    }


def target_calibration(data: Scored, target: str) -> dict:
    predicted = data.predicted[target]
    stated = data.probabilities[target][np.arange(len(data)), predicted]
    return calibration(stated, predicted == data.actual[target])


def membership_scores(data: Scored) -> dict:
    """Red, green and violet as separate yes/no questions, plus overlap-aware colour hits."""
    total = len(data)
    includes = MEMBER_TABLE[data.actual["colour"]]
    stated = data.probabilities["colour"] @ MEMBER_TABLE
    expected = REFERENCE["colour"] @ MEMBER_TABLE
    covered = [
        memberships(COLOUR_LABELS[predicted]) <= memberships(COLOUR_LABELS[actual])
        for predicted, actual in zip(data.predicted["colour"], data.actual["colour"], strict=True)
    ]
    result = {"evaluated": total, "predicted_colour_included": sum(covered), "colours": {}}
    for index, member in enumerate(MEMBERSHIPS):
        probability, actual = stated[:, index], includes[:, index]
        guess = probability > 0.5 + 1e-9
        both = np.column_stack([1 - probability, probability])
        result["colours"][member] = {
            "chance_rate": float(expected[index]),
            "included": int(actual.sum()),
            "average_probability": float(probability.mean()) if total else None,
            "log_loss": float(log_losses(both, actual.astype(int)).mean()) if total else None,
            "brier": float(((probability - actual) ** 2).mean()) if total else None,
            "confusion": {
                "said_yes_was_yes": int((guess & actual).sum()),
                "said_yes_was_no": int((guess & ~actual).sum()),
                "said_no_was_yes": int((~guess & actual).sum()),
                "said_no_was_no": int((~guess & ~actual).sum()),
            },
            "calibration": calibration(probability, actual),
        }
    return result


def misses_by_label(data: Scored, target: str) -> list[dict]:
    """Where the misses fall: for each actual label, how often it was missed."""
    actual, predicted = data.actual[target], data.predicted[target]
    return [
        {
            "label": label,
            "came_up": int((actual == code).sum()),
            "predicted": int((predicted == code).sum()),
            "missed": int(((actual == code) & (predicted != code)).sum()),
        }
        for code, label in enumerate(LABELS[target])
    ]


def history_blocks(data: Scored, *, size: int = MIN_ROUNDS, most: int = 20) -> list[dict]:
    """Performance through time in equal blocks of rounds; a last short block is marked."""
    size = max(size, math.ceil(len(data) / most / size) * size)
    blocks = []
    for start in range(0, len(data), size):
        part = data.part(slice(start, start + size))
        blocks.append(
            {
                "first_period": part.periods[0],
                "last_period": part.periods[-1],
                "rounds": len(part),
                "complete": len(part) == size,
                **{
                    target: {key: scores[key] for key in _HISTORY_KEYS}
                    for target, scores in ((name, target_scores(part, name)) for name in TARGETS)
                },
            }
        )
    return blocks


def performance(data: Scored) -> dict:
    """Everything above for one set of verified predictions."""

    def per_target(function: Callable[[Scored, str], object]) -> dict:
        return {target: function(data, target) for target in TARGETS}

    return {
        "evaluated": len(data),
        "targets": per_target(target_scores),
        "rolling": per_target(rolling_scores),
        "confusion": per_target(confusion),
        "calibration": per_target(target_calibration),
        "membership": membership_scores(data),
        "misses": per_target(misses_by_label),
        "history": history_blocks(data),
    }

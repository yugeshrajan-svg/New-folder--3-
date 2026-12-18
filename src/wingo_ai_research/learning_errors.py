"""Why predictions missed: measurable causes first, then what chance alone explains.

Every cause has its own measurement and one of five verdicts. One miss on its
own never gets a cause, because with ten possible numbers even a perfect model
of a fair draw misses nine times in ten.
"""

from __future__ import annotations

import math

import numpy as np

from .colour import memberships
from .feature_engine import MAX_LAG
from .learning_metrics import (
    LABELS,
    MIN_ROUNDS,
    REFERENCE,
    SIGNIFICANCE,
    TARGETS,
    Scored,
    chance_range,
    target_calibration,
    target_scores,
)
from .learning_models import EQUAL_CHANCES, NUMBERS, family_of, log_losses
from .statistics import _holm_adjust

FOUND = "found"
POSSIBLE = "possible"
NOT_FOUND = "not found"
NOT_ENOUGH = "not enough data"
NOT_APPLICABLE = "not applicable"
EXPLAINS = "explains the misses"
DOES_NOT_EXPLAIN = "does not explain the misses"
CAUSES = {
    "pattern_assumption": "Incorrect pattern assumption",
    "overfitting": "Overfitting",
    "underfitting": "Possible underfitting",
    "training_records": "Too few training records",
    "features": "Excessive or irrelevant features",
    "class_imbalance": "Class imbalance",
    "missing_periods": "Missing periods",
    "distribution_change": "Distribution change",
    "calibration": "Poor probability calibration",
    "random_variation": "Random variation",
}
ROWS_PER_PARAMETER = 10
_MIN_GROUP = 20
_CHANCE_LOSS = math.log(NUMBERS)


def prediction_details(prediction: dict, actual: dict) -> dict:
    """What can be said about one prediction: its conditions, not a cause."""
    chances = prediction["number_probabilities"]
    given = chances[actual["number"]]
    snapshot = prediction["input_snapshot"]
    conditions = []
    if prediction["past_results"] < MAX_LAG:
        conditions.append("soon after a missing period")
    if snapshot.get("earlier_examples", _MIN_GROUP) < _MIN_GROUP:
        conditions.append("few earlier examples of this situation")
    if given < 0.5 / NUMBERS:
        conditions.append("the model thought this number unlikely")
    missed = [target for target in TARGETS if prediction[f"predicted_{target}"] != actual[target]]
    if "number" in missed and max(chances) >= 2 / NUMBERS:
        conditions.append("confident miss")
    return {
        "missed": missed,
        "probability_given_to_result": round(given, 6),
        "rank_of_result": 1 + sum(chance > given + 1e-12 for chance in chances),
        "conditions": conditions,
        "cause": "not identifiable from one result" if missed else None,
    }


def result_row(prediction: dict, actual: dict, evaluated_at: str) -> dict:
    """Match one stored prediction with the stored historical result."""
    return {
        "prediction_id": prediction["id"],
        "actual_number": actual["number"],
        "actual_colour": actual["colour"],
        "actual_size": actual["size"],
        "number_correct": int(prediction["predicted_number"] == actual["number"]),
        "colour_correct": int(prediction["predicted_colour"] == actual["colour"]),
        "colour_included": int(
            memberships(prediction["predicted_colour"]) <= memberships(actual["colour"])
        ),
        "size_correct": int(prediction["predicted_size"] == actual["size"]),
        "error_analysis": prediction_details(prediction, actual),
        "evaluated_at": evaluated_at,
    }


def _finding(cause: str, status: str, evidence: str, p_value: float | None = None) -> dict:
    return {
        "cause": cause,
        "title": CAUSES[cause],
        "status": status,
        "evidence": evidence,
        "p_value": p_value,
        "adjusted_p_value": None,
    }


def _tail(mean: float, spread: float, rounds: int) -> float:
    """One-sided p-value that a mean above zero is only noise."""
    from scipy.stats import t

    if spread <= 1e-12:
        return 0.0 if mean > 1e-12 else 1.0
    return float(t.sf(mean / (spread / math.sqrt(rounds)), rounds - 1))


def _pattern(model: dict, data: Scored) -> dict:
    cause = "pattern_assumption"
    if model["model_name"] == EQUAL_CHANCES:
        return _finding(cause, NOT_APPLICABLE, "This model assumes no pattern.")
    if len(data) < MIN_ROUNDS:
        return _finding(cause, NOT_ENOUGH, f"Needs {MIN_ROUNDS} evaluated rounds.")
    chances, actual = data.probabilities["number"], data.actual["number"]
    got = chances[np.arange(len(data)), actual] - 1 / NUMBERS
    claimed = (chances**2).sum(axis=1) - 1 / NUMBERS
    shortfall = claimed - got
    p_value = _tail(shortfall.mean(), shortfall.std(ddof=1), len(data))
    held = _tail(got.mean(), got.std(ddof=1), len(data)) <= SIGNIFICANCE
    return _finding(
        cause,
        NOT_FOUND,
        f"Assumption: {family_of(model['model_name']).assumption} The model expected to give the "
        f"results {round(100 * claimed.mean(), 2) + 0.0:.2f} points more probability than equal "
        f"chances; it gave {round(100 * got.mean(), 2) + 0.0:+.2f}. "
        + (
            "The pattern held on unseen rounds."
            if held
            else "These rounds do not confirm the pattern."
        ),
        p_value,
    )


def _overfitting(model: dict, data: Scored) -> dict:
    cause = "overfitting"
    if model["model_name"] == EQUAL_CHANCES:
        return _finding(cause, NOT_APPLICABLE, "This model learns nothing from the data.")
    if len(data) < MIN_ROUNDS:
        return _finding(cause, NOT_ENOUGH, f"Needs {MIN_ROUNDS} evaluated rounds.")
    trained = _CHANCE_LOSS - model["training_scores"]["training_log_loss"]
    worse = log_losses(data.probabilities["number"], data.actual["number"]) - _CHANCE_LOSS
    evidence = (
        f"Compared with equal chances, log loss was {trained:.4f} better on the training rounds "
        f"and {abs(worse.mean()):.4f} {'worse' if worse.mean() > 0 else 'better'} on unseen ones."
    )
    if trained < 0.00005:  # learned nothing that shows in four decimals
        return _finding(cause, NOT_FOUND, evidence)
    p_value = _tail(worse.mean(), worse.std(ddof=1), len(data))
    return _finding(cause, POSSIBLE if worse.mean() > 0 else NOT_FOUND, evidence, p_value)


def _underfitting(model: dict, data: Scored) -> dict:
    cause = "underfitting"
    if model["model_name"] == EQUAL_CHANCES:
        return _finding(cause, NOT_APPLICABLE, "This model has no adjustable parameters.")
    scores = model["training_scores"]
    if len(data) < MIN_ROUNDS or scores.get("tuning_rounds", 0) < MIN_ROUNDS:
        return _finding(cause, NOT_ENOUGH, "Needs enough chronological tuning and test rounds.")
    fits_poorly = (
        scores["training_log_loss"] >= _CHANCE_LOSS - 0.01
        and scores["tuning_log_loss"] >= _CHANCE_LOSS - 0.01
    )
    return _finding(
        cause,
        POSSIBLE if fits_poorly else NOT_FOUND,
        "Training and internal validation losses were both near or above chance. This can "
        "reflect a model that is too simple or a history without learnable signal."
        if fits_poorly
        else "Training and internal validation did not both fit poorly against chance.",
    )


def _training_records(model: dict) -> dict:
    cause, parameters = "training_records", model["training_scores"]["parameters"]
    rows = model["training_records"]
    if not parameters:
        return _finding(cause, NOT_APPLICABLE, "This model has nothing to fit.")
    minimum = getattr(family_of(model["model_name"]), "minimum_rounds", 0)
    if minimum:  # penalties and averaging hold these types back, so counting values says little
        rows = model["training_scores"]["eligible_rounds"]
        return _finding(
            cause,
            FOUND if rows < minimum else NOT_FOUND,
            f"{rows:,} usable training rounds; this model type needs at least {minimum:,}.",
        )
    needed = ROWS_PER_PARAMETER * parameters
    return _finding(
        cause,
        FOUND if rows < needed else NOT_FOUND,
        f"{rows:,} training rounds for {parameters:,} adjustable values; "
        f"{needed:,} is a reasonable minimum.",
    )


def _features(model: dict) -> dict:
    cause, scores = "features", model["training_scores"]
    if not scores.get("selection"):
        return _finding(cause, NOT_APPLICABLE, "This model does not use the feature list.")
    p_value = scores["selection"]["best_adjusted_p"]
    if p_value is None:
        return _finding(cause, NOT_ENOUGH, "Too few training rounds to choose any feature.")
    stable = [share for share in scores["stable_features"].values() if share == 1]
    return _finding(
        cause,
        FOUND if p_value > SIGNIFICANCE else NOT_FOUND,
        f"{len(scores['features'])} chosen from {scores['selection']['columns_tried']:,} columns. "
        f"The strongest has p = {p_value:.2g} after allowing for that many tries. "
        f"Earlier parts of the training rounds led to {len(scores['stable_features'])} different "
        f"features; {len(stable)} of them were chosen every time.",
    )


def _imbalance(data: Scored) -> dict:
    from scipy.stats import chisquare

    cause = "class_imbalance"
    if len(data) < MIN_ROUNDS:
        return _finding(cause, NOT_ENOUGH, f"Needs {MIN_ROUNDS} evaluated rounds.")
    actual, predicted = data.actual["colour"], data.predicted["colour"]
    ignored = [
        (label, int((actual == code).sum()))
        for code, label in enumerate(LABELS["colour"])
        if (actual == code).sum() >= 5 and not (predicted == code).any()
    ]
    counts = np.bincount(data.actual["number"], minlength=NUMBERS)
    uneven = float(chisquare(counts).pvalue)
    numbers = (
        f"Numbers came up {counts.min()} to {counts.max()} times each "
        f"(p = {uneven:.2g} for equal shares)."
    )
    if ignored:
        missing = ", ".join(f"{label} (came up {count} times)" for label, count in ignored)
        return _finding(
            cause,
            FOUND,
            f"Never predicted: {missing}. Naming only the most likely colour misses every rarer "
            f"one. {numbers}",
        )
    return _finding(cause, NOT_FOUND, f"Every colour that came up was predicted. {numbers}")


def _missing_periods(data: Scored, skipped: int) -> dict:
    from scipy.stats import ttest_ind

    cause = "missing_periods"
    lost = f"{skipped:,} rounds in the test span could not be evaluated after missing periods."
    losses = log_losses(data.probabilities["number"], data.actual["number"])
    near = data.past_results < MAX_LAG
    if not skipped and not near.any():
        return _finding(cause, NOT_FOUND, "No missing period affected these rounds.")
    if min(near.sum(), (~near).sum()) < _MIN_GROUP:
        return _finding(
            cause,
            NOT_ENOUGH,
            f"{lost} Comparing accuracy soon after a gap needs {_MIN_GROUP} rounds on each side; "
            f"there are {int(near.sum())} and {int((~near).sum())}.",
        )
    gap = losses[near].mean() - losses[~near].mean()
    p_value = 1.0  # equal chances gives every round the same loss, so there is nothing to test
    if losses.std() > 1e-12:
        p_value = float(
            ttest_ind(losses[near], losses[~near], equal_var=False, alternative="greater").pvalue
        )
    return _finding(
        cause,
        NOT_FOUND,
        f"{lost} Log loss was {abs(gap):.4f} {'worse' if gap > 0 else 'better'} in the first "
        f"{MAX_LAG} rounds after a gap.",
        p_value,
    )


def label_change(before: np.ndarray, after: np.ndarray) -> tuple[float, float]:
    """Difference in number shares (0 to 1) and its chi-square p-value."""
    from scipy.stats import chi2_contingency

    table = np.array([np.bincount(part, minlength=NUMBERS) for part in (before, after)])
    distance = float(np.abs(table[0] / len(before) - table[1] / len(after)).sum() / 2)
    return distance, float(chi2_contingency(table[:, table.sum(axis=0) > 0]).pvalue)


def _distribution(training_numbers: np.ndarray, data: Scored) -> dict:
    cause = "distribution_change"
    if min(len(training_numbers), len(data)) < MIN_ROUNDS:
        return _finding(
            cause,
            NOT_ENOUGH,
            f"Needs {MIN_ROUNDS} rounds before and after; there are {len(training_numbers)} "
            f"and {len(data)}.",
        )
    distance, p_value = label_change(training_numbers, data.actual["number"])
    return _finding(
        cause,
        NOT_FOUND,
        f"Number shares differ by {100 * distance:.1f}% between training and test rounds.",
        p_value,
    )


def _calibration(data: Scored) -> dict:
    cause = "calibration"
    results = {target: target_calibration(data, target) for target in TARGETS}
    if any(result["p_value"] is None for result in results.values()):
        return _finding(cause, NOT_ENOUGH, f"Needs {MIN_ROUNDS} evaluated rounds.")
    text = "; ".join(
        f"{'Big/Small' if target == 'size' else target} off by {100 * result['error']:.1f} points "
        f"(a perfect model: {100 * result['error_if_perfect']:.1f})"
        for target, result in results.items()
    )
    smallest = min(result["p_value"] for result in results.values())
    return _finding(cause, NOT_FOUND, f"Average gap: {text}.", min(1.0, smallest * len(results)))


def _random_variation(data: Scored, systematic: list[str]) -> dict:
    cause = "random_variation"
    parts, inside = [], []
    for target in TARGETS:
        scores = target_scores(data, target)
        expected = REFERENCE[target][data.predicted[target]]
        low, high = chance_range(expected, SIGNIFICANCE / len(TARGETS))
        misses = (len(data) - high, len(data) - low)
        inside.append(misses[0] <= scores["incorrect"] <= misses[1])
        name = "Big/Small" if target == "size" else target
        parts.append(f"{name} {scores['incorrect']} ({misses[0]} to {misses[1]})")
    evidence = (
        f"Misses in {len(data):,} rounds: {', '.join(parts)}. Chance alone keeps all three inside "
        "the ranges shown 95% of the time."
    )
    if all(inside):
        evidence += " The number of misses needs no other explanation" + (
            ", although the causes found above are real weaknesses." if systematic else "."
        )
    return _finding(cause, EXPLAINS if all(inside) else DOES_NOT_EXPLAIN, evidence)


def analyze_errors(
    model: dict, data: Scored, *, training_numbers: np.ndarray, skipped_rounds: int
) -> dict:
    """Findings for one model on the rounds it predicted before seeing them."""
    if not len(data):
        return {"evaluated": 0, "findings": [], "systematic": [], "conclusion": "Nothing to score."}
    findings = [
        _pattern(model, data),
        _overfitting(model, data),
        _underfitting(model, data),
        _training_records(model),
        _features(model),
        _imbalance(data),
        _missing_periods(data, skipped_rounds),
        _distribution(training_numbers, data),
        _calibration(data),
    ]
    tested = [finding for finding in findings if finding["p_value"] is not None]
    adjusted = [{"p_value": finding["p_value"], "status": "performed"} for finding in tested]
    _holm_adjust(adjusted, SIGNIFICANCE)
    for finding, test in zip(tested, adjusted, strict=True):
        finding["adjusted_p_value"] = test["holm_adjusted_p_value"]
        if test["reject_null_after_holm"]:
            finding["status"] = FOUND
    systematic = [finding["cause"] for finding in findings if finding["status"] == FOUND]
    chance = _random_variation(data, systematic)
    return {
        "evaluated": len(data),
        "findings": [*findings, chance],
        "systematic": systematic,
        "conclusion": _conclusion(systematic, chance["status"] == EXPLAINS),
    }


def _conclusion(systematic: list[str], like_chance: bool) -> str:
    names = ", ".join(CAUSES[cause].lower() for cause in systematic)
    if systematic and like_chance:
        return (
            f"Measurable weaknesses: {names}. The number of misses is still what chance alone "
            "gives, so no learnable cause of individual misses was identified."
        )
    if systematic:
        return f"Measurable causes: {names}. Misses also differ from what chance alone gives."
    if like_chance:
        return "No systematic cause found. The misses look like random variation."
    return "Misses differ from what chance alone gives, but no listed cause explains why."


def rounds_to_detect(target: str, improvement: float) -> int:
    """Rounds needed to notice ``improvement`` in accuracy 8 times in 10 at the 5% level."""
    chance = float(REFERENCE[target].max())
    better = chance + improvement
    spread = 1.959964 * math.sqrt(chance * (1 - chance)) + 0.841621 * math.sqrt(
        better * (1 - better)
    )
    return math.ceil((spread / improvement) ** 2)

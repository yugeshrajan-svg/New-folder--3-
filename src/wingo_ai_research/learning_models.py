"""Small, inspectable models that give every number a probability from past results.

Each family is a pair of plain functions over ``Inputs``, which hold only what
was known before a round. Fitted models are JSON data, never pickled code.
Exact colour and Big/Small probabilities are sums of the number probabilities.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, replace

import numpy as np

from .database import DatabaseError
from .dataset_audit import expected_labels
from .domain import ResultRecord
from .feature_engine import (
    CATALOGUE,
    CATALOGUE_VERSION,
    CONTEXT_LEVELS,
    MAX_CONTEXT,
    Codes,
    compute_features,
    encode_records,
)
from .research_sequence import SequenceReport
from .statistics import COLOUR_LABELS, SIZE_LABELS

NUMBERS = 10
MIN_LEVEL = min(CONTEXT_LEVELS)
MAX_TRAINING_ROUNDS = 10_000
FOLDS = 4
ROWS_PER_FEATURE = 20
DUPLICATE_CORRELATION = 0.95
_FLOOR = 1e-12
_POSITION = {feature.name: index for index, feature in enumerate(CATALOGUE)}


class LearningError(DatabaseError):
    """A learning step could not be completed; stored history is unaffected."""


class CheckpointError(LearningError):
    """A stored model does not match its recorded hash."""


class Interrupted(Exception):
    """The caller asked a long calculation to stop."""


@dataclass(frozen=True, slots=True)
class Inputs:
    """What was known before each round. No outcome of that round is in here."""

    features: np.ndarray
    past_results: np.ndarray

    def __len__(self) -> int:
        return len(self.past_results)

    def take(self, index) -> Inputs:
        return Inputs(self.features[index], self.past_results[index])

    def lags(self, field: str, count: int) -> np.ndarray:
        """Codes of the latest results, newest first; NaN beyond a missing period."""
        return self.features[:, [_POSITION[f"lag_{lag}_{field}"] for lag in range(1, count + 1)]]


@dataclass(frozen=True, slots=True)
class Rounds:
    """Consecutive stored rounds: inputs, and the outcomes kept apart from them."""

    records: tuple[ResultRecord, ...]
    inputs: Inputs
    outcomes: Codes

    def __len__(self) -> int:
        return len(self.records)

    def take(self, index) -> Rounds:
        positions = np.arange(len(self))[index]
        return Rounds(
            tuple(self.records[position] for position in positions),
            self.inputs.take(positions),
            self.outcomes.take(positions),
        )


def build_rounds(sequence: SequenceReport, *, latest: int) -> Rounds:
    """Inputs and outcomes for the newest ``latest`` records, one unbroken run at a time."""
    skip = max(len(sequence.items) - latest, 0)
    records: list[ResultRecord] = []
    features, past = [], []
    for segment in sequence.segments:
        start, skip = min(skip, len(segment)), max(skip - len(segment), 0)
        if start < len(segment):
            records.extend(segment[start:])
            features.append(compute_features(segment, start=start))
            past.append(np.arange(start, len(segment)))
    return Rounds(
        tuple(records),
        Inputs(
            np.concatenate(features) if features else np.zeros((0, len(CATALOGUE))),
            np.concatenate(past) if past else np.zeros(0, dtype=np.int64),
        ),
        encode_records(tuple(records)),
    )


def next_inputs(segment: tuple[ResultRecord, ...]) -> Inputs:
    """Compute one past-only row after the latest uninterrupted history."""
    if not segment:
        raise ValueError("A completed round is required.")
    recent = segment[-MAX_CONTEXT:]
    # Row t reads only positions < t. Supply an unused final slot to the
    # same feature builder as training, without creating a result in storage.
    features = compute_features((*recent, recent[-1]), start=len(recent))
    return Inputs(features, np.array([len(recent)], dtype=np.int64))


def log_losses(probabilities: np.ndarray, actual: np.ndarray) -> np.ndarray:
    chosen = probabilities[np.arange(len(actual)), actual]
    return -np.log(np.maximum(chosen, _FLOOR))


# --- feature selection -------------------------------------------------------------------


def design_columns(level: int) -> list[tuple[int, int | None]]:
    """Every catalogue feature known after ``level`` past results; labels become yes/no columns."""
    return [
        (position, label)
        for position, feature in enumerate(CATALOGUE)
        if feature.context <= level
        for label in (range(len(feature.labels)) if feature.labels else (None,))
    ]


def column_name(column: tuple[int, int | None]) -> str:
    feature = CATALOGUE[column[0]]
    return feature.name if column[1] is None else f"{feature.name} = {feature.labels[column[1]]}"


def design_values(features: np.ndarray, columns: list) -> np.ndarray:
    """One column per chosen feature or feature label."""
    values = features[:, [position for position, _ in columns]]
    for index, (_, label) in enumerate(columns):
        if label is not None:
            values[:, index] = values[:, index] == label
    return values


def select_features(
    features: np.ndarray,
    numbers: np.ndarray,
    level: int,
    limit: int,
    *,
    rank: Callable[[np.ndarray, np.ndarray], np.ndarray] | None = None,
) -> tuple[list[tuple[int, int | None]], dict]:
    """The columns most related to the next number, using the given training rows only.

    Ranked by the F test across the ten numbers, or by ``rank``. A column that
    nearly repeats a chosen one is skipped. ``best_adjusted_p`` (always from the
    F test) says whether even the strongest column stands out from the number of
    columns that were tried.
    """
    from scipy.stats import f as f_distribution

    columns = design_columns(level)
    values = design_values(features, columns)
    rows = len(values)
    spread = values.std(axis=0)
    usable = np.flatnonzero(spread > 1e-12)
    values = (values[:, usable] - values[:, usable].mean(axis=0)) / spread[usable]
    groups = np.eye(NUMBERS)[numbers]
    sizes = groups.sum(axis=0)
    seen = sizes > 0
    between = ((groups.T[seen] @ values) ** 2 / sizes[seen, None]).sum(axis=0)
    df_between, df_within = int(seen.sum()) - 1, rows - int(seen.sum())
    if not len(usable) or df_between < 1 or df_within < 1:
        return [], {"columns_tried": len(usable), "best_adjusted_p": None}
    statistic = (between / df_between) / (np.maximum(rows - between, 1e-9) / df_within)
    chosen: list[int] = []
    strength = statistic if rank is None else rank(values, numbers)
    for index in np.argsort(-strength, kind="stable"):
        if len(chosen) == limit:
            break
        overlap = np.abs(values[:, chosen].T @ values[:, index]) / rows
        if not chosen or overlap.max() < DUPLICATE_CORRELATION:
            chosen.append(int(index))
    best = float(f_distribution.sf(statistic.max(), df_between, df_within))
    return [columns[usable[index]] for index in chosen], {
        "columns_tried": len(usable),
        "best_adjusted_p": min(best * len(usable), 1.0),
    }


# --- model families ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Family:
    """``settings`` run from simplest to most flexible; ties are settled in that order."""

    name: str
    title: str
    assumption: str
    settings: tuple[dict, ...]
    fit: Callable[[Rounds, dict, int], dict]
    predict: Callable[[dict, Inputs], np.ndarray]
    parameters: Callable[[dict], int]
    support: Callable[[dict, Inputs], np.ndarray | None] = lambda state, inputs: None

    def can_predict(self) -> bool:
        return True


def _frequency_table(numbers: np.ndarray, strength: float) -> np.ndarray:
    counts = np.bincount(numbers, minlength=NUMBERS)
    return (counts + strength / NUMBERS) / (counts.sum() + strength)


def _equal(state: dict, inputs: Inputs) -> np.ndarray:
    return np.full((len(inputs), NUMBERS), 1 / NUMBERS)


def _fit_frequency(rounds: Rounds, settings: dict, level: int) -> dict:
    return {"base": _frequency_table(rounds.outcomes.numbers, settings["strength"]).tolist()}


def _predict_frequency(state: dict, inputs: Inputs) -> np.ndarray:
    return np.tile(np.array(state["base"]), (len(inputs), 1))


def situation_codes(field: str, size: int, count: int) -> Callable[[Inputs], np.ndarray]:
    """Number the situations formed by the latest ``count`` results; -1 when one is missing."""

    def code(inputs: Inputs) -> np.ndarray:
        lags = inputs.lags(field, count)
        known = ~np.isnan(lags).any(axis=1)
        codes = np.full(len(inputs), -1)
        codes[known] = lags[known].astype(np.int64) @ size ** np.arange(count)
        return codes

    return code


def _situation_family(
    name: str, title: str, assumption: str, field: str, size: int, count: int
) -> Family:
    """Next-number shares per situation, pulled towards a shorter memory where data is thin."""
    coders = [situation_codes(field, size, length) for length in range(1, count + 1)]
    # The Big/Small pattern has one memory length; the Markov chains fall back step by step.
    steps = coders if field == "number" else coders[-1:]

    def fit(rounds: Rounds, settings: dict, level: int) -> dict:
        strength, numbers = settings["strength"], rounds.outcomes.numbers
        base = _frequency_table(numbers, strength)
        table, counts = base[None, :], np.zeros((1, NUMBERS))
        for coder in steps:
            codes = coder(rounds.inputs)
            known = codes >= 0
            situations = size ** (coders.index(coder) + 1)
            counts = np.bincount(
                codes[known] * NUMBERS + numbers[known], minlength=situations * NUMBERS
            ).reshape(situations, NUMBERS)
            # The oldest result has the highest place value, so the shorter memory repeats.
            fallback = np.tile(table, (situations // len(table), 1))
            table = (counts + strength * fallback) / (counts.sum(axis=1, keepdims=True) + strength)
        return {
            "base": base.tolist(),
            "table": table.tolist(),
            "support": counts.sum(axis=1).astype(int).tolist(),
        }

    def predict(state: dict, inputs: Inputs) -> np.ndarray:
        codes = coders[-1](inputs)
        return np.where(codes[:, None] >= 0, np.array(state["table"])[codes], state["base"])

    def support(state: dict, inputs: Inputs) -> np.ndarray:
        codes = coders[-1](inputs)
        return np.where(codes >= 0, np.array(state["support"])[codes], 0)

    return Family(
        name,
        title,
        assumption,
        tuple({"strength": strength} for strength in (1000, 300, 100, 30)),
        fit,
        predict,
        lambda state: len(state["table"]) * (NUMBERS - 1),
        support,
    )


def _fit_softmax(rounds: Rounds, settings: dict, level: int) -> dict:
    """Multinomial logistic regression whose penalty pulls it towards equal chances."""
    from scipy.optimize import minimize

    rows = rounds.take(rounds.inputs.past_results >= level)
    limit = min(settings["features"], len(rows) // ROWS_PER_FEATURE)
    columns, selection = (
        select_features(rows.inputs.features, rows.outcomes.numbers, level, limit)
        if limit
        else ([], {"columns_tried": 0, "best_adjusted_p": None})
    )
    values = design_values(rows.inputs.features, columns)
    mean, scale = values.mean(axis=0), values.std(axis=0)
    design = np.column_stack([np.ones(len(rows)), (values - mean) / scale])
    target = np.eye(NUMBERS)[rows.outcomes.numbers]
    penalty = settings["penalty"]

    def objective(flat: np.ndarray) -> tuple[float, np.ndarray]:
        weights = flat.reshape(design.shape[1], NUMBERS)
        scores = design @ weights
        scores -= scores.max(axis=1, keepdims=True)
        log_total = np.log(np.exp(scores).sum(axis=1, keepdims=True))
        loss = -(target * (scores - log_total)).sum() + penalty / 2 * (flat @ flat)
        gradient = design.T @ (np.exp(scores - log_total) - target) + penalty * weights
        return loss, gradient.ravel()

    start = np.zeros(design.shape[1] * NUMBERS)
    solution = minimize(objective, start, jac=True, method="L-BFGS-B", options={"maxiter": 200})
    return {
        "level": level,
        "columns": [list(column) for column in columns],
        "names": [column_name(column) for column in columns],
        "mean": mean.tolist(),
        "scale": scale.tolist(),
        "weights": solution.x.reshape(design.shape[1], NUMBERS).tolist(),
        "selection": selection,
    }


def _predict_softmax(state: dict, inputs: Inputs) -> np.ndarray:
    probabilities = _equal(state, inputs)
    known = inputs.past_results >= state["level"]  # equal chances until enough history exists
    values = design_values(inputs.features[known], [tuple(column) for column in state["columns"]])
    design = np.column_stack([np.ones(len(values)), (values - state["mean"]) / state["scale"]])
    scores = design @ np.array(state["weights"])
    scores = np.exp(scores - scores.max(axis=1, keepdims=True))
    probabilities[known] = scores / scores.sum(axis=1, keepdims=True)
    return probabilities


EQUAL_CHANCES = "equal_chances"
FEATURE_MODEL = "selected_features"
# From simplest to most flexible; equal scores are settled in this order.
FAMILIES = {
    family.name: family
    for family in (
        Family(
            EQUAL_CHANCES,
            "Equal chances",
            "Every number is equally likely.",
            ({},),
            lambda rounds, settings, level: {},
            _equal,
            lambda state: 0,
        ),
        Family(
            "frequency",
            "Number frequency",
            "Numbers that came up more often stay more likely.",
            tuple({"strength": strength} for strength in (1000, 300, 100, 30)),
            _fit_frequency,
            _predict_frequency,
            lambda state: NUMBERS - 1,
        ),
        _situation_family(
            "size_pattern",
            "Big/Small pattern",
            "The last three Big/Small results say something about the next number.",
            "size",
            len(SIZE_LABELS),
            3,
        ),
        _situation_family(
            "markov_1",
            "Markov, last number",
            "The last number says something about the next one.",
            "number",
            NUMBERS,
            1,
        ),
        _situation_family(
            "markov_2",
            "Markov, last two numbers",
            "The last two numbers say something about the next one.",
            "number",
            NUMBERS,
            2,
        ),
        Family(
            FEATURE_MODEL,
            "Selected features",
            "A few features chosen from the catalogue say something about the next number.",
            tuple(
                {"features": features, "penalty": penalty}
                for features in (3, 10, 30)
                for penalty in (1000, 100)
            ),
            _fit_softmax,
            _predict_softmax,
            lambda state: len(state["weights"]) * (NUMBERS - 1),
        ),
    )
}


def family_of(name: str) -> Family | None:
    """One of the six statistical models above, or an advanced model."""
    if name in FAMILIES:
        return FAMILIES[name]
    from .model_registry import ADVANCED

    return ADVANCED.get(name)


# --- fitted models and checkpoints -------------------------------------------------------


def _label_table(codes: np.ndarray, numbers: np.ndarray, labels: tuple, part: int) -> np.ndarray:
    """Share of each label per number: the declared rule, corrected by what training shows."""
    table = np.zeros((NUMBERS, len(labels)))
    for number in range(NUMBERS):
        table[number, labels.index(expected_labels(number)[part])] = 1.0
    np.add.at(table, (numbers, codes), 1.0)
    return table / table.sum(axis=1, keepdims=True)


@dataclass(frozen=True, slots=True)
class Model:
    family: str
    settings: dict
    state: dict
    colour_table: np.ndarray
    size_table: np.ndarray
    members: tuple[Model, ...] = ()  # only for ensembles; stored as references

    @property
    def parameters(self) -> int:
        return family_of(self.family).parameters(self.state)

    def predict(self, inputs: Inputs) -> np.ndarray:
        if self.members:
            inputs = [member.predict(inputs) for member in self.members]
        probabilities = family_of(self.family).predict(self.state, inputs)
        if "calibration" in self.state:
            from .model_tuning import apply_calibration

            return apply_calibration(probabilities, **self.state["calibration"])
        if self.family in FAMILIES and "exponent" in self.state:
            from .advanced_models import sharpen

            return sharpen(probabilities, self.state["exponent"])
        return probabilities

    def with_members(self, members: tuple[Model, ...]) -> Model:
        return replace(self, members=members)

    def probabilities(self, inputs: Inputs) -> dict[str, np.ndarray]:
        numbers = self.predict(inputs)
        return {
            "number": numbers,
            "colour": numbers @ self.colour_table,
            "size": numbers @ self.size_table,
        }

    def snapshot(self, inputs: Inputs) -> dict:
        """The exact inputs of one round, plus a digest of all 618 feature values."""
        values = inputs.features[0]
        latest = [int(value) for value in inputs.lags("number", 5)[0] if not np.isnan(value)]
        snapshot = {
            "past_results": int(inputs.past_results[0]),
            "latest_numbers": latest,
            "feature_list": CATALOGUE_VERSION,
            "features_sha256": hashlib.sha256(values.astype("<f8").tobytes()).hexdigest(),
        }
        support = family_of(self.family).support(self.state, inputs)
        if support is not None:
            snapshot["earlier_examples"] = int(support[0])
        if self.family == FEATURE_MODEL:
            columns = [tuple(column) for column in self.state["columns"]]
            chosen = design_values(inputs.features, columns)[0]
            snapshot["features"] = {
                name: None if np.isnan(value) else round(float(value), 6)
                for name, value in zip(self.state["names"], chosen, strict=True)
            }
        elif "columns" in self.state:
            # Same order as the feature names stored once with the model.
            columns = [tuple(column) for column in self.state["columns"]]
            snapshot["feature_values"] = [
                None if np.isnan(value) else float(f"{value:.5g}")
                for value in design_values(inputs.features, columns)[0]
            ]
        return snapshot

    def to_checkpoint(self) -> tuple[str, str]:
        text = json.dumps(
            {
                "family": self.family,
                "settings": self.settings,
                "state": self.state,
                "colour_table": self.colour_table.tolist(),
                "size_table": self.size_table.tolist(),
                "feature_list": CATALOGUE_VERSION,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return text, hashlib.sha256(text.encode()).hexdigest()

    @classmethod
    def from_checkpoint(cls, text: str, digest: str) -> Model:
        if hashlib.sha256(text.encode()).hexdigest() != digest:
            raise CheckpointError("The saved model does not match its recorded hash.")
        data = json.loads(text)
        family = family_of(data["family"])
        if family is None:
            raise CheckpointError(f"This version has no model family named {data['family']!r}.")
        if not family.can_predict():
            raise CheckpointError(f"{family.title} cannot run: its library is not installed.")
        if "columns" in data["state"] and data["feature_list"] != CATALOGUE_VERSION:
            raise CheckpointError("The feature list changed since this model was trained.")
        return cls(
            data["family"],
            data["settings"],
            data["state"],
            np.array(data["colour_table"]),
            np.array(data["size_table"]),
        )


def fit_model(name: str, settings: dict, rounds: Rounds, level: int) -> Model:
    window = settings.get("window")
    if window and name in FAMILIES:
        rounds = rounds.take(slice(-window, None))
    state = family_of(name).fit(rounds, settings, level)
    if "exponent" in settings and name in FAMILIES:
        state["exponent"] = settings["exponent"]
    return finished_model(name, settings, state, rounds)


def finished_model(name: str, settings: dict, state: dict, rounds: Rounds) -> Model:
    """Add the colour and size shares of each number, so every target shares one forecast."""
    outcomes = rounds.outcomes
    return Model(
        name,
        settings,
        state,
        _label_table(outcomes.colours, outcomes.numbers, COLOUR_LABELS, 0),
        _label_table(outcomes.sizes, outcomes.numbers, SIZE_LABELS, 1),
    )


# --- tuning on earlier data only ---------------------------------------------------------


def simplest_within_error(losses: list[np.ndarray]) -> int:
    """First candidate, in order of simplicity, within one standard error of the best."""
    best = losses[int(np.argmin([loss.mean() for loss in losses]))]
    for index, loss in enumerate(losses):
        gap = loss - best
        if gap.mean() <= gap.std(ddof=1) / np.sqrt(len(gap)) + 1e-12:
            return index
    raise AssertionError("the best candidate always qualifies")


@dataclass(frozen=True, slots=True)
class Tuned:
    family: str
    settings: dict
    losses: np.ndarray  # log loss on rounds later than the data each fold was fitted on
    scores: tuple[dict, ...]
    stable_features: dict[str, float]
    probabilities: np.ndarray  # number probabilities behind ``losses``, row by row
    exponent: float = 1.0  # probability calibration; see ``model_tuning``
    overfitted: bool = False


def time_folds(rounds: Rounds, level: int) -> list[tuple[np.ndarray, np.ndarray]]:
    """Expanding folds: train on everything before a block, score the block."""
    targets = np.flatnonzero(rounds.inputs.past_results >= level)
    blocks = np.array_split(targets[len(targets) // 2 :], FOLDS)
    return [(np.arange(block[0]), block) for block in blocks if len(block)]


def tune(
    name: str,
    rounds: Rounds,
    level: int,
    *,
    stop: Callable[[], bool] = lambda: False,
    window: int | None = None,
    calibrate: bool = False,
    expand: bool = False,
    simplify: bool = False,
) -> Tuned:
    """Compare feedback-driven adjustments on the same forward validation folds."""
    from .advanced_models import Compute
    from .model_tuning import Budget, stopping, tune_statistical, using

    with using(Compute(stop=stopping(stop))):
        return tune_statistical(
            name,
            rounds,
            level,
            Budget(),
            window=window,
            calibrate=calibrate,
            expand=expand,
            simplify=simplify,
        )


def stable_shares(folds: list[set[str]]) -> dict[str, float]:
    """In what share of the folds each feature was chosen."""
    return {
        feature: sum(feature in fold for fold in folds) / len(folds)
        for feature in sorted(set().union(*folds))
    }

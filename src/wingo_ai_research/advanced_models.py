"""Training and prediction for the advanced model families.

Libraries are imported only inside the functions that need them. Fitted models
are plain numbers or the library's own data format inside JSON, never pickled
code. Forests, gradient boosting, logistic regression, Bayesian, online and
recurrent models predict with NumPy alone; XGBoost, LightGBM and CatBoost need
their library.
"""

from __future__ import annotations

import base64
import hashlib
import json
import zlib
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import lru_cache

import numpy as np

from . import recurrent
from .feature_engine import MAX_LAG
from .feature_selection import prepare, transform
from .learning_models import NUMBERS, Inputs, Interrupted, Rounds, situation_codes
from .statistics import COLOUR_LABELS, SIZE_LABELS

_FLOOR = 1e-4
_MIN_LEAF = 20


@dataclass(frozen=True, slots=True)
class Compute:
    """How a model may use the machine. Never part of the model itself."""

    threads: int = 1
    device: str = "cpu"
    seed: int = 1729
    stop: Callable[[], None] = lambda: None  # raises when training has to end
    cache: dict = field(default_factory=dict)
    device_update: Callable[[str, str], None] = lambda *_: None
    cpu_fallback: set[str] = field(default_factory=set)
    cache_limit: int = 128


COMPUTE: ContextVar[Compute | None] = ContextVar("compute", default=None)


def compute() -> Compute:
    return COMPUTE.get() or Compute()


# --- compact storage ---------------------------------------------------------------------


def pack(array: np.ndarray) -> dict:
    data = base64.b64encode(zlib.compress(array.tobytes(), 6)).decode()
    return {"type": array.dtype.str, "shape": list(array.shape), "data": data}


@lru_cache(maxsize=512)
def _unpack(data: str, kind: str, shape: tuple[int, ...]) -> np.ndarray:
    return np.frombuffer(zlib.decompress(base64.b64decode(data)), kind).reshape(shape)


def unpack(stored: dict) -> np.ndarray:
    """Read-only, and kept in memory because rounds are predicted one at a time."""
    return _unpack(stored["data"], stored["type"], tuple(stored["shape"]))


def _pack_bytes(content: bytes) -> str:
    return base64.b64encode(zlib.compress(content, 6)).decode()


def _unpack_bytes(text: str) -> bytes:
    return zlib.decompress(base64.b64decode(text))


# --- shared steps ------------------------------------------------------------------------


def softmax(scores: np.ndarray) -> np.ndarray:
    scores = np.exp(scores - scores.max(axis=1, keepdims=True))
    return scores / scores.sum(axis=1, keepdims=True)


def sharpen(probabilities: np.ndarray, exponent: float) -> np.ndarray:
    """Temperature scaling: below 1 pulls towards equal chances, 0 is equal chances."""
    if exponent == 1:
        return probabilities
    return softmax(exponent * np.log(np.maximum(probabilities, 1e-12)))


def recent(rounds: Rounds, settings: dict, level: int) -> Rounds:
    """Training rows with enough history, limited to the chosen training window."""
    rows = rounds.take(rounds.inputs.past_results >= level)
    window = settings.get("window", 0)
    return rows.take(slice(-window, None)) if window else rows


def _finish(state: dict, inputs: Inputs, known: np.ndarray, chances: np.ndarray) -> np.ndarray:
    """Equal chances where history is too short; never a zero; then calibration."""
    result = np.full((len(inputs), NUMBERS), 1 / NUMBERS)
    chances = chances + _FLOOR
    result[known] = sharpen(
        chances / chances.sum(axis=1, keepdims=True), state.get("exponent", 1.0)
    )
    return result


def feature_fit(train: Callable) -> Callable[[Rounds, dict, int], dict]:
    """Select and scale inputs on the training rows, then train on them."""

    def fit(rounds: Rounds, settings: dict, level: int) -> dict:
        rows, machine = recent(rounds, settings, level), compute()
        while len(machine.cache) >= machine.cache_limit:
            del machine.cache[next(iter(machine.cache))]
        prepared, values = prepare(
            rows,
            settings,
            level,
            seed=machine.seed,
            threads=machine.threads,
            cache=machine.cache,
            stop=machine.stop,
        )
        numbers = rows.outcomes.numbers
        weights = None
        if settings.get("balance") == "tempered":
            counts = np.bincount(numbers, minlength=NUMBERS)
            factors = np.sqrt(len(numbers) / (NUMBERS * np.maximum(counts, 1)))
            factors = np.clip(factors, 0.5, 3.0)
            weights = factors[numbers] / factors[numbers].mean()
            prepared["balance_factors"] = factors.tolist()
        fitted, importance = train(values, numbers, settings, machine, sample_weight=weights)
        if importance is not None and "components" not in prepared:
            share = np.asarray(importance, dtype=float)
            total = share.sum()
            fitted["importance"] = (share / total if total > 0 else share).round(6).tolist()
        return {**prepared, **fitted}

    return fit


def feature_predict(raw: Callable) -> Callable[[dict, Inputs], np.ndarray]:
    def predict(state: dict, inputs: Inputs) -> np.ndarray:
        known = inputs.past_results >= state["level"]
        if not known.any():
            return np.full((len(inputs), NUMBERS), 1 / NUMBERS)
        values = transform(state, inputs.features[known])
        chances = raw(state, values)
        if "balance_factors" in state:
            chances = chances / np.asarray(state["balance_factors"])
        return _finish(state, inputs, known, chances)

    return predict


def _leaf(rows: int, settings: dict) -> int:
    return max(_MIN_LEAF, int(settings["leaf_share"] * rows))


def _spread(classes: np.ndarray, columns: np.ndarray, fill: float) -> np.ndarray:
    """Place per-class columns at their number; a number never seen gets ``fill``."""
    result = np.full((*columns.shape[:-1], NUMBERS), fill)
    result[..., classes] = columns
    return result


# --- logistic regression -----------------------------------------------------------------


def train_logistic(values, numbers, settings, machine: Compute, *, sample_weight=None):
    from inspect import signature

    from sklearn.linear_model import LogisticRegression

    freedom = settings["freedom"]
    # scikit-learn 1.10 renamed the setting: alpha is 1 / C.
    renamed = signature(LogisticRegression).parameters.get("alpha")
    strength = {"alpha": 1 / freedom} if renamed else {"C": freedom}
    model = LogisticRegression(**strength, max_iter=500).fit(
        values, numbers, sample_weight=sample_weight
    )
    weights, bias = model.coef_.T, model.intercept_
    if len(model.classes_) == 2 and weights.shape[1] == 1:
        weights = np.column_stack([np.zeros(len(weights)), weights[:, 0]])
        bias = np.array([0.0, bias[0]])
    weights = _spread(model.classes_, weights, 0.0)
    bias = _spread(model.classes_, bias, float(bias.min()) - 5.0)
    return (
        {"weights": weights.tolist(), "bias": bias.tolist(), "parameters": int(weights.size * 0.9)},
        np.abs(weights).sum(axis=1),
    )


def logistic_chances(state: dict, values: np.ndarray) -> np.ndarray:
    return softmax(values @ np.array(state["weights"]) + np.array(state["bias"]))


# --- trees -------------------------------------------------------------------------------


def _flatten(trees: list, value: Callable) -> dict:
    """All trees in one set of arrays; scikit-learn is not needed to read them."""
    sizes = np.array([tree.node_count for tree in trees])
    roots = np.concatenate([[0], np.cumsum(sizes)[:-1]])

    def joined(name: str) -> np.ndarray:
        return np.concatenate([getattr(tree, name) for tree in trees])

    def children(name: str) -> np.ndarray:
        return np.concatenate(
            [getattr(tree, name) + root for tree, root in zip(trees, roots, strict=True)]
        )

    return {
        "roots": pack(roots.astype("<i4")),
        "feature": pack(joined("feature").astype("<i2")),
        "threshold": pack(joined("threshold").astype("<f8")),
        "left": pack(children("children_left").astype("<i4")),
        "right": pack(children("children_right").astype("<i4")),
        "value": pack(np.concatenate([value(tree) for tree in trees]).astype("<f4")),
        "depth": int(max(tree.max_depth for tree in trees)),
    }


def _leaves(forest: dict, values: np.ndarray) -> np.ndarray:
    """The leaf value each row reaches in each tree: (rows, trees, outputs)."""
    feature, threshold = unpack(forest["feature"]), unpack(forest["threshold"])
    left, right = unpack(forest["left"]), unpack(forest["right"])
    values = values.astype(np.float32)  # as scikit-learn compares them
    nodes = np.tile(unpack(forest["roots"]), (len(values), 1))
    rows = np.arange(len(values))[:, None]
    for _ in range(forest["depth"]):
        split = feature[nodes]
        smaller = values[rows, np.maximum(split, 0)] <= threshold[nodes]
        nodes = np.where(split < 0, nodes, np.where(smaller, left[nodes], right[nodes]))
    return unpack(forest["value"])[nodes]


def forest_trainer(kind: str) -> Callable:
    def train(values, numbers, settings, machine: Compute, *, sample_weight=None):
        from sklearn import ensemble

        model = getattr(ensemble, kind)(
            settings["trees"],
            max_depth=settings["depth"],
            min_samples_leaf=_leaf(len(values), settings),
            random_state=machine.seed,
            n_jobs=machine.threads,
        ).fit(values, numbers, sample_weight=sample_weight)
        trees = [item.tree_ for item in model.estimators_]
        forest = _flatten(
            trees, lambda tree: _spread(model.classes_.astype(int), tree.value[:, 0, :], 0.0)
        )
        leaves = sum(tree.n_leaves for tree in trees)
        return (
            {"forest": forest, "parameters": int(leaves * (NUMBERS - 1))},
            model.feature_importances_,
        )

    return train


def forest_chances(state: dict, values: np.ndarray) -> np.ndarray:
    chances = _leaves(state["forest"], values).mean(axis=1, dtype=float)
    return chances / chances.sum(axis=1, keepdims=True)


def train_gradient_boosting(values, numbers, settings, machine: Compute, *, sample_weight=None):
    from sklearn.ensemble import GradientBoostingClassifier

    model = GradientBoostingClassifier(
        n_estimators=settings["rounds"],
        learning_rate=settings["rate"],
        max_depth=settings["depth"],
        min_samples_leaf=_leaf(len(values), settings),
        subsample=0.5,
        max_features="sqrt",
        random_state=machine.seed,
    ).fit(values, numbers, sample_weight=sample_weight)
    trees = [item.tree_ for item in model.estimators_.ravel()]
    shares = np.bincount(numbers, minlength=NUMBERS) / len(numbers)
    return (
        {
            "forest": _flatten(trees, lambda tree: tree.value[:, 0, :]),
            "classes": [int(number) for number in model.classes_],
            "start": np.log(np.maximum(shares, 1e-6)).tolist(),
            "rate": settings["rate"],
            "parameters": int(sum(tree.n_leaves for tree in trees)),
        },
        model.feature_importances_,
    )


def gradient_boosting_chances(state: dict, values: np.ndarray) -> np.ndarray:
    steps = _leaves(state["forest"], values)[..., 0].astype(float)
    classes = state["classes"]
    total = steps.reshape(len(values), -1, len(classes)).sum(axis=1)
    scores = np.tile(state["start"], (len(values), 1))
    scores[:, classes] += state["rate"] * total
    return softmax(scores)


def _fit_with_device(name: str, fit: Callable, machine: Compute):
    if machine.device == "cuda" and name not in machine.cpu_fallback:
        machine.device_update("cuda", "")
        try:
            model = fit("cuda")
        except Interrupted:
            raise
        except Exception as exc:
            machine.cpu_fallback.add(name)
            machine.device_update("cpu", f"{name} fell back to CPU ({type(exc).__name__}).")
            machine.stop()
        else:
            return model
    return fit("cpu")


def train_xgboost(values, numbers, settings, machine: Compute, *, sample_weight=None):
    import xgboost

    matrix = xgboost.DMatrix(values, numbers, weight=sample_weight)

    def fit(device: str):
        model = xgboost.train(
            {
                "objective": "multi:softprob",
                "num_class": NUMBERS,
                "max_depth": settings["depth"],
                "eta": settings["rate"],
                "min_child_weight": 0.09 * _leaf(len(values), settings),
                "subsample": 0.8,
                "colsample_bytree": 0.8,
                "lambda": settings["penalty"],
                "nthread": machine.threads,
                "seed": machine.seed,
                "tree_method": "hist",
                "device": device,
                "verbosity": 0,
            },
            matrix,
            settings["rounds"],
        )
        actual = json.loads(model.save_config())["learner"]["generic_param"]["device"]
        if device == "cuda" and not actual.startswith("cuda"):
            raise RuntimeError("XGBoost did not activate CUDA.")
        return model

    model = _fit_with_device("XGBoost", fit, machine)
    gain = model.get_score(importance_type="total_gain")
    return (
        {
            "booster": _pack_bytes(bytes(model.save_raw("ubj"))),
            "parameters": sum(tree.count("leaf=") for tree in model.get_dump()),
        },
        [gain.get(f"f{index}", 0.0) for index in range(values.shape[1])],
    )


@lru_cache(maxsize=16)
def _xgboost_model(text: str):
    import xgboost

    model = xgboost.Booster({"nthread": 1})
    model.load_model(bytearray(_unpack_bytes(text)))
    model.set_param({"device": "cpu", "nthread": 1})
    return model


def xgboost_chances(state: dict, values: np.ndarray) -> np.ndarray:
    return np.asarray(_xgboost_model(state["booster"]).inplace_predict(values), dtype=float)


def train_lightgbm(values, numbers, settings, machine: Compute, *, sample_weight=None):
    import lightgbm

    model = lightgbm.train(
        {
            "objective": "multiclass",
            "num_class": NUMBERS,
            "max_depth": settings["depth"],
            "num_leaves": 2 ** settings["depth"],
            "learning_rate": settings["rate"],
            "min_data_in_leaf": _leaf(len(values), settings),
            "bagging_fraction": 0.8,
            "bagging_freq": 1,
            "feature_fraction": 0.8,
            "lambda_l2": settings["penalty"],
            "num_threads": machine.threads,
            "seed": machine.seed,
            "deterministic": True,
            "force_row_wise": True,
            "verbosity": -1,
        },
        lightgbm.Dataset(values, numbers, weight=sample_weight),
        settings["rounds"],
    )
    leaves = sum(tree["num_leaves"] for tree in model.dump_model()["tree_info"])
    return (
        {"booster": _pack_bytes(model.model_to_string().encode()), "parameters": int(leaves)},
        model.feature_importance("gain"),
    )


@lru_cache(maxsize=16)
def _lightgbm_model(text: str):
    import lightgbm

    return lightgbm.Booster(model_str=_unpack_bytes(text).decode())


def lightgbm_chances(state: dict, values: np.ndarray) -> np.ndarray:
    return np.asarray(_lightgbm_model(state["booster"]).predict(values, num_threads=1))


def train_catboost(values, numbers, settings, machine: Compute, *, sample_weight=None):
    import tempfile
    from pathlib import Path

    from catboost import CatBoostClassifier

    def fit(device: str):
        return CatBoostClassifier(
            loss_function="MultiClass",
            classes_count=NUMBERS,
            iterations=settings["rounds"],
            depth=settings["depth"],
            learning_rate=settings["rate"],
            l2_leaf_reg=settings["penalty"],
            random_seed=machine.seed,
            thread_count=machine.threads,
            task_type="GPU" if device == "cuda" else "CPU",
            allow_writing_files=False,
            logging_level="Silent",
        ).fit(values, numbers, sample_weight=sample_weight)

    model = _fit_with_device("CatBoost", fit, machine)
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "model.cbm"
        model.save_model(str(path))
        content = path.read_bytes()
    return (
        {
            "booster": _pack_bytes(content),
            "parameters": int(model.tree_count_ * 2 ** settings["depth"] * (NUMBERS - 1)),
        },
        model.get_feature_importance(),
    )


@lru_cache(maxsize=16)
def _catboost_model(text: str):
    from catboost import CatBoostClassifier

    model = CatBoostClassifier()
    model.load_model(blob=_unpack_bytes(text))
    return model


def catboost_chances(state: dict, values: np.ndarray) -> np.ndarray:
    return _catboost_model(state["booster"]).predict_proba(values, thread_count=1)


# --- Bayesian averaging over memory lengths ----------------------------------------------

_CONTEXTS = (
    ("nothing", None, 1, 0),
    ("last Big/Small", "size", len(SIZE_LABELS), 1),
    ("last three Big/Small", "size", len(SIZE_LABELS), 3),
    ("last colour", "exact_colour", len(COLOUR_LABELS), 1),
    ("last number", "number", NUMBERS, 1),
    ("last two numbers", "number", NUMBERS, 2),
)


def _context_codes(inputs: Inputs) -> list[np.ndarray]:
    return [
        situation_codes(field, size, count)(inputs) if field else np.zeros(len(inputs), dtype=int)
        for _, field, size, count in _CONTEXTS
    ]


def fit_bayesian(rounds: Rounds, settings: dict, level: int) -> dict:
    """Dirichlet prior on each table; tables are weighted by how well they predicted the data."""
    rows = recent(rounds, settings, level)
    return bayesian_state(_context_codes(rows.inputs), rows.outcomes.numbers, settings)


def bayesian_state(contexts: list[np.ndarray], numbers: np.ndarray, settings: dict) -> dict:
    """The fitted tables for rounds given as situation codes and their outcomes."""
    from scipy.special import gammaln

    prior = settings["strength"] / NUMBERS
    tables, evidence = [], []
    for codes, (_, _, size, count) in zip(contexts, _CONTEXTS, strict=True):
        known = codes >= 0
        counts = np.bincount(
            codes[known] * NUMBERS + numbers[known],
            minlength=size**count * NUMBERS,
        ).reshape(-1, NUMBERS)
        totals = counts.sum(axis=1)
        evidence.append(
            float(
                (gammaln(counts + prior) - gammaln(prior)).sum()
                + (gammaln(NUMBERS * prior) - gammaln(totals + NUMBERS * prior)).sum()
            )
        )
        tables.append((counts + prior) / (totals[:, None] + NUMBERS * prior))
    weights = np.exp(np.array(evidence) - max(evidence))
    return {
        "tables": [pack(table) for table in tables],
        "weights": (weights / weights.sum()).tolist(),
        "memory": {
            name: round(float(weight), 4)
            for (name, *_), weight in zip(_CONTEXTS, weights / weights.sum(), strict=True)
        },
        "parameters": int(sum(table.size for table in tables) * 0.9),
    }


def predict_bayesian(state: dict, inputs: Inputs) -> np.ndarray:
    tables = [unpack(table) for table in state["tables"]]
    result = np.zeros((len(inputs), NUMBERS))
    for codes, table, weight in zip(_context_codes(inputs), tables, state["weights"], strict=True):
        # An unknown situation falls back to the table without memory.
        result += weight * np.where(codes[:, None] >= 0, table[codes], tables[0][0])
    return sharpen(result, state.get("exponent", 1.0))


# --- online learning ---------------------------------------------------------------------


def _recent_numbers(inputs: Inputs, count: int) -> np.ndarray:
    """(rows, count, 10) yes/no inputs, newest first; all zero beyond a missing period."""
    lags = inputs.lags("number", count)
    return (lags[:, :, None] == np.arange(NUMBERS)).astype(float)


def _online_history(rows: Rounds, memory: int) -> str:
    digest = hashlib.sha256()
    digest.update("|".join(record.period_id for record in rows.records).encode("ascii"))
    digest.update(rows.outcomes.numbers.astype("<i8").tobytes())
    digest.update(rows.inputs.lags("number", memory).astype("<f8").tobytes())
    return digest.hexdigest()


def can_continue_online(state: dict, rounds: Rounds, level: int) -> bool:
    count = state["rounds_learned"]
    rows = recent(rounds, state["learning"], level)
    return 0 < count < len(rows) and state.get("input_history_sha256") == _online_history(
        rows.take(slice(count)), state["learning"]["memory"]
    )


def _learn_online(state: dict, rows: Rounds) -> dict:
    """One pass in time order. Each round is predicted, then learned, and never seen again."""
    settings = state["learning"]
    design = _recent_numbers(rows.inputs, settings["memory"]).reshape(len(rows), -1)
    design = np.column_stack([np.ones(len(rows)), design])
    weights, size = np.array(state["weights"]), np.array(state["step_sizes"])
    numbers = rows.outcomes.numbers
    for row, number in zip(design, numbers, strict=True):
        active = np.flatnonzero(row)
        error = softmax(weights[active].sum(axis=0)[None, :])[0]
        error[number] -= 1
        size[active] += error**2
        weights[active] -= settings["rate"] * error / np.sqrt(size[active])
    return {
        **state,
        "weights": weights.tolist(),
        "step_sizes": size.tolist(),
        "rounds_learned": state["rounds_learned"] + len(rows),
        "last_period": rows.records[-1].period_id if len(rows) else state["last_period"],
    }


def online_settings(settings: dict) -> dict:
    return {
        key: value
        for key, value in settings.items()
        if key in ("memory", "rate") or (key == "window" and value)
    }


def fit_online(rounds: Rounds, settings: dict, level: int) -> dict:
    settings = online_settings(settings)
    shape = (1 + settings["memory"] * NUMBERS, NUMBERS)
    start = {
        "learning": settings,
        "weights": np.zeros(shape).tolist(),
        "step_sizes": np.ones(shape).tolist(),
        "rounds_learned": 0,
        "last_period": None,
        "parameters": shape[0] * (NUMBERS - 1),
    }
    rows = recent(rounds, settings, level)
    return {
        **_learn_online(start, rows),
        "input_history_sha256": _online_history(rows, settings["memory"]),
    }


def update_online(state: dict, rounds: Rounds, level: int) -> dict:
    """Continue an earlier version with only the rounds it has not learned yet."""
    if not can_continue_online(state, rounds, level):
        return fit_online(rounds, state["learning"], level)
    rows = recent(rounds, state["learning"], level)
    updated = _learn_online(state, rows.take(slice(state["rounds_learned"], None)))
    return {**updated, "input_history_sha256": _online_history(rows, state["learning"]["memory"])}


def predict_online(state: dict, inputs: Inputs) -> np.ndarray:
    design = _recent_numbers(inputs, state["learning"]["memory"]).reshape(len(inputs), -1)
    weights = np.array(state["weights"])
    return sharpen(softmax(weights[0] + design @ weights[1:]), state.get("exponent", 1.0))


# --- recurrent networks ------------------------------------------------------------------


def _steps(inputs: Inputs) -> np.ndarray:
    """The latest results as a sequence, oldest first."""
    return _recent_numbers(inputs, MAX_LAG)[:, ::-1]


def recurrent_fit(cell: str) -> Callable[[Rounds, dict, int], dict]:
    def fit(rounds: Rounds, settings: dict, level: int) -> dict:
        rows, machine = recent(rounds, settings, level), compute()
        weights = recurrent.train(
            cell,
            _steps(rows.inputs),
            np.eye(NUMBERS)[rows.outcomes.numbers],
            hidden=settings["hidden"],
            epochs=settings["epochs"],
            decay=settings["decay"],
            seed=machine.seed,
            stop=machine.stop,
        )
        return {
            "weights": {name: pack(value) for name, value in weights.items()},
            "parameters": int(sum(value.size for value in weights.values())),
        }

    return fit


def recurrent_predict(cell: str) -> Callable[[dict, Inputs], np.ndarray]:
    def predict(state: dict, inputs: Inputs) -> np.ndarray:
        weights = {name: unpack(value) for name, value in state["weights"].items()}
        chances = recurrent.predict(cell, weights, _steps(inputs))
        return sharpen(chances, state.get("exponent", 1.0))

    return predict


# --- ensembles ---------------------------------------------------------------------------


def weighted_chances(state: dict, members: list[np.ndarray]) -> np.ndarray:
    """Average of the member probabilities."""
    return np.tensordot(state["weights"], np.array(members), axes=1)


def stacked_chances(state: dict, members: list[np.ndarray]) -> np.ndarray:
    """A second model on top: member log probabilities, each with its own weight."""
    logs = np.log(np.maximum(np.array(members), 1e-12))
    return softmax(np.tensordot(state["weights"], logs, axes=1))

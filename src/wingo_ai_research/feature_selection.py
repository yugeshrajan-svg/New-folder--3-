"""Choose inputs for the advanced models from the 618-feature pool, using training rows only.

``prepare`` learns everything (ranking, scaling, components) from the rows it is
given; ``transform`` only applies it. A fold or a final fit passes its own
training rows, so later rounds can never influence the choice.
"""

from __future__ import annotations

from collections.abc import Callable

import numpy as np

from .learning_models import (
    NUMBERS,
    Rounds,
    column_name,
    design_values,
    select_features,
)

MAX_FEATURES = 40
# About 20 results of each number per input; fewer gives unstable models
# (van der Ploeg et al. 2014, doi 10.1186/1471-2288-14-137).
ROWS_PER_INPUT = 200
PCA_COLUMNS = 100
_BINS = 8


def mutual_information(values: np.ndarray, numbers: np.ndarray) -> np.ndarray:
    """Information each column gives about the next number, in nats, after up to 8 equal bins.

    A column with more bins looks informative by luck alone, so the expected
    amount of luck is subtracted.
    """
    rows = len(values)
    groups = np.eye(NUMBERS, dtype=np.float32)[numbers]
    edges = np.quantile(values, np.arange(1, _BINS) / _BINS, axis=0)
    bins = np.zeros(values.shape, dtype=np.int8)
    for edge in edges:
        bins += values > edge  # equal values always share a bin
    total = np.zeros(values.shape[1])
    used = np.zeros(values.shape[1])
    classes = groups.sum(axis=0) / rows
    for code in range(_BINS):
        inside = (bins == code).astype(np.float32)
        joint = (groups.T @ inside) / rows
        share = joint.sum(axis=0)
        used += share > 0
        expected = classes[:, None] * share
        ratio = np.divide(joint, expected, out=np.ones_like(joint), where=joint > 0)
        total += (joint * np.log(ratio)).sum(axis=0)
    luck = (used - 1) * ((classes > 0).sum() - 1) / (2 * rows)
    return total - luck


def model_importance(seed: int, threads: int) -> Callable[[np.ndarray, np.ndarray], np.ndarray]:
    """Importance in a forest of shallow random trees; also notices joint effects."""

    def rank(values: np.ndarray, numbers: np.ndarray) -> np.ndarray:
        from sklearn.ensemble import ExtraTreesClassifier

        forest = ExtraTreesClassifier(
            100,
            max_depth=4,
            min_samples_leaf=max(20, len(values) // 50),
            random_state=seed,
            n_jobs=threads,
        )
        return forest.fit(values, numbers).feature_importances_

    return rank


def _components(values: np.ndarray, count: int) -> tuple[np.ndarray, np.ndarray]:
    """Main directions of standardised columns, each scaled to unit variance."""
    _, singular, rows = np.linalg.svd(values, full_matrices=False)
    keep = min(count, int((singular > singular[0] * 1e-6).sum()))
    directions = rows[:keep]
    largest = np.abs(directions).argmax(axis=1)
    directions = directions * np.sign(directions[np.arange(keep), largest])[:, None]
    return directions, singular[:keep] / np.sqrt(len(values))


def _recursive_elimination(
    values: np.ndarray, numbers: np.ndarray, count: int, rank: Callable, stop: Callable
) -> list[int]:
    """Refit the ranking after each drop so redundant columns can lose their influence."""
    keep = np.arange(values.shape[1])
    while len(keep) > count:
        stop()
        strengths = rank(values[:, keep], numbers)
        remaining = max(count, int(len(keep) * 0.7))
        keep = keep[np.argsort(-strengths, kind="stable")[:remaining]]
    return keep.tolist()


def prepare(
    rows: Rounds,
    settings: dict,
    level: int,
    *,
    seed: int,
    threads: int,
    cache: dict,
    stop: Callable = lambda: None,
) -> tuple[dict, np.ndarray]:
    """The model's inputs for its training rows, and how to repeat them for any later round."""
    method, count = settings["selection"], settings["features"]
    count = max(1, min(count, MAX_FEATURES, len(rows) // ROWS_PER_INPUT))
    reduce = method == "components"
    limit = min(PCA_COLUMNS, len(rows) // 2) if reduce else MAX_FEATURES
    records = rows.records
    key = (records[0].period_id, records[-1].period_id, len(rows), level, method)
    if key not in cache:
        rank = {
            "mutual_information": mutual_information,
            "importance": model_importance(seed, threads),
        }.get(method)
        cache[key] = select_features(
            rows.inputs.features, rows.outcomes.numbers, level, limit, rank=rank
        )
    columns, selection = cache[key]
    if method == "rfe" and len(columns) > count:
        rfe_key = (*key, count)
        if rfe_key not in cache:
            candidates = design_values(rows.inputs.features, columns)
            cache[rfe_key] = _recursive_elimination(
                candidates, rows.outcomes.numbers, count, model_importance(seed, threads), stop
            )
        columns = [columns[index] for index in cache[rfe_key]]
    elif not reduce:
        columns = columns[:count]
    values = design_values(rows.inputs.features, columns)
    mean, scale = values.mean(axis=0), values.std(axis=0)
    values = (values - mean) / scale
    state = {
        "level": level,
        "columns": [list(column) for column in columns],
        "names": [column_name(column) for column in columns],
        "mean": mean.tolist(),
        "scale": scale.tolist(),
        "selection": {**selection, "method": method},
    }
    if reduce and columns:
        directions, spread = _components(values, count)
        state["components"] = (directions / spread[:, None]).T.tolist()
        values = values @ np.array(state["components"])
    return state, values


def transform(state: dict, features: np.ndarray) -> np.ndarray:
    columns = [tuple(column) for column in state["columns"]]
    values = (design_values(features, columns) - state["mean"]) / state["scale"]
    return values @ np.array(state["components"]) if "components" in state else values

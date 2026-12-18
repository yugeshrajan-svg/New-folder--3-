"""Markov, Bayesian, autocorrelation, entropy and drift calculations.

These describe the recorded sample. No function here forecasts a round, and
sparse or unseen cases are reported as such instead of being filled in.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping
from itertools import product

import numpy as np

from .pattern_sequences import Encoded

MIN_GROUP = 20
MIN_ORDER_TARGETS = 20
# Usual rule of thumb: about five expected observations per possible next label.
SUPPORT_PER_LABEL = 5
_MAX_SPLITS = 200


def markov_chain(segments: tuple, field: str, labels: tuple, order: int) -> dict:
    """Transition counts and shares given the previous ``order`` labels of the same segment."""
    if order not in (1, 2):
        raise ValueError("Markov order must be 1 or 2")
    counts: dict[tuple, Counter] = {}
    for segment in segments:
        values = [getattr(row, field) for row in segment]
        for index in range(order, len(values)):
            counts.setdefault(tuple(values[index - order : index]), Counter())[values[index]] += 1
    minimum = SUPPORT_PER_LABEL * len(labels)
    rows = []
    for context in product(labels, repeat=order):
        observed = counts.get(context, Counter())
        support = sum(observed.values())
        rows.append(
            {
                "context": list(context),
                "support": support,
                "support_label": "unseen"
                if not support
                else "low support"
                if support < minimum
                else "supported",
                "counts": {str(label): observed[label] for label in labels},
                "proportions": {
                    str(label): observed[label] / support if support else None for label in labels
                },
            }
        )
    return {
        "order": order,
        "labels": [str(label) for label in labels],
        "transitions": sum(row["support"] for row in rows),
        "contexts_possible": len(rows),
        "contexts_observed": sum(row["support"] > 0 for row in rows),
        "minimum_support": minimum,
        "rows": rows,
    }


def _log_marginal(counts: Mapping, size: int) -> float:
    """Dirichlet(1)-multinomial probability of one ordered sequence of labels."""
    total = sum(counts.values())
    return (
        math.lgamma(size)
        - math.lgamma(size + total)
        + sum(math.lgamma(1 + count) for count in counts.values())
    )


def markov_order_evidence(
    segments: tuple, field: str, labels: tuple, *, minimum_targets: int = MIN_ORDER_TARGETS
) -> dict:
    """Compare memory lengths 0, 1 and 2 on identical targets.

    Every context starts from the overall label shares with a weight of one
    observation per label. Starting each context from equal shares instead
    would favour long memory on pure noise: hundreds of nearly empty contexts
    would pass as a uniform model without ever paying for their complexity.
    """
    contexts: list[dict[tuple, Counter]] = [{}, {}, {}]
    for segment in segments:
        values = [getattr(row, field) for row in segment]
        for index in range(2, len(values)):
            for order in range(3):
                key = tuple(values[index - order : index])
                contexts[order].setdefault(key, Counter())[values[index]] += 1
    overall = contexts[0].get((), Counter())
    targets = sum(overall.values())
    if targets < minimum_targets:
        return {
            "status": "not_enough_data",
            "targets": targets,
            "preferred_order": None,
            "evidence": None,
            "orders": [],
        }
    size = len(labels)
    shares = {label: (overall[label] + 1) / (targets + size) for label in labels}
    logs = [sum(count * math.log(shares[label]) for label, count in overall.items())]
    for table in contexts[1:]:
        logs.append(
            sum(
                math.lgamma(size)
                - math.lgamma(size + sum(counter.values()))
                + sum(
                    math.lgamma(size * shares[label] + count) - math.lgamma(size * shares[label])
                    for label, count in counter.items()
                )
                for counter in table.values()
            )
        )
    top = max(logs)
    weights = [math.exp(value - top) for value in logs]
    return {
        "status": "performed",
        "targets": targets,
        # Equal evidence goes to the shorter memory.
        "preferred_order": next(i for i, value in enumerate(logs) if top - value < 1e-9),
        "evidence": _memory_evidence(logs),
        "orders": [
            {
                "order": order,
                "log_marginal_likelihood": logs[order],
                "posterior_probability": weights[order] / sum(weights),
            }
            for order in range(3)
        ],
    }


def _strength(log_factor: float) -> str | None:
    """Conventional 3 / 10 thresholds for reading a Bayes factor; None means inconclusive."""
    if log_factor < math.log(3):
        return None
    return "moderate" if log_factor < math.log(10) else "strong"


def _evidence(log_factor: float) -> str:
    strength = _strength(abs(log_factor))
    if strength is None:
        return "inconclusive"
    return f"{strength} evidence {'for' if log_factor > 0 else 'against'} the reference"


def _memory_evidence(logs: list[float]) -> str:
    memory = max(logs[1:])
    if memory > logs[0]:
        strength = _strength(memory - logs[0])
        order = 1 if logs[1] >= memory - 1e-9 else 2
        noun = "result matters" if order == 1 else "two results matter"
        return f"{strength} evidence that the last {noun}" if strength else "inconclusive"
    strength = _strength(logs[0] - memory)
    return f"{strength} evidence for no memory" if strength else "inconclusive"


def bayesian_labels(counts: Mapping, labels: tuple, reference: Mapping | None) -> dict:
    """Posterior label shares under a flat Dirichlet(1) prior."""
    from scipy.stats import beta

    observed = {label: counts.get(label, 0) for label in labels}
    total = sum(observed.values())
    concentration = total + len(labels)
    rows = {}
    for label in labels:
        a = observed[label] + 1
        posterior = beta(a, concentration - a)
        share = reference[str(label)] if reference else None
        rows[str(label)] = {
            "count": observed[label],
            "posterior_mean": a / concentration,
            "interval_95": [float(posterior.ppf(0.025)), float(posterior.ppf(0.975))],
            "reference": share,
            "probability_above_reference": float(posterior.sf(share))
            if share is not None
            else None,
        }
    result = {
        "status": "performed" if total else "not_enough_data",
        "sample_size": total,
        "prior": "Dirichlet with weight 1 on every label",
        "labels": rows,
        "bayes_factor_for_reference": None,
        "evidence": None,
    }
    if total and reference:
        log_factor = sum(
            count * math.log(reference[str(label)]) for label, count in observed.items()
        ) - _log_marginal(observed, len(labels))
        # Bounded so that overwhelming evidence remains valid JSON.
        result["bayes_factor_for_reference"] = math.exp(max(-700.0, min(700.0, log_factor)))
        result["evidence"] = _evidence(log_factor)
    return result


def lag_association(
    batch: np.ndarray, data: Encoded, label_count: int, max_lag: int, *, nominal: bool
) -> tuple[np.ndarray, np.ndarray]:
    """Return ``(batch, lags)`` association and the number of same-segment pairs per lag.

    Ordered fields use autocorrelation. Nominal fields (colour) have no
    meaningful order, so they use agreement beyond chance: 1 means always the
    same label that many rounds later, 0 means no more often than expected.
    """
    values = np.zeros((batch.shape[0], max_lag))
    pairs = np.zeros(max_lag, dtype=np.int64)
    if not batch.shape[1]:
        return values, pairs
    if nominal:
        shares = np.bincount(batch[0], minlength=label_count) / batch.shape[1]
        expected = float((shares**2).sum())
        scale = 1 - expected
    else:
        centred = batch - batch[0].mean()
        scale = float((centred[0] ** 2).mean())
    for lag in range(1, max_lag + 1):
        mask = data.same_segment(lag)
        pairs[lag - 1] = mask.sum()
        if not pairs[lag - 1] or scale <= 1e-12:
            continue
        if nominal:
            agreement = ((batch[:, lag:] == batch[:, :-lag]) & mask).sum(axis=1) / pairs[lag - 1]
            values[:, lag - 1] = (agreement - expected) / scale
        else:
            products = np.where(mask, centred[:, lag:] * centred[:, :-lag], 0.0)
            values[:, lag - 1] = products.sum(axis=1) / pairs[lag - 1] / scale
    return values, pairs


def _xlogx(counts: np.ndarray) -> np.ndarray:
    counts = counts.astype(float)
    return counts * np.log(np.where(counts > 0, counts, 1.0))


def dependence_g(batch: np.ndarray, data: Encoded, label_count: int, order: int) -> np.ndarray:
    """Likelihood-ratio statistic: do the previous ``order`` labels inform the next one?"""
    rows = batch.shape[0]
    mask = data.same_segment(order)
    total = int(mask.sum())
    if not total:
        return np.zeros(rows)
    context = np.zeros((rows, total), dtype=np.int64)
    for offset in range(order):
        cell = batch[:, offset : batch.shape[1] - order + offset][:, mask]
        context = context * label_count + cell
    following = batch[:, order:][:, mask]
    cells = label_count ** (order + 1)
    flat = (np.arange(rows)[:, None] * cells + context * label_count + following).ravel()
    table = np.bincount(flat, minlength=rows * cells).reshape(rows, -1, label_count)
    statistic = 2 * (
        _xlogx(table).sum(axis=(1, 2))
        - _xlogx(table.sum(axis=2)).sum(axis=1)
        - _xlogx(table.sum(axis=1)).sum(axis=1)
        + total * math.log(total)
    )
    return np.maximum(statistic, 0.0)


def entropy_summary(data: Encoded, labels: tuple, reference: Mapping | None) -> dict:
    """Shannon entropy of the labels, and what remains after seeing the previous label."""
    total = len(data.codes)
    result = {
        "records": total,
        "entropy_bits": None,
        "bias_corrected_bits": None,
        "maximum_bits": math.log2(len(labels)),
        "reference_entropy_bits": -sum(p * math.log2(p) for p in reference.values() if p)
        if reference
        else None,
        "transitions": int(data.same_segment(1).sum()),
        "next_label_entropy_bits": None,
        "conditional_entropy_bits": None,
    }
    if not total:
        return result

    def entropy(counts: np.ndarray) -> float:
        size = counts.sum()
        return max(0.0, float((math.log(size) - _xlogx(counts).sum() / size) / math.log(2)))

    counts = np.bincount(data.codes, minlength=len(labels))
    result["entropy_bits"] = entropy(counts)
    # Miller-Madow: plug-in entropy is biased low in small samples.
    correction = (int((counts > 0).sum()) - 1) / (2 * total * math.log(2))
    result["bias_corrected_bits"] = min(result["entropy_bits"] + correction, result["maximum_bits"])
    if result["transitions"]:
        following = data.codes[1:][data.same_segment(1)]
        marginal = entropy(np.bincount(following, minlength=len(labels)))
        g = float(dependence_g(data.codes[None, :], data, len(labels), 1)[0])
        result["next_label_entropy_bits"] = marginal
        result["conditional_entropy_bits"] = max(
            0.0, marginal - g / (2 * result["transitions"] * math.log(2))
        )
    return result


def _two_sample_g(first: np.ndarray, second: np.ndarray) -> np.ndarray:
    """Homogeneity statistic over the last axis of two count arrays."""
    a, b = first.sum(axis=-1), second.sum(axis=-1)
    return np.maximum(
        2
        * (
            _xlogx(first).sum(axis=-1)
            + _xlogx(second).sum(axis=-1)
            - _xlogx(a)
            - _xlogx(b)
            - _xlogx(first + second).sum(axis=-1)
            + _xlogx(a + b)
        ),
        0.0,
    )


def _label_counts(batch: np.ndarray, label_count: int) -> np.ndarray:
    rows = batch.shape[0]
    flat = (np.arange(rows)[:, None] * label_count + batch).ravel()
    return np.bincount(flat, minlength=rows * label_count).reshape(rows, label_count)


def recent_window_g(
    batch: np.ndarray, label_count: int, window: int
) -> tuple[np.ndarray, np.ndarray]:
    """Latest window against everything earlier: statistic and share difference (0 to 1)."""
    split = batch.shape[1] - window
    earlier = _label_counts(batch[:, :split], label_count)
    recent = _label_counts(batch[:, split:], label_count)
    distance = np.abs(earlier / split - recent / window).sum(axis=1) / 2
    return _two_sample_g(earlier, recent), distance


def change_point_scan(batch: np.ndarray, label_count: int) -> tuple[np.ndarray, np.ndarray]:
    """Strongest before/after difference over all splits leaving MIN_GROUP on each side.

    Long histories are scanned at up to 200 evenly spaced splits. Returns NaN
    when the history is too short to split.
    """
    rows, total = batch.shape
    if total < 2 * MIN_GROUP:
        return np.full(rows, math.nan), np.zeros(rows, dtype=np.int64)
    candidates = total - 2 * MIN_GROUP + 1
    splits = np.unique(
        np.linspace(MIN_GROUP, total - MIN_GROUP, min(candidates, _MAX_SPLITS)).astype(np.int64)
    )
    starts = np.concatenate(([0], splits))
    blocks = np.stack(
        [
            np.add.reduceat(batch == code, starts, axis=1, dtype=np.int64)
            for code in range(label_count)
        ],
        axis=-1,
    )
    cumulative = blocks.cumsum(axis=1)
    before = cumulative[:, :-1]
    statistic = _two_sample_g(before, cumulative[:, -1:] - before)
    best = statistic.argmax(axis=1)
    return statistic[np.arange(rows), best], splits[best]

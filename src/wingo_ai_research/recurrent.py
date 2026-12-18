"""Small GRU and LSTM networks in plain NumPy.

Histories here are short and the networks tiny, so a deep-learning framework
would add several hundred megabytes for no gain. PyTorch also stops responding
when it shares a process with XGBoost or LightGBM on macOS. The cell equations
are PyTorch's, so weights can be compared with it one to one.
"""

from __future__ import annotations

from collections.abc import Callable

import numpy as np

CELLS = {"gru": 3, "lstm": 4}  # gates and candidate, each with its own weights
Weights = dict[str, np.ndarray]


def _sigmoid(values: np.ndarray) -> np.ndarray:
    return 1 / (1 + np.exp(-values))


def start_weights(cell: str, inputs: int, hidden: int, outputs: int, seed: int) -> Weights:
    rng = np.random.default_rng(seed)
    parts = CELLS[cell]
    recurrent = [np.linalg.qr(rng.normal(size=(hidden, hidden)))[0] for _ in range(parts)]
    weights = {
        "input": rng.normal(scale=1 / np.sqrt(inputs), size=(parts * hidden, inputs)),
        "recurrent": np.concatenate(recurrent),
        "bias": np.zeros(parts * hidden),
        "output": np.zeros((outputs, hidden)),
        "output_bias": np.zeros(outputs),
    }
    if cell == "lstm":
        weights["bias"][hidden : 2 * hidden] = 1.0  # remember by default
    return weights


def _forward(cell: str, weights: Weights, steps: np.ndarray) -> tuple[np.ndarray, list]:
    """Last hidden state for ``steps`` of shape (rows, time, inputs), plus what backward needs."""
    rows, time, _ = steps.shape
    hidden = weights["output"].shape[1]
    state, memory = np.zeros((rows, hidden)), np.zeros((rows, hidden))
    tape = []
    for index in range(time):
        driven = steps[:, index] @ weights["input"].T + weights["bias"]
        if cell == "gru":
            looped = state @ weights["recurrent"].T
            gates = _sigmoid(driven[:, : 2 * hidden] + looped[:, : 2 * hidden])
            reset, update = gates[:, :hidden], gates[:, hidden:]
            candidate = np.tanh(driven[:, 2 * hidden :] + reset * looped[:, 2 * hidden :])
            tape.append((state, reset, update, candidate, looped[:, 2 * hidden :]))
            state = (1 - update) * candidate + update * state
        else:
            total = driven + state @ weights["recurrent"].T
            enter, forget, candidate, leave = np.split(total, 4, axis=1)
            enter, forget, leave = _sigmoid(enter), _sigmoid(forget), _sigmoid(leave)
            candidate = np.tanh(candidate)
            before, memory = memory, forget * memory + enter * candidate
            tape.append((state, before, memory, enter, forget, candidate, leave))
            state = leave * np.tanh(memory)
    return state, tape


def predict(cell: str, weights: Weights, steps: np.ndarray) -> np.ndarray:
    scores = _forward(cell, weights, steps)[0] @ weights["output"].T + weights["output_bias"]
    scores = np.exp(scores - scores.max(axis=1, keepdims=True))
    return scores / scores.sum(axis=1, keepdims=True)


def loss_and_gradient(
    cell: str, weights: Weights, steps: np.ndarray, target: np.ndarray, decay: float
) -> tuple[float, Weights]:
    """Average log loss plus ``decay``/2 times the squared weights, with exact gradients."""
    rows, time, _ = steps.shape
    hidden = weights["output"].shape[1]
    state, tape = _forward(cell, weights, steps)
    scores = state @ weights["output"].T + weights["output_bias"]
    scores -= scores.max(axis=1, keepdims=True)
    log_total = np.log(np.exp(scores).sum(axis=1, keepdims=True))
    loss = -(target * (scores - log_total)).sum() / rows
    error = (np.exp(scores - log_total) - target) / rows
    gradient = {name: np.zeros_like(value) for name, value in weights.items()}
    gradient["output"] = error.T @ state
    gradient["output_bias"] = error.sum(axis=0)
    back, back_memory = error @ weights["output"], np.zeros((rows, hidden))
    for index in range(time - 1, -1, -1):
        if cell == "gru":
            before, reset, update, candidate, looped = tape[index]
            inner = back * (1 - update) * (1 - candidate**2)
            delta = np.concatenate(
                [
                    inner * looped * reset * (1 - reset),
                    back * (before - candidate) * update * (1 - update),
                    inner,
                ],
                axis=1,
            )
            through = np.concatenate([delta[:, : 2 * hidden], inner * reset], axis=1)
            carried = back * update
        else:
            before, old, memory, enter, forget, candidate, leave = tape[index]
            squashed = np.tanh(memory)
            back_memory = back_memory + back * leave * (1 - squashed**2)
            delta = np.concatenate(
                [
                    back_memory * candidate * enter * (1 - enter),
                    back_memory * old * forget * (1 - forget),
                    back_memory * enter * (1 - candidate**2),
                    back * squashed * leave * (1 - leave),
                ],
                axis=1,
            )
            through, carried = delta, 0.0
            back_memory = back_memory * forget
        gradient["input"] += delta.T @ steps[:, index]
        gradient["recurrent"] += through.T @ before
        gradient["bias"] += delta.sum(axis=0)
        back = through @ weights["recurrent"] + carried
    for name in ("input", "recurrent", "output"):
        loss += decay / 2 * float((weights[name] ** 2).sum())
        gradient[name] += decay * weights[name]
    return float(loss), gradient


def train(
    cell: str,
    steps: np.ndarray,
    target: np.ndarray,
    *,
    hidden: int,
    epochs: int,
    decay: float,
    seed: int,
    stop: Callable[[], None] = lambda: None,
    rate: float = 0.01,
    batch: int = 128,
) -> Weights:
    """Adam on shuffled batches; gradients are clipped. ``stop`` may raise between epochs."""
    weights = start_weights(cell, steps.shape[2], hidden, target.shape[1], seed)
    rng = np.random.default_rng(seed)
    first = {name: np.zeros_like(value) for name, value in weights.items()}
    second = {name: np.zeros_like(value) for name, value in weights.items()}
    count = 0
    for _ in range(epochs):
        stop()
        order = rng.permutation(len(steps))
        for start in range(0, len(order), batch):
            part = order[start : start + batch]
            _, gradient = loss_and_gradient(cell, weights, steps[part], target[part], decay)
            norm = np.sqrt(sum(float((value**2).sum()) for value in gradient.values()))
            clip = min(1.0, 1.0 / max(norm, 1e-12))
            count += 1
            for name, value in gradient.items():
                value = value * clip
                first[name] = 0.9 * first[name] + 0.1 * value
                second[name] = 0.999 * second[name] + 0.001 * value**2
                step = first[name] / (1 - 0.9**count)
                size = np.sqrt(second[name] / (1 - 0.999**count)) + 1e-8
                weights[name] = weights[name] - rate * step / size
    return weights

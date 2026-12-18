"""Tune advanced models and build ensembles, always scoring on rounds later than the training data.

Every number here comes from the training part of the history. The independent
test rounds of a cycle are never passed to this module.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, replace
from itertools import product

import numpy as np

from .advanced_models import (
    COMPUTE,
    Compute,
    compute,
    online_settings,
    pack,
    sharpen,
    stacked_chances,
    unpack,
    weighted_chances,
)
from .learning_models import (
    EQUAL_CHANCES,
    FAMILIES,
    NUMBERS,
    Interrupted,
    Model,
    Rounds,
    Tuned,
    finished_model,
    fit_model,
    log_losses,
    simplest_within_error,
    stable_shares,
    time_folds,
)
from .model_registry import NEUTRAL, STACKING, WEIGHTED, AdvancedFamily, Space, installed
from .pattern_models import change_point_scan

MAX_MEMBERS = 5
OVERFIT_SIGNIFICANCE = 0.01
DRIFT_SIGNIFICANCE = 0.01
_CHANCE_LOSS = float(np.log(NUMBERS))
_WARM_UP = 4
_REORDERINGS = 499


@dataclass(frozen=True, slots=True)
class Budget:
    """How hard to search. Time is checked between fits, so a running fit always ends."""

    trials: int = 15
    seconds: float = 60.0


@contextmanager
def using(machine: Compute):
    token = COMPUTE.set(machine)
    try:
        try:
            from threadpoolctl import threadpool_limits
        except ImportError:
            limit = nullcontext()
        else:
            limit = threadpool_limits(limits=machine.threads)
        with limit:
            yield
    finally:
        COMPUTE.reset(token)


# --- probability calibration -------------------------------------------------------------


def calibration_exponent(probabilities: np.ndarray, numbers: np.ndarray) -> float:
    """The one value that makes these forecasts fit best; 0 turns them into equal chances."""
    from scipy.optimize import minimize_scalar

    logs = np.log(np.maximum(probabilities, 1e-12))
    if np.ptp(logs, axis=1).max() < 1e-9:
        return 1.0

    def loss(exponent: float) -> float:
        return float(log_losses(sharpen(np.exp(logs), exponent), numbers).mean())

    return round(float(minimize_scalar(loss, bounds=(0.0, 2.0), method="bounded").x), 4)


# --- search ------------------------------------------------------------------------------


def _flexibility(space: Space, settings: dict) -> float:
    """0 for the simplest choice in every dimension, 1 for the most flexible."""
    sizes = [
        choices.index(settings[name]) / (len(choices) - 1)
        for name, choices in space.items()
        if name not in NEUTRAL and len(choices) > 1
    ]
    return sum(sizes) / len(sizes) if sizes else 0.0


class _Search:
    """Optuna over a bounded discrete space, with a seeded fallback."""

    def __init__(self, space: Space, seed: int, history: list[dict]):
        self.space = {name: tuple(dict.fromkeys(choices)) for name, choices in space.items()}
        self.seen = {tuple(row["settings"][name] for name in self.space) for row in history}
        base = tuple(values[0] for values in self.space.values())
        self.warmup = [base]
        for parameter in ("window", "calibration", "balance", "selection"):
            if parameter in self.space and len(self.space[parameter]) > 1:
                index = tuple(self.space).index(parameter)
                self.warmup.append(base[:index] + (self.space[parameter][1],) + base[index + 1 :])
        self.rng = np.random.default_rng(seed + len(history))
        self.study = self.trial = None
        self.method = "random search (seeded)"
        if installed("optuna"):
            import optuna

            optuna.logging.set_verbosity(optuna.logging.ERROR)
            self.optuna, self.method = optuna, f"Optuna {optuna.__version__}"
            self.study = optuna.create_study(
                sampler=optuna.samplers.TPESampler(
                    seed=seed + len(history), n_startup_trials=_WARM_UP
                ),
                pruner=optuna.pruners.MedianPruner(n_startup_trials=_WARM_UP),
            )
            self.distributions = {
                name: optuna.distributions.CategoricalDistribution(tuple(range(len(choices))))
                if name in NEUTRAL
                else optuna.distributions.IntDistribution(0, len(choices) - 1)
                for name, choices in self.space.items()
            }
            for row in history:
                self.study.add_trial(
                    optuna.trial.create_trial(
                        params={
                            name: self.space[name].index(value)
                            for name, value in row["settings"].items()
                        },
                        distributions=self.distributions,
                        state=getattr(optuna.trial.TrialState, row["status"].upper()),
                        value=row["log_loss"],
                        intermediate_values=dict(enumerate(row["fold_log_losses"])),
                    )
                )

    def ask(self) -> dict | None:
        if len(self.seen) >= np.prod([len(values) for values in self.space.values()]):
            return None
        warm = next((values for values in self.warmup if values not in self.seen), None)
        if self.study is None:
            if warm:
                values = warm
            else:
                for _ in range(8):
                    values = tuple(
                        choices[int(self.rng.integers(len(choices)))]
                        for choices in self.space.values()
                    )
                    if values not in self.seen:
                        break
                else:
                    values = self._first_remaining()
        else:
            for attempt in range(9):
                forced = warm or (self._first_remaining() if attempt == 8 else None)
                if forced is not None:
                    self.study.enqueue_trial(
                        {
                            name: choices.index(value)
                            for (name, choices), value in zip(
                                self.space.items(), forced, strict=True
                            )
                        }
                    )
                self.trial = self.study.ask(self.distributions)
                values = tuple(self.space[name][self.trial.params[name]] for name in self.space)
                if values not in self.seen:
                    break
                self.study.tell(self.trial, state=self.optuna.trial.TrialState.FAIL)
        self.seen.add(values)
        return dict(zip(self.space, values, strict=True))

    def _first_remaining(self) -> tuple:
        return next(values for values in product(*self.space.values()) if values not in self.seen)

    def hopeless(self, loss: float, step: int) -> bool:
        if self.trial is None:
            return False
        self.trial.report(loss, step)
        return self.trial.should_prune()

    def tell(self, status: str, loss: float | None) -> None:
        if self.trial is not None:
            state = getattr(self.optuna.trial.TrialState, status.upper())
            self.study.tell(self.trial, loss, state=state)


class _Pruned(Exception):
    pass


@dataclass(slots=True)
class Trials:
    history: list[dict]
    save: Callable[[dict], None]


def _optimize(name, title, space, budget, outcomes, evaluate, *, report, trials):
    """Log and checkpoint each finished attempt, including pruning and failures."""
    history = list(trials.history) if trials else []
    machine = compute()
    search = _Search(space, machine.seed, history)
    elapsed = sum(row["seconds"] for row in history)
    first_error = None
    for number in range(len(history) + 1, budget.trials + 1):
        machine.stop()
        if history and elapsed >= budget.seconds:
            break
        settings = search.ask()
        if settings is None:
            break
        report(f"{title}: trial {number} of up to {budget.trials}")
        machine.stop()
        started, cpu = time.monotonic(), time.process_time()
        folds = []
        row = {
            "number": number,
            "settings": settings,
            "search": search.method,
            "status": "complete",
            "log_loss": None,
            "brier": None,
            "checkpoint": None,
            "fold_log_losses": folds,
        }

        deadline = started + max(budget.seconds - elapsed, 0) if history else None

        def fold(loss: float, *, more: bool, folds=folds, deadline=deadline) -> None:
            machine.stop()
            folds.append(loss)
            prune = search.hopeless(loss, len(folds) - 1)
            timed_out = deadline is not None and time.monotonic() >= deadline
            if more and timed_out:
                raise _Pruned("The per-model time budget expired between validation folds.")
            if more and prune:
                raise _Pruned("Optuna pruned the trial after a chronological validation fold.")

        try:
            probabilities, extra = evaluate(settings, fold)
            if not np.isfinite(probabilities).all():
                raise ValueError("The trial produced non-finite probabilities.")
            losses = log_losses(probabilities, outcomes)
            row["log_loss"] = float(losses.mean())
            row["macro_log_loss"] = float(
                np.mean([losses[outcomes == label].mean() for label in np.unique(outcomes)])
            )
            row["brier"] = float(((probabilities - np.eye(NUMBERS)[outcomes]) ** 2).sum(1).mean())
            row.update(extra)
            row["checkpoint"] = pack(np.asarray(probabilities, dtype="<f8"))
        except _Pruned as exc:
            row.update(status="pruned", reason=str(exc))
        except Interrupted:
            raise
        except Exception as exc:
            row.update(status="fail", reason=f"{type(exc).__name__}: {exc}")
            first_error = first_error or exc
        row["seconds"] = time.monotonic() - started
        row["cpu_seconds"] = time.process_time() - cpu
        search.tell(row["status"], row["log_loss"])
        if trials:
            trials.save(row)
        history.append(row)
        elapsed += row["seconds"]

    complete = [row for row in history if row["status"] == "complete"]
    if not complete:
        if first_error:
            raise first_error
        raise ValueError(
            next(
                (row["reason"] for row in history if "reason" in row),
                f"No completed trials for {title}.",
            )
        )
    ranked = sorted(
        [row for row in complete if not row.get("overfitted")] or complete,
        key=lambda row: _flexibility(search.space, row["settings"]),
    )
    # A family that overfits at every setting remains in the experiment history.
    ranked = ranked or complete
    probabilities = [unpack(row["checkpoint"]) for row in ranked]
    losses = [log_losses(chances, outcomes) for chances in probabilities]
    selected = simplest_within_error(losses)
    best = ranked[selected]
    summaries = tuple(
        {
            **{key: value for key, value in row.items() if key != "checkpoint"},
            "selected": row is best,
        }
        for row in [*ranked, *(row for row in history if row not in ranked)]
    )
    return Tuned(
        name,
        best["settings"],
        losses[selected],
        summaries,
        best.get("stable_features", {}),
        probabilities[selected],
        best.get("calibration_strength", 1.0),
        best.get("overfitted", False),
    )


def overfit_check(training_losses: np.ndarray, later_losses: np.ndarray) -> dict:
    """Overfitted: better than equal chances on its own data, clearly worse on later rounds."""
    from scipy.stats import t

    excess = later_losses - _CHANCE_LOSS
    spread = excess.std(ddof=1) / np.sqrt(len(excess))
    p_value = float(t.sf(excess.mean() / spread, len(excess) - 1)) if spread > 1e-12 else 1.0
    gain = float(_CHANCE_LOSS - training_losses.mean())
    return {
        "training_gain": gain,
        "later_gain": float(-excess.mean()),
        "p_value": p_value,
        "overfitted": bool(gain > 0 and p_value <= OVERFIT_SIGNIFICANCE),
        "possible_underfitting": bool(gain <= 0.01 and -excess.mean() <= 0.01),
    }


def apply_calibration(probabilities: np.ndarray, method: str, strength: float) -> np.ndarray:
    if method == "temperature":
        return sharpen(probabilities, strength)
    if method == "shrinkage":
        return strength * probabilities + (1 - strength) / NUMBERS
    return probabilities


def _calibration_fit(probabilities: np.ndarray, numbers: np.ndarray, method: str) -> float:
    if method == "temperature":
        return calibration_exponent(probabilities, numbers)
    if method == "shrinkage":
        from scipy.optimize import minimize_scalar

        def loss(strength: float) -> float:
            return float(
                log_losses(apply_calibration(probabilities, method, strength), numbers).mean()
            )

        return float(minimize_scalar(loss, bounds=(0, 1), method="bounded").x)
    return 1.0


def _tune_single(name, title, fit, predict, rounds, level, space, budget, folds, report, trials):
    folds = folds if folds is not None else time_folds(rounds, level)
    numbers = [rounds.outcomes.numbers[block] for _, block in folds]
    outcomes = np.concatenate(numbers)

    def evaluate(settings, score_fold):
        parts, forecasts, names, in_sample = [], [], [], []
        method = settings.get("calibration", "raw")
        for step, (earlier, block) in enumerate(folds):
            part = rounds.take(earlier)
            state = fit(part, settings)
            raw = predict(state, rounds.inputs.take(block))
            strength = (
                _calibration_fit(np.concatenate(parts), np.concatenate(numbers[:step]), method)
                if step
                else 1.0
            )
            forecasts.append(apply_calibration(raw, method, strength))
            parts.append(raw)
            names.append(set(state.get("names", ())))
            own = part.take(part.inputs.past_results >= level)
            if settings.get("window"):
                own = own.take(slice(-settings["window"], None))
            in_sample.append(log_losses(predict(state, own.inputs), own.outcomes.numbers))
            loss = log_losses(np.concatenate(forecasts), np.concatenate(numbers[: step + 1]))
            score_fold(float(loss.mean()), more=step + 1 < len(folds))
        probabilities = np.concatenate(forecasts)
        diagnostics = overfit_check(np.concatenate(in_sample), log_losses(probabilities, outcomes))
        return probabilities, {
            **diagnostics,
            "calibration_strength": _calibration_fit(np.concatenate(parts), outcomes, method),
            "stable_features": stable_shares(names),
            "rounds": len(outcomes),
        }

    return _optimize(name, title, space, budget, outcomes, evaluate, report=report, trials=trials)


def tune_statistical(
    name,
    rounds,
    level,
    budget,
    *,
    window=None,
    calibrate=True,
    expand=False,
    simplify=False,
    folds=None,
    report=lambda text: None,
    trials=None,
):
    family = FAMILIES[name]
    space = {
        key: tuple(dict.fromkeys(option[key] for option in family.settings))
        for key in family.settings[0]
    }
    penalty = "penalty" if "penalty" in space else "strength"
    if simplify:
        space[penalty] = (space[penalty][0] * 2, *space[penalty])
    if expand:
        space[penalty] = (*space[penalty], space[penalty][-1] / 2)
    if window and 40 <= window < len(rounds):
        space["window"] = (0, window)
    if calibrate:
        space["calibration"] = ("raw", "temperature", "shrinkage")

    def fit(part, settings):
        return fit_model(name, settings, part, level).state

    return _tune_single(
        name, family.title, fit, family.predict, rounds, level, space, budget, folds, report, trials
    )


def tune_advanced(
    family: AdvancedFamily,
    rounds: Rounds,
    level: int,
    budget: Budget,
    *,
    window: int | None = None,
    feedback: tuple[str, ...] = (),
    folds=None,
    report: Callable[[str], None] = lambda text: None,
    trials: Trials | None = None,
) -> Tuned:
    """Optimize only on folds from the training side of the final test boundary."""
    eligible = int((rounds.inputs.past_results >= level).sum())
    space = family.space(eligible)
    if window and "window" in space and family.minimum_rounds // 2 <= window < eligible:
        space["window"] = (*space["window"], window)
    space["calibration"] = (
        ("temperature", "raw", "shrinkage")
        if "calibration" in feedback
        else ("raw", "temperature", "shrinkage")
    )
    if "selection" in space and {"features", "overfitting"}.intersection(feedback):
        space["features"] = tuple(n for n in space["features"] if n <= 10)
        space["selection"] = tuple(sorted(space["selection"], key=lambda n: n != "rfe"))
    if "balance" in space and "class_imbalance" in feedback:
        space["balance"] = ("tempered", "natural")
    if "underfitting" in feedback:
        for strength in ("penalty", "decay", "strength", "freedom"):
            if strength in space:
                default = space[strength][-1]
                space[strength] = (
                    *space[strength],
                    default * (2 if strength == "freedom" else 0.5),
                )
                break
    return _tune_single(
        family.name,
        family.title,
        lambda part, settings: family.fit(part, settings, level),
        family.predict,
        rounds,
        level,
        space,
        budget,
        folds,
        report,
        trials,
    )


def fit_tuned(
    family: AdvancedFamily,
    tuned: Tuned,
    rounds: Rounds,
    level: int,
    previous: Model | None = None,
) -> Model:
    """Fit the selected parameters and apply only the calibration learned on tuning folds."""
    if family.name in FAMILIES:
        model = fit_model(family.name, tuned.settings, rounds, level)
    else:
        if (
            family.update
            and previous
            and online_settings(previous.state["learning"]) == online_settings(tuned.settings)
        ):
            state = family.update(previous.state, rounds, level)
        else:
            state = family.fit(rounds, tuned.settings, level)
        model = finished_model(family.name, tuned.settings, state, rounds)
    method = tuned.settings.get("calibration")
    return replace(
        model,
        state={
            **model.state,
            "exponent": 1.0,
            "calibration": {"method": method or "temperature", "strength": tuned.exponent},
        },
    )


def validation_forecasts(family, tuned, rounds, level, folds):
    """Refit locked settings on each prefix and forecast a later validation block."""
    probabilities = []
    for prefix, block in folds:
        compute().stop()
        model = fit_tuned(family, tuned, rounds.take(prefix), level)
        probabilities.append(model.predict(rounds.inputs.take(block)))
    return np.concatenate(probabilities)


# --- ensembles ---------------------------------------------------------------------------

_WEIGHTED_SETTINGS = tuple(
    {"rate": rate, "memory": memory} for rate in (0.1, 0.3, 1.0) for memory in (0, 1000, 300)
)
_STACKING_SETTINGS = tuple({"penalty": penalty} for penalty in (3000, 1000, 300, 100))


def adaptive_weights(losses: np.ndarray, settings: dict) -> np.ndarray:
    """Weights from past log losses (members, rounds); recent rounds count more.

    With ``rate`` 1 and unlimited ``memory`` this is Bayesian model averaging.
    """
    memory = settings["memory"]
    age = np.arange(losses.shape[1])[::-1]
    total = (losses * (0.5 ** (age / memory) if memory else 1.0)).sum(axis=1)
    weights = np.exp(-settings["rate"] * (total - total.min()))
    return weights / weights.sum()


def stacking_weights(probabilities: np.ndarray, numbers: np.ndarray, settings: dict) -> np.ndarray:
    """How far to trust each member's log probabilities; a strong penalty favours equal chances."""
    from scipy.optimize import minimize

    logs = np.log(np.maximum(probabilities, 1e-12))
    logs = logs - logs.mean(axis=2, keepdims=True)
    actual = logs[:, np.arange(len(numbers)), numbers]

    def objective(weights: np.ndarray) -> tuple[float, np.ndarray]:
        scores = np.tensordot(weights, logs, axes=1)
        top = scores.max(axis=1, keepdims=True)
        log_total = top + np.log(np.exp(scores - top).sum(axis=1, keepdims=True))
        chances = np.exp(scores - log_total)
        loss = (log_total[:, 0] - weights @ actual).sum()
        gradient = (logs * chances).sum(axis=(1, 2)) - actual.sum(axis=1)
        return (
            loss + settings["penalty"] / 2 * (weights @ weights),
            gradient + settings["penalty"] * weights,
        )

    start = np.zeros(len(logs))
    found = minimize(objective, start, jac=True, method="L-BFGS-B", bounds=[(0.0, 2.0)] * len(logs))
    return found.x


def choose_members(tuned: dict[str, Tuned]) -> list[str]:
    """Equal chances plus the models with the best later-round scores that did not overfit."""
    usable = [name for name, item in tuned.items() if not item.overfitted]
    usable.sort(key=lambda name: tuned[name].losses.mean())
    return [EQUAL_CHANCES, *usable[: MAX_MEMBERS - 1]]


def _diverse_members(tuned: dict[str, Tuned], numbers: np.ndarray) -> tuple[list[str], dict]:
    """Rank forecasts, reject clear underperformers, and avoid near-duplicate forecasts."""
    members, excluded, distances = [EQUAL_CHANCES], {}, {}
    baseline = np.full((len(numbers), NUMBERS), 1 / NUMBERS)
    if not len(numbers):
        return members, {"excluded": {}, "mean_total_variation": {}}
    means = {
        name: float(log_losses(item.probabilities[: len(numbers)], numbers).mean())
        for name, item in tuned.items()
    }
    for name in sorted(tuned, key=means.get):
        item = tuned[name]
        probabilities = item.probabilities[: len(numbers)]
        loss = log_losses(probabilities, numbers)
        excess = loss.mean() - _CHANCE_LOSS
        uncertainty = 1.645 * loss.std(ddof=1) / np.sqrt(len(loss)) if len(loss) > 1 else 0
        distance = {
            peer: float(
                np.abs(
                    probabilities
                    - (
                        baseline
                        if peer == EQUAL_CHANCES
                        else tuned[peer].probabilities[: len(numbers)]
                    )
                )
                .sum(axis=1)
                .mean()
                / 2
            )
            for peer in members
        }
        distances[name] = distance
        if item.overfitted:
            excluded[name] = "Overfit on the earlier tuning folds."
        elif excess > 0.005 + uncertainty:
            excluded[name] = "Validation loss was worse than equal chances."
        elif min(distance.values()) < 0.002:
            excluded[name] = "Forecasts duplicated an existing member."
        elif len(members) >= MAX_MEMBERS:
            excluded[name] = "Outside the ensemble member limit."
        else:
            members.append(name)
    return members, {
        "excluded": excluded,
        "mean_total_variation": distances,
        "validation_log_loss": means,
    }


def _chances(tuned, members, count):
    return np.array(
        [
            np.full((count, NUMBERS), 1 / NUMBERS)
            if name == EQUAL_CHANCES
            else tuned[name].probabilities
            for name in members
        ]
    )


def _ensemble_weights(name, settings, chances, numbers):
    if name == STACKING:
        return stacking_weights(chances, numbers, settings)
    weighting = settings.get("weighting", "soft_voting")
    if weighting == "soft_voting":
        return np.full(len(chances), 1 / len(chances))
    rate, memory = weighting.split("/")
    losses = np.array([log_losses(probs, numbers) for probs in chances])
    return adaptive_weights(losses, {"rate": float(rate), "memory": int(memory)})


def ensemble_configuration(name, tuned, numbers, settings):
    members, diversity = _diverse_members(tuned, numbers)
    weights = _ensemble_weights(name, settings, _chances(tuned, members, len(numbers)), numbers)
    return members, weights, diversity


def tune_ensemble(
    name: str,
    tuned: dict[str, Tuned],
    numbers: np.ndarray,
    sizes: list[int],
    *,
    budget: Budget = Budget(),
    report=lambda text: None,
    trials: Trials | None = None,
):
    """Choose members and weights on earlier validation forecasts, then score the next block."""
    from .model_registry import ADVANCED

    title = ADVANCED[name].title
    edges = np.cumsum([0, *sizes])
    space = (
        {
            "weighting": (
                "soft_voting",
                *(f"{choice['rate']}/{choice['memory']}" for choice in _WEIGHTED_SETTINGS),
            )
        }
        if name == WEIGHTED
        else {"penalty": tuple(cfg["penalty"] for cfg in _STACKING_SETTINGS)}
    )
    combine = weighted_chances if name == WEIGHTED else stacked_chances
    memberships = [_diverse_members(tuned, numbers[:start])[0] for start in edges[:-1]]

    def evaluate(settings, score_fold):
        parts = []
        for index, (start, end) in enumerate(zip(edges[:-1], edges[1:], strict=True)):
            members = memberships[index]
            chances = _chances(tuned, members, len(numbers))
            if not start:
                parts.append(chances[0, start:end])
            else:
                weights = _ensemble_weights(name, settings, chances[:, :start], numbers[:start])
                parts.append(combine({"weights": weights}, chances[:, start:end]))
            loss = log_losses(np.concatenate(parts), numbers[:end])
            score_fold(float(loss.mean()), more=end < len(numbers))
        return np.concatenate(parts), {"members_by_block": memberships, "rounds": len(numbers)}

    found = _optimize(name, title, space, budget, numbers, evaluate, report=report, trials=trials)
    members, weights, _ = ensemble_configuration(name, tuned, numbers, found.settings)
    return found, members, weights


def optimization_folds(rounds: Rounds, level: int, with_ensembles: bool):
    folds = time_folds(rounds, level)
    return (folds[:-2], folds[-2:]) if with_ensembles else (folds, [])


def ensemble_names(training_rounds: int, tuned: dict[str, Tuned]) -> list[str]:
    from .model_registry import ADVANCED

    if len(choose_members(tuned)) < 3:
        return []
    return [
        name for name in (WEIGHTED, STACKING) if training_rounds >= ADVANCED[name].minimum_rounds
    ]


# --- distribution drift ------------------------------------------------------------------


def drift_check(numbers: np.ndarray, *, seed: int = 1729) -> dict:
    """Did the number shares change at any point of the training rounds?

    The strongest before/after difference is compared with random reorderings,
    so looking at many possible change points does not create false alarms.
    """
    statistic, split = change_point_scan(numbers[None, :], NUMBERS)
    if np.isnan(statistic[0]):
        return {"p_value": None, "changed": False, "rounds_since_change": None}
    rng = np.random.default_rng(seed)
    beaten = 0
    for start in range(0, _REORDERINGS, 50):
        batch = np.array([rng.permutation(numbers) for _ in range(min(50, _REORDERINGS - start))])
        beaten += int((change_point_scan(batch, NUMBERS)[0] >= statistic[0] - 1e-9).sum())
    p_value = (1 + beaten) / (_REORDERINGS + 1)
    return {
        "p_value": p_value,
        "changed": p_value <= DRIFT_SIGNIFICANCE,
        "rounds_since_change": int(len(numbers) - split[0]),
    }


def stopping(stop: Callable[[], bool]) -> Callable[[], None]:
    def check() -> None:
        if stop():
            raise Interrupted

    return check

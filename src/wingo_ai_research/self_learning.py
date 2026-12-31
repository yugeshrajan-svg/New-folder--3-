"""Score new rounds, retrain when it is due, and keep a new model only if it proves better.

Everything here is an offline simulation on rounds that are already stored. A
cycle trains on earlier rounds and compares champion and challenger on later
rounds that no earlier decision has used. All state lives in the database, so
an interrupted cycle continues after a restart.
"""

from __future__ import annotations

import hashlib
import math
import sqlite3
import time
import uuid
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field, replace
from functools import partial

import numpy as np

from .adaptive_learning import ALL_MODELS, block_causes, learn_from_errors, review_causes
from .database import HistoryRepository
from .dataset_governance import DEFAULT_DATASET_VERSION, GovernanceStore, assert_not_used_for_tuning
from .domain import ResultRecord
from .error_budget import level as budget_level
from .error_budget import rollback_ratio
from .evaluation import _fingerprint
from .feature_engine import CATALOGUE, CONTEXT_LEVELS, dataset_features
from .feedback_verification import (
    REVIEW_ROUNDS,
    REVIEW_WINDOW,
    audit,
    feature_checks,
    feature_counts,
    learned_through,
    review,
    stored_numbers,
    verified_rows,
)
from .learning_errors import analyze_errors, label_change, result_row
from .learning_metrics import LABELS, TARGETS, Scored, scored, target_scores
from .learning_models import (
    EQUAL_CHANCES,
    FAMILIES,
    MAX_TRAINING_ROUNDS,
    MIN_LEVEL,
    NUMBERS,
    CheckpointError,
    Inputs,
    Interrupted,
    LearningError,
    Model,
    Rounds,
    Tuned,
    build_rounds,
    finished_model,
    fit_model,
    log_losses,
    simplest_within_error,
)
from .learning_store import LearningStore, now
from .model_registry import ADVANCED, WEIGHTED, active_families, registry_status
from .research_sequence import SequenceReport, build_sequence
from .training_jobs import Resources, TrainingFile, tuning_key

MIN_TRAINING = 40
MIN_TEST = 50
MAX_TEST = 1000
NEW_ROUNDS = 100
NEW_SHARE = 0.1
ERROR_ALLOWANCE = 0.05
MIN_GAIN = 0.01
# The fallback must fit later rounds this many times better per alternative: the
# rollback share of the champion's error budget (see error_budget).
ROLLBACK_RATIO = rollback_ratio()
_DRIFT = "number distribution changed"
_DEGRADED = "champion does worse than its own probabilities"
_REVIEWED = "verified review found systematic errors"
_CHAMPION_EVENTS = ("champion_set", "promoted", "rolled_back")


def _never() -> bool:
    return False


@dataclass(frozen=True, slots=True)
class LearningUpdate:
    status: str  # Includes worker states such as "paused" and "limited".
    message: str
    causes: tuple[str, ...] = ()
    scored_predictions: int = 0
    rounds_needed: int = 0
    run_id: str | None = None
    decision: dict | None = None
    verification: dict | None = None


@dataclass(frozen=True, slots=True)
class _Plan:
    level: int
    targets: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.int64))
    rounds_needed: int = 0
    causes: tuple[str, ...] = ()
    checks: dict | None = None


@dataclass(frozen=True, slots=True)
class _Fresh:
    """Rounds after the last decision, and how many a regular cycle waits for."""

    finished: list[dict]
    decided: int
    fresh: np.ndarray
    level: int
    targets: np.ndarray
    wanted: int
    interval: int

    def inspected(self) -> int | None:
        """Where early checks stop: the last MIN_TEST rounds stay unseen until tested."""
        if not self.finished or self.interval or len(self.targets) <= MIN_TEST:
            return None
        if len(self.targets) >= self.wanted:
            return None
        return int(self.targets[-MIN_TEST])


@dataclass(slots=True)
class _Trained:
    """Everything one cycle learned from its training rounds."""

    tuned: dict[str, Tuned]
    models: dict[str, Model]
    failed: dict[str, str] = field(default_factory=dict)
    seconds: dict[str, float] = field(default_factory=dict)
    drift: dict | None = None
    incremental_from: dict[str, str] = field(default_factory=dict)
    ensemble_members: dict[str, list[str]] = field(default_factory=dict)
    ensemble_diversity: dict[str, dict] = field(default_factory=dict)
    training_paths: dict[str, dict] = field(default_factory=dict)
    search_keys: dict[str, str] = field(default_factory=dict)
    validation_periods: tuple[str, ...] = ()


def compare(champion: np.ndarray, challenger: np.ndarray, allowance: float) -> dict:
    """Decide on paired log losses from rounds neither model was trained on.

    ``times_better`` is how much more probable the results were under the
    challenger. If the champion's probabilities were right, it would reach
    ``1 / allowance`` with probability ``allowance`` at most.
    """
    from scipy.stats import t

    gain = champion - challenger
    rounds = len(gain)
    margin = t.ppf(1 - allowance, rounds - 1) * gain.std(ddof=1) / math.sqrt(rounds)
    result = {
        "rounds": rounds,
        "champion_log_loss": float(champion.mean()),
        "challenger_log_loss": float(challenger.mean()),
        "average_gain": float(gain.mean()),
        "lower_bound": float(gain.mean() - margin),
        "times_better": math.exp(min(float(gain.sum()), 700.0)),
        "required_times_better": 1 / allowance,
        "required_gain": MIN_GAIN,
        "error_allowance": allowance,
    }
    result["improved"] = (
        result["times_better"] >= result["required_times_better"]
        and result["average_gain"] >= MIN_GAIN
        and result["lower_bound"] > 0
    )
    return result


def most_likely(probabilities: np.ndarray, key: str) -> int:
    """Highest probability; exact ties are settled by a hash, never by the lowest label."""
    top = np.flatnonzero(probabilities >= probabilities.max() - 1e-9)
    digest = hashlib.sha256(key.encode()).digest()
    return int(top[int.from_bytes(digest[:8], "big") % len(top)])


def _positions(sequence: SequenceReport) -> np.ndarray:
    """Results stored since the last missing period, for every record."""
    return np.array([item.position_in_segment for item in sequence.items], dtype=np.int64)


def _level(past: np.ndarray, groups: list[np.ndarray]) -> int:
    """The longest history that costs no group more than a tenth of its rounds."""

    def affordable(level: int) -> bool:
        return all(
            (past[rows] >= level).sum() >= 0.9 * (past[rows] >= MIN_LEVEL).sum() for rows in groups
        )

    return max(level for level in CONTEXT_LEVELS if affordable(level))


def training_sequence(records) -> SequenceReport:
    """Apply the same period chronology and timestamp checks used by training."""
    sequence = build_sequence(records, order="period")
    previous = None
    for record in sequence.records:
        if record.timestamp_kind == "event":
            if previous is not None and record.timestamp <= previous:
                raise LearningError("Event times conflict with numeric period order.")
            previous = record.timestamp
    return sequence


def _model_decisions(count: int, result: _Trained) -> dict:
    decisions = {}
    for row in registry_status(count):
        name = row["name"]
        if name == EQUAL_CHANCES:
            action, reason = "reference", "Fixed equal-chance baseline."
        elif name in result.failed:
            action, reason = "failed", result.failed[name]
        elif name in result.tuned:
            action = "trained"
            reason = "Eligible on earlier rounds."
            if result.tuned[name].overfitted:
                reason = "Excluded from challenger selection for overfitting."
        elif row["status"] == "active":
            action, reason = "skipped", "Insufficient eligible ensemble members."
        else:
            action, reason = "skipped", row["note"]
        decisions[name] = dict(action=action, reason=reason, minimum_rounds=row["minimum_rounds"])
    return decisions


class SelfLearning:
    def __init__(self, repository: HistoryRepository):
        self.repository = repository
        self.store = LearningStore(repository)
        self.work = TrainingFile(repository.path)
        self.governance = GovernanceStore(repository)

    # --- champion -------------------------------------------------------------------------

    def champion(self) -> dict | None:
        """The current champion, what it replaced, and the last period before it took over."""
        for event in self.store.events(include_feedback=False):
            if event["kind"] in _CHAMPION_EVENTS:
                return {
                    "model_id": event["model_id"],
                    "since": event["created_at"],
                    "previous": event["details"]["previous"],
                    "after_period": event["details"]["after_period"],
                }
        return None

    def _previous_of(self, model_id: str) -> str | None:
        for event in self.store.events(include_feedback=False):
            if event["kind"] in _CHAMPION_EVENTS and event["model_id"] == model_id:
                return event["details"]["previous"]
        return None

    def _roll_back(self, champion: dict, reason: str, **details) -> dict:
        self._event(
            "rolled_back",
            model_id=champion["previous"],
            details={
                "from": champion["model_id"],
                "reason": reason,
                "previous": self._previous_of(champion["previous"]),
                "after_period": champion["after_period"],
                **details,
            },
        )
        return self.champion()

    def rollback(self, expected: str | None = None) -> dict:
        """Restore the verified previous champion and retire any unfinished validation block."""
        with self.work.idle() as idle:
            if not idle:
                raise LearningError(
                    "Pause or stop training before restoring the previous champion."
                )
            champion = self.champion()
            if not champion or not champion["previous"]:
                raise LearningError("There is no previous champion to restore.")
            if expected and expected != champion["model_id"]:
                raise LearningError("The champion changed. Refresh the dashboard before restoring.")
            fallback = champion["previous"]
            self.store.load_model(fallback)
            run = self._open_run()
            boundary = max(
                int(champion["after_period"]),
                *(
                    int(row["period_id"])
                    for row in self.store.scoring_rows(
                        "evaluated_at IS NOT NULL AND model_id IN (?,?)",
                        (champion["model_id"], fallback),
                    )
                ),
                *([int(run["test_last_period"])] if run else []),
                -1,
            )
            with self.store.writer() as connection, connection:
                connection.execute("BEGIN IMMEDIATE")
                if self.champion() != champion:
                    raise LearningError(
                        "The champion changed. Refresh the dashboard before restoring."
                    )
                events = []
                if run:
                    events.append(
                        self._event_row(
                            "abandoned",
                            run["run_id"],
                            None,
                            {
                                "reason": "The previous champion was restored during a pause.",
                            },
                        )
                    )
                events.append(
                    self._event_row(
                        "rolled_back",
                        None,
                        fallback,
                        {
                            "from": champion["model_id"],
                            "previous": self._previous_of(fallback),
                            "after_period": str(boundary),
                            "validation_used_through": str(boundary),
                            "reason": "The previous verified champion was restored by the user.",
                        },
                    )
                )
                self.store.append(connection, events)
        return self.champion()

    def _usable_champion(self) -> tuple[dict, Model]:
        """Load the champion; a damaged checkpoint brings its predecessor back."""
        champion = self.champion()
        while True:
            try:
                return champion, self.store.load_model(champion["model_id"])
            except CheckpointError as exc:
                if champion["previous"] is None:
                    raise
                champion = self._roll_back(champion, str(exc))

    def _entries(self) -> list[tuple[str, str, Model]]:
        """The champion, with its predecessor when there is one to fall back to."""
        champion, model = self._usable_champion()
        entries = [("champion", champion["model_id"], model)]
        if champion["previous"]:
            # Without a readable predecessor there is nothing to compare or return to.
            with suppress(CheckpointError):
                previous = self.store.load_model(champion["previous"])
                entries.append(("previous_champion", champion["previous"], previous))
        equal = self._baseline_id()
        if equal not in {model_id for _, model_id, _ in entries}:
            entries.append(("reference", equal, self.store.load_model(equal)))
        return entries

    def _baseline_id(self) -> str:
        return next(
            key for key, row in self.store.models().items() if row["model_name"] == EQUAL_CHANCES
        )

    def rollback_evidence(self) -> dict | None:
        """How strongly later rounds favour a fallback over the champion, and what is required."""
        champion = self.champion()
        found = self._rollback_leads(champion) if champion else None
        if not found:
            return None
        gain, fallback, shared, _, threshold = found
        return {
            "fallback": fallback,
            "rounds": len(shared),
            "times_better": math.exp(min(gain, 700.0)),
            "required_times_better": threshold,
        }

    def _rollback_leads(self, champion: dict):
        if champion["previous"] is None:
            return None
        incumbent = champion["model_id"]
        alternatives = {champion["previous"], self._baseline_id()} - {incumbent}
        model_ids = (incumbent, *sorted(alternatives))
        marks = ",".join("?" for _ in model_ids)
        losses: dict[str, dict[str, float]] = {model_id: {} for model_id in model_ids}
        for row in self.store.scoring_rows(
            f"evaluated_at IS NOT NULL AND model_id IN ({marks})", model_ids
        ):
            if int(row["period_id"]) > int(champion["after_period"]):
                chance = row["number_probabilities"][row["actual_number"]]
                losses[row["model_id"]][row["period_id"]] = -math.log(max(chance, 1e-12))
        threshold = ROLLBACK_RATIO * len(alternatives)
        leads = []
        for candidate in sorted(alternatives):
            with suppress(CheckpointError):
                self.store.load_model(candidate)
                shared = [period for period in losses[incumbent] if period in losses[candidate]]
                if shared:
                    gain = np.cumsum(
                        [losses[incumbent][period] - losses[candidate][period] for period in shared]
                    )
                    leads.append((float(gain.max()), candidate, shared))
        if not leads:
            return None
        gain, fallback, shared = max(leads)
        return gain, fallback, shared, leads, threshold

    def _watch(self) -> dict:
        """Bring the previous champion back once later results clearly favour it."""
        champion = self.champion()
        found = self._rollback_leads(champion) if champion else None
        if not found:
            return champion
        gain, fallback, shared, leads, threshold = found
        if gain < math.log(threshold):
            return champion
        used_through = max(int(period) for _, _, periods in leads for period in periods)
        with self.store.writer() as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            if self._open_run() or self.champion() != champion:
                return self.champion()
            self.store.append(
                connection,
                [
                    self._event_row(
                        "rolled_back",
                        None,
                        fallback,
                        {
                            "from": champion["model_id"],
                            "previous": self._previous_of(fallback),
                            "after_period": str(used_through),
                            "validation_used_through": str(used_through),
                            "rounds": len(shared),
                            "times_better": math.exp(min(gain, 700.0)),
                            "reason": (
                                "The fallback fitted later results "
                                f"at least {threshold} times as well."
                            ),
                        },
                    )
                ],
            )
        return self.champion()

    def budget(self) -> dict | None:
        """The shared error budget of the current champion: what its checks have used."""
        from .error_budget import budget_status

        champion = self.champion()
        if champion is None:
            return None
        model_id, after = champion["model_id"], champion["after_period"]
        return {
            "champion": model_id,
            "since_period": after,
            **budget_status(
                self.store.reviewed_checkpoint(model_id, after),
                self.store.checks(model_id, after),
                self.rollback_evidence(),
                review_levels=self._review_levels(model_id, after),
            ),
        }

    def _review_levels(self, model_id: str, after_period: str) -> list[float]:
        """The levels this champion's stored reviews were tested at."""
        return [
            review["allowance"]
            for review in self.store.reviews()
            if review["marker"]["model_id"] == model_id
            and review["marker"]["after_period"] == after_period
        ]

    def budget_history(self) -> list[dict]:
        """Every champion tenure, oldest first, with what its checks spent of its budget."""
        from .error_budget import budget_status

        tenures = [
            event
            for event in reversed(self.store.events(include_feedback=False))
            if event["kind"] in _CHAMPION_EVENTS
        ]
        current = self.champion()
        history = []
        for index, event in enumerate(tenures):
            model_id, after = event["model_id"], event["details"]["after_period"]
            latest = index == len(tenures) - 1
            history.append(
                {
                    "champion": model_id,
                    "since": event["created_at"],
                    "since_period": after,
                    "how": event["kind"],
                    "until": None if latest else tenures[index + 1]["created_at"],
                    **budget_status(
                        self.store.reviewed_checkpoint(model_id, after),
                        self.store.checks(model_id, after),
                        self.rollback_evidence() if latest and current else None,
                        review_levels=self._review_levels(model_id, after),
                    ),
                }
            )
        return history

    def _event(self, kind: str, *, run_id=None, model_id=None, details: dict) -> None:
        with self.store.writer() as connection:
            self.store.save(connection, [self._event_row(kind, run_id, model_id, details)])

    @staticmethod
    def _event_row(kind, run_id, model_id, details) -> tuple[str, dict]:
        return "learning_events", {
            "created_at": now(),
            "kind": kind,
            "run_id": run_id,
            "model_id": model_id,
            "details": details,
        }

    # --- prediction before result ---------------------------------------------------------

    @staticmethod
    def _actual(connection: sqlite3.Connection, period_id: str) -> dict | None:
        row = connection.execute(
            "SELECT number, colour, size FROM results WHERE period_id=?", (period_id,)
        ).fetchone()
        return dict(row) if row else None

    @staticmethod
    def _prediction(
        role: str, model_id: str, model: Model, inputs: Inputs, period_id: str, run_id: str | None
    ) -> dict:
        chances = {name: values[0] for name, values in model.probabilities(inputs).items()}
        choice = {
            target: LABELS[target][most_likely(chances[target], f"{model_id}|{period_id}|{target}")]
            for target in TARGETS
        }
        return {
            "run_id": run_id,
            "role": role,
            "model_id": model_id,
            "period_id": period_id,
            "past_results": int(inputs.past_results[0]),
            "input_snapshot": model.snapshot(inputs),
            **{
                f"{target}_probabilities": [round(float(value), 9) for value in chances[target]]
                for target in TARGETS
            },
            "predicted_number": int(choice["number"]),
            "predicted_colour": choice["colour"],
            "predicted_size": choice["size"],
            "predicted_at": now(),
        }

    def _simulate(
        self,
        entries: list[tuple[str, str, Model]],
        inputs: Inputs,
        periods: list[str],
        run_id: str | None,
        stop: Callable[[], bool] = _never,
        progress: Callable[[int, int], None] | None = None,
    ) -> int | None:
        """Go through the rounds in order. Returns None when stopped early.

        This function receives no outcomes. Each prediction is committed first;
        the stored result is looked up only after that commit.
        """
        from .advanced_models import pack

        model_ids = tuple(model_id for _, model_id, _ in entries)
        models = self.store.models()
        for model_id in model_ids:
            trained = learned_through(models[model_id])
            if trained is not None and periods and min(map(int, periods)) <= int(trained):
                raise LearningError(
                    f"{model_id} would predict a round it was trained on (through {trained})."
                )
        made = 0
        with self.store.writer() as connection:
            results: list[tuple[str, dict]] = []
            for position, period_id in enumerate(periods):
                if stop():
                    self.store.save(connection, results)
                    return None
                row_inputs = inputs.take([position])
                existing = {
                    row["model_id"]: row
                    for row in self.store.round_predictions(connection, period_id, model_ids)
                }
                new = [
                    self._prediction(role, model_id, model, row_inputs, period_id, run_id)
                    for role, model_id, model in entries
                    if model_id not in existing
                ]
                if new:
                    vector = pack(row_inputs.features[0].astype("<f8", copy=False))
                    for prediction in new:
                        prediction["input_snapshot"]["catalogue_values"] = vector
                with connection:
                    connection.execute("BEGIN IMMEDIATE")
                    self.store.append(connection, results)
                    # Another process may have simulated this round during prediction.
                    new = [
                        row
                        for row in new
                        if not connection.execute(
                            "SELECT 1 FROM learning_predictions WHERE model_id=? AND period_id=?",
                            (row["model_id"], period_id),
                        ).fetchone()
                    ]
                    ids = self.store.append(
                        connection, (("learning_predictions", row) for row in new)
                    )
                actual = self._actual(connection, period_id)
                waiting = [row for row in existing.values() if row["evaluated_at"] is None]
                waiting += [{**row, "id": key} for row, key in zip(new, ids, strict=True)]
                results = (
                    [("learning_results", result_row(row, actual, now())) for row in waiting]
                    if actual
                    else []
                )
                made += len(new)
                if progress:
                    progress(position + 1, len(periods))
            self.store.save(connection, results)
        return made

    def match_results(self) -> int:
        """Attach stored results to predictions that were saved without one."""
        waiting = self.store.evaluations("evaluated_at IS NULL")
        if not waiting:
            return 0
        with self.store.writer() as connection:
            rows = []
            for prediction in waiting:
                actual = self._actual(connection, prediction["period_id"])
                if actual:
                    rows.append(("learning_results", result_row(prediction, actual, now())))
            self.store.save(connection, rows)
        return len(rows)

    # --- triggers -------------------------------------------------------------------------

    def _finished_runs(self) -> list[dict]:
        done = {
            event["run_id"]
            for event in self.store.events(include_feedback=False)
            if event["kind"] in ("promoted", "retained")
        }
        return [run for run in self.store.runs() if run["run_id"] in done]

    def _open_run(self) -> dict | None:
        closed = {
            event["run_id"]
            for event in self.store.events(include_feedback=False)
            if event["kind"] in ("promoted", "retained", "abandoned")
        }
        return next((run for run in self.store.runs() if run["run_id"] not in closed), None)

    def _validation_boundary(self, finished: list[dict]) -> int:
        periods = [int(run["test_last_period"]) for run in finished]
        periods.extend(
            int(event["details"]["validation_used_through"])
            for event in self.store.events(include_feedback=False)
            if event["kind"] == "rolled_back" and "validation_used_through" in event["details"]
        )
        return max(periods, default=-1)

    def _fresh(self, sequence: SequenceReport) -> _Fresh:
        past = _positions(sequence)
        periods = [int(record.period_id) for record in sequence.records]
        finished = self._finished_runs()
        decided = self._validation_boundary(finished)
        fresh = np.array([period > decided for period in periods], dtype=bool)
        groups = [fresh, ~fresh] if finished else [fresh]
        level = _level(past, groups)
        targets = np.flatnonzero(fresh & (past >= level))
        interval = self.store.retrain_every() if finished else 0
        wanted = 0
        if finished:
            # Larger histories wait for more rounds: retraining on nearly the same data finds
            # nothing new, and every cycle makes the next promotion harder.
            trained = finished[-1]["details"]["training_rounds"]
            wanted = interval or min(max(NEW_ROUNDS, int(NEW_SHARE * trained)), MAX_TEST)
        return _Fresh(finished, decided, fresh, level, targets, wanted, interval)

    def _plan(self, sequence: SequenceReport, *, manual: bool) -> _Plan:
        """Which rounds could test a challenger now, and whether that is due."""
        state = self._fresh(sequence)
        finished, level, targets = state.finished, state.level, state.targets
        wanted = state.wanted
        if not finished:
            needed = MIN_TRAINING + MIN_TEST
            if len(targets) < needed:
                return _Plan(level, rounds_needed=needed - len(targets))
            size = min(max(len(targets) // 2, MIN_TEST), MAX_TEST)
            return _Plan(level, targets[-size:], causes=("first training",))
        causes = []
        if len(targets) >= wanted:
            causes.append(f"{len(targets)} new rounds")
        if len(targets) >= MIN_TEST and manual:
            causes.append("requested")
        checks = None
        boundary = state.inspected()
        if boundary is not None and not causes:
            # Only the prefix was inspected. The last MIN_TEST outcomes remain unseen.
            checks = self._stored_checks(sequence, state, boundary)
            causes.extend(checks["causes"])
            if causes:
                targets = targets[-MIN_TEST:]
        if causes:
            return _Plan(level, targets[-MAX_TEST:], causes=tuple(causes), checks=checks)
        return _Plan(level, rounds_needed=(MIN_TEST if manual else wanted) - len(targets))

    def training_size(self, sequence: SequenceReport) -> int:
        """Rounds the next cycle could train on, which decides the model types that take part."""
        plan = self._plan(sequence, manual=True)
        past = _positions(sequence)
        if len(plan.targets):
            end = int(plan.targets[0])
        else:
            finished = self._finished_runs()
            if not finished:
                return max(int((past >= plan.level).sum()) - MIN_TEST, 0)
            decided = self._validation_boundary(finished)
            end = sum(int(record.period_id) <= decided for record in sequence.records)
        return int((past[max(end - MAX_TRAINING_ROUNDS, 0) : end] >= plan.level).sum())

    def needs_worker(self) -> bool:
        """Whether the next cycle involves advanced models and belongs in its own process."""
        run = self._open_run()
        if run:
            models = self.store.models()
            return any(models[key]["model_name"] in ADVANCED for key in run["details"]["models"])
        sequence = training_sequence(self.repository.fetch_records())
        return bool(active_families(self.training_size(sequence)))

    def _early_checks(
        self, sequence: SequenceReport, fresh: np.ndarray, decided: int, boundary: int
    ) -> dict:
        """Drift and degradation checks on the rounds before ``boundary``, never after it.

        They run at whole checkpoints of REVIEW_ROUNDS new rounds. The ``j``-th
        check of a champion spends ``budget_level(kind, j)`` of its shared error
        budget; ``_record_checks`` stores each one so it is never repeated. A
        verified review that found systematic errors counts too; reviews spend
        their own share of the same budget.
        """
        limit = int(sequence.items[boundary].record.period_id)
        numbers = np.array([item.record.number for item in sequence.items[:boundary]])
        periods = np.array([int(item.record.period_id) for item in sequence.items[:boundary]])
        fresh = fresh[:boundary]
        champion = self.champion()
        rounds = int(fresh.sum()) // REVIEW_ROUNDS * REVIEW_ROUNDS
        index = len(self.store.checks(champion["model_id"], champion["after_period"])) + 1
        tests = []
        if rounds:
            earlier = numbers[~fresh][-MAX_TRAINING_ROUNDS:]
            new, last = numbers[fresh][:rounds], int(periods[fresh][rounds - 1])
            if len(earlier) >= MIN_TEST:
                p_value = label_change(earlier, new)[1]
                tests.append(_early_test(_DRIFT, "drift", index, rounds, p_value, last))
            rows = sorted(
                (
                    row
                    for row in self.store.scoring_rows(
                        "evaluated_at IS NOT NULL AND model_id=?", (champion["model_id"],)
                    )
                    if decided < int(row["period_id"]) <= last
                ),
                key=lambda row: int(row["period_id"]),
            )
            if len(rows) >= MIN_TEST:
                p_value = worse_than_stated(scored(rows))
                tests.append(_early_test(_DEGRADED, "degradation", index, len(rows), p_value, last))
        tests.extend(self._review_test(champion, decided, limit))
        return {"inspected_before": str(limit), "tests": tests, "causes": _causes(tests)}

    def _review_test(self, champion: dict, decided: int, limit: int) -> list[dict]:
        found = self.store.latest_review(
            limit, model_id=champion["model_id"], after_period=champion["after_period"]
        )
        if not found or int(found["last_period"]) <= decided:
            return []
        return [
            {
                "name": _REVIEWED,
                "kind": "review",
                "checkpoint": found["marker"]["checkpoint"],
                "rounds": found["rounds"],
                "level": found["allowance"],
                "last_period": found["last_period"],
                "systematic": found["systematic"],
                "found": bool(found["systematic"]),
            }
        ]

    def _stored_checks(self, sequence: SequenceReport, state: _Fresh, boundary: int) -> dict:
        """The early checks already run since the last decision, read without testing again."""
        limit = int(sequence.items[boundary].record.period_id)
        champion = self.champion()
        current = next(
            (
                check
                for check in self.store.checks(champion["model_id"], champion["after_period"])
                if check["decided"] == str(state.decided) and int(check["last_period"]) < limit
            ),
            None,
        )
        tests = [
            *(current["tests"] if current else ()),
            *self._review_test(champion, state.decided, limit),
        ]
        return {"inspected_before": str(limit), "tests": tests, "causes": _causes(tests)}

    def _record_checks(self, sequence: SequenceReport) -> None:
        """Run the early checks once per new checkpoint and store them as spent budget."""
        state = self._fresh(sequence)
        boundary = state.inspected()
        if boundary is None:
            return
        champion = self.champion()
        rounds = int(state.fresh[:boundary].sum()) // REVIEW_ROUNDS * REVIEW_ROUNDS

        def done() -> int:
            return max(
                (
                    check["rounds"]
                    for check in self.store.checks(champion["model_id"], champion["after_period"])
                    if check["decided"] == str(state.decided)
                ),
                default=0,
            )

        if rounds <= done():
            return
        result = self._early_checks(sequence, state.fresh, state.decided, boundary)
        tests = [test for test in result["tests"] if test["kind"] != "review"]
        if not tests:
            return
        details = {
            "marker": {"model_id": champion["model_id"], "after_period": champion["after_period"]},
            "decided": str(state.decided),
            "rounds": rounds,
            "last_period": str(max(int(test["last_period"]) for test in tests)),
            "tests": tests,
        }
        with self.store.writer() as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            if self._open_run() or self.champion() != champion or rounds <= done():
                return
            self.store.append(
                connection, [self._event_row("check", None, champion["model_id"], details)]
            )

    # --- automatic feedback ---------------------------------------------------------------

    def observe(self) -> LearningUpdate:
        """Score new rounds with the champion and report whether training is due.

        Never raises: the import that led here is already saved.
        """
        try:
            return self._observe()
        except Exception as exc:  # see the docstring
            return LearningUpdate("failed", str(exc) or type(exc).__name__)

    def _observe(self) -> LearningUpdate:
        if not self.repository.path.is_file():
            return LearningUpdate("waiting", "No history is stored yet.")
        sequence = training_sequence(self.repository.fetch_records())
        made = 0
        if not self.store.exists():
            return self.next_step(sequence, made)
        made = self.match_results()
        if self.champion() and not self._open_run():
            made += self._score_new_rounds(sequence)
            self._record_feedback(sequence)
            self._record_review(sequence)
            self._record_checks(sequence)
            self._watch()
        return replace(self.next_step(sequence, made), verification=self._verification())

    def _verification(self) -> dict:
        """The archive checks, plus input features that the newest review could not rebuild."""
        result = audit(self.store)
        latest = next(iter(self.store.reviews(1)), None)
        found = latest and latest["verification"]["problems"].get("feature_mismatch")
        if not found:
            return result
        return {
            **result,
            "problems": {**result["problems"], "feature_mismatch": found},
            "verified": False,
        }

    def next_step(self, sequence: SequenceReport, made: int = 0) -> LearningUpdate:
        """Whether training is due. Only reads."""
        if self._open_run():
            return LearningUpdate(
                "due",
                "An interrupted training will continue.",
                causes=("interrupted training",),
                scored_predictions=made,
            )
        plan = self._plan(sequence, manual=False)
        if plan.causes:
            return LearningUpdate(
                "due", f"Training is due: {', '.join(plan.causes)}.", plan.causes, made
            )
        return LearningUpdate(
            "waiting",
            f"{plan.rounds_needed:,} more evaluable rounds are needed before the next training.",
            scored_predictions=made,
            rounds_needed=plan.rounds_needed,
        )

    def _score_new_rounds(self, sequence: SequenceReport) -> int:
        finished = self._finished_runs()
        if not finished:
            return 0
        decided = self._validation_boundary(finished)
        entries = self._entries()
        scored_already = {
            row["period_id"] for row in self.store.scoring_rows("model_id=?", (entries[0][1],))
        }
        past = _positions(sequence)
        targets = [
            index
            for index, record in enumerate(sequence.records)
            if past[index] >= MIN_LEVEL
            and int(record.period_id) > decided
            and record.period_id not in scored_already
        ]
        made = 0
        for start in range(0, len(targets), MAX_TEST):
            chunk = targets[start : start + MAX_TEST]
            last = chunk[-1] + 1
            records = sequence.items[:last]
            rounds = build_rounds(replace(sequence, items=records), latest=last - chunk[0])
            rows = np.array(chunk) - chunk[0]
            periods = [rounds.records[row].period_id for row in rows]
            made += self._simulate(entries, rounds.inputs.take(rows), periods, None)
        return made

    def _record_feedback(self, sequence: SequenceReport) -> None:
        champion = self.champion()
        model_id = champion["model_id"]
        model = self.store.models()[model_id]
        after = max(int(champion["after_period"]), self._validation_boundary(self._finished_runs()))
        rows = [
            row
            for row in self.store.scoring_rows(
                "evaluated_at IS NOT NULL AND model_id=?", (model_id,)
            )
            if int(row["period_id"]) > after
        ]
        if not rows:
            return
        marker = {"model_id": model_id, "after_period": str(after), "total": len(rows)}

        def already_recorded() -> bool:
            old = self.store.feedback().get("marker", {})
            return (
                old.get("model_id") == model_id
                and old.get("after_period") == marker["after_period"]
                and old.get("total", 0) >= marker["total"]
            )

        if already_recorded():
            return
        data = scored(rows[-MAX_TEST:])
        details = {
            "marker": marker,
            "first_period": data.periods[0],
            "last_period": data.periods[-1],
            "model_version": model["model_version"],
            "training_records": model["training_records"],
            "scores": {target: target_scores(data, target) for target in TARGETS},
            "analysis": analyze_errors(
                model,
                data,
                training_numbers=self._training_numbers(model, sequence.records),
                skipped_rounds=0,
            ),
        }
        with self.store.writer() as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            if self._open_run() or self.champion() != champion or already_recorded():
                return
            self.store.append(connection, [self._event_row("feedback", None, model_id, details)])

    def _record_review(self, sequence: SequenceReport) -> None:
        """Review the champion each time another REVIEW_ROUNDS of its rounds are verified."""
        champion = self.champion()
        model_id, after = champion["model_id"], champion["after_period"]

        def done() -> int:
            return self.store.reviewed_checkpoint(model_id, after)

        reviewed = done()
        if self.store.evaluated_since(model_id, after) // REVIEW_ROUNDS <= reviewed:
            return
        model = self.store.models()[model_id]
        rows = self.store.review_rows(model_id, after)
        features = feature_checks(
            rows, sequence, self.store.import_times(), self.store.catalogue_values
        )
        kept, problems = verified_rows(
            rows, learned_through(model), stored_numbers(sequence.records), features
        )
        checkpoint = len(kept) // REVIEW_ROUNDS
        if checkpoint <= reviewed:
            return
        details = review(
            model,
            kept[: checkpoint * REVIEW_ROUNDS][-REVIEW_WINDOW:],
            checkpoint,
            training_numbers=self._training_numbers(model, sequence.records),
        )
        details = {
            "marker": {"model_id": model_id, "after_period": after, "checkpoint": checkpoint},
            "model_version": model["model_version"],
            **details,
            "verification": {
                "rows": len(rows),
                "excluded": len(rows) - len(kept),
                "problems": problems,
                "features": feature_counts(features),
            },
        }
        with self.store.writer() as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            if self._open_run() or self.champion() != champion or done() >= checkpoint:
                return
            self.store.append(connection, [self._event_row("review", None, model_id, details)])

    @staticmethod
    def _training_numbers(model: dict, records: tuple[ResultRecord, ...]) -> np.ndarray:
        histogram = model["training_scores"].get("fitted_number_counts")
        if histogram is not None:
            return np.repeat(np.arange(NUMBERS), histogram)
        end = model["training_last_period"]
        if end is None:
            return np.empty(0, dtype=np.int64)
        last = int(end)
        before = [row.number for row in records if int(row.period_id) <= last]
        count = model["settings"].get("window") or model["training_records"]
        return np.array(before[-count:], dtype=np.int64)

    def _error_learning(self, sequence: SequenceReport, before: str) -> dict:
        """What tuning may learn from verified errors that all end before the test block."""
        boundary = int(before)
        evidence = []
        found = self.store.latest_review(boundary)
        if found:
            model_id = found["marker"]["model_id"]
            evidence.append(
                {
                    "source": "review",
                    "model_id": model_id,
                    "checkpoint": found["marker"]["checkpoint"],
                    "first_period": found["first_period"],
                    "last_period": found["last_period"],
                    "rounds": found["rounds"],
                    "level": found["allowance"],
                    "systematic": found["systematic"],
                    "excluded": found["verification"]["excluded"],
                    "causes": {model_id: review_causes(found)},
                }
            )
        run = next(
            (
                run
                for run in reversed(self._finished_runs())
                if int(run["test_last_period"]) < boundary
            ),
            None,
        )
        if run:
            analyses = self.store.reports()[run["run_id"]]["models"]
            left_out = self._unverified_models(run, list(analyses), sequence)
            level, systematic = block_causes(
                {key: value for key, value in analyses.items() if key not in left_out}
            )
            evidence.append(
                {
                    "source": "test block",
                    "cycle": run["cycle"],
                    "first_period": run["test_first_period"],
                    "last_period": run["test_last_period"],
                    "models": len(analyses) - len(left_out),
                    "level": level,
                    "systematic": systematic,
                    "left_out": left_out,
                }
            )
        return {"before_period": before, **learn_from_errors(evidence)}

    def _unverified_models(
        self, run: dict, model_ids: list[str], sequence: SequenceReport
    ) -> dict[str, dict]:
        """Models whose rows in a finished test block fail any verification check."""
        after = str(int(run["test_first_period"]) - 1)
        rows = {
            model_id: self.store.review_rows(model_id, after, run["test_last_period"])
            for model_id in model_ids
        }
        every = [row for group in rows.values() for row in group]
        outcomes = iter(
            feature_checks(every, sequence, self.store.import_times(), self.store.catalogue_values)
        )
        numbers = stored_numbers(sequence.records)
        models = self.store.models()
        failed = {}
        for model_id, group in rows.items():
            features = [next(outcomes) for _ in group]
            _, problems = verified_rows(group, learned_through(models[model_id]), numbers, features)
            if problems:
                failed[model_id] = problems
        return failed

    # --- training cycle -------------------------------------------------------------------

    def train(
        self,
        *,
        manual: bool = True,
        stop: Callable[[], bool] = _never,
        progress: Callable[[int, int], None] | None = None,
        stage: Callable[[str], None] = lambda text: None,
        resources: Resources | None = None,
        device_update: Callable[[str, str], None] = lambda *_: None,
    ) -> LearningUpdate:
        """Run one training cycle, or continue one that was interrupted.

        A manual request needs fewer new rounds than the automatic trigger, but
        never reuses rounds that already decided an earlier cycle.
        """
        if not self.repository.path.is_file():
            raise LearningError(f"Database not found: {self.repository.path}")
        self.store.initialize()
        self.match_results()
        records = self.repository.fetch_records()
        sequence = training_sequence(records)
        run = self._open_run()
        if run and self._history_of(run, records) is None:
            self._event(
                "abandoned",
                run_id=run["run_id"],
                details={"reason": "Earlier history changed, so its test could not continue."},
            )
            run = None
        try:
            if run:
                self._event("resumed", run_id=run["run_id"], details={})
            else:
                plan = self._plan(sequence, manual=manual)
                if not plan.causes:
                    return LearningUpdate(
                        "waiting",
                        f"{plan.rounds_needed:,} more evaluable rounds are needed. Testing on "
                        "rounds that were already used would not be an independent test.",
                        rounds_needed=plan.rounds_needed,
                    )
                resources = resources or Resources(**self.store.resources())
                run = self._start(sequence, plan, stop, stage, resources, device_update)
        except Interrupted:
            return LearningUpdate(
                "interrupted",
                "Stopped while tuning. Nothing was changed, and model types that were already "
                "tuned are kept for the next start.",
            )
        stage("Predicting rounds no model has seen")
        return self._finish(run, self._history_of(run, records), stop, progress)

    @staticmethod
    def _history_of(run: dict, records: list[ResultRecord]) -> SequenceReport | None:
        """The history a run was planned on, or None if it is no longer the same."""
        last = int(run["test_last_period"])
        sequence = build_sequence(
            (record for record in records if int(record.period_id) <= last), order="period"
        )
        return sequence if _fingerprint(sequence.records) == run["dataset_version"] else None

    def _learn(
        self,
        training: Rounds,
        eligible: Rounds,
        level: int,
        dataset: str,
        stop: Callable[[], bool],
        stage: Callable[[str], None],
        resources: Resources,
        feedback: dict,
        device_update: Callable[[str, str], None],
    ) -> _Trained:
        """Tune and fit every eligible family, using training rounds only."""
        from .advanced_models import Compute, can_continue_online, online_settings
        from .model_tuning import (
            drift_check,
            fit_tuned,
            optimization_folds,
            stopping,
            tune_advanced,
            tune_statistical,
            using,
            validation_forecasts,
        )

        if stop():
            raise Interrupted
        stage("Checking for changes in the data")
        drift = drift_check(eligible.outcomes.numbers)
        window = drift["rounds_since_change"] if drift["changed"] else None
        result = _Trained({}, {}, drift=drift)
        families = [
            *(family for name, family in FAMILIES.items() if name != EQUAL_CHANCES),
            *active_families(len(eligible)),
        ]
        folds, later = optimization_folds(
            training, level, len(eligible) >= ADVANCED[WEIGHTED].minimum_rounds
        )
        digest = hashlib.sha256(dataset.encode("ascii"))
        digest.update(training.inputs.features.astype("<f8", copy=False).tobytes())
        tuning_dataset = digest.hexdigest()
        machine = Compute(
            threads=resources.threads,
            device=resources.device,
            stop=stopping(stop),
            device_update=device_update,
            cache_limit=16 if resources.profile == "light" else 128,
        )
        with using(machine):
            for family in families:
                name = family.name
                started = time.monotonic()
                causes = tuple(sorted({*feedback.get(name, ()), *feedback.get(ALL_MODELS, ())}))
                advanced = name in ADVANCED
                if not advanced or not family.gpu:
                    device_update(
                        "cpu",
                        "CUDA unavailable. Using CPU."
                        if resources.gpu and resources.device == "cpu"
                        else "",
                    )
                size = len(eligible) if advanced else len(training)
                trial_window = window or (
                    size // 2 if "distribution_change" in causes else size * 2 // 3
                )
                key = tuning_key(
                    name,
                    tuning_dataset,
                    level,
                    resources,
                    {
                        "window": trial_window,
                        "feedback": causes,
                        "held_back_blocks": len(later),
                    },
                )
                result.search_keys[name] = key
                try:
                    common = dict(window=trial_window, folds=folds, report=stage)
                    if advanced:
                        search = partial(
                            tune_advanced,
                            family,
                            training,
                            level,
                            resources.budget,
                            feedback=causes,
                            **common,
                        )
                    else:
                        simplify = {"overfitting", "features", "pattern_assumption"}.intersection(
                            causes
                        )
                        search = partial(
                            tune_statistical,
                            name,
                            training,
                            level,
                            resources.budget,
                            expand="underfitting" in causes,
                            simplify=bool(simplify),
                            **common,
                        )
                    found = self._search_result(key, name, search)
                    stage(f"{family.title}: final training")
                    machine.stop()
                    full_start = time.monotonic()
                    model = fit_tuned(family, found, training, level)
                    if advanced and family.update:
                        full_seconds = time.monotonic() - full_start
                        previous_id, previous = self._latest_version(name)
                        path = {"full_seconds": full_seconds, "selected": "full"}
                        if (
                            previous
                            and online_settings(previous.state["learning"])
                            == online_settings(found.settings)
                            and can_continue_online(previous.state, training, level)
                        ):
                            incremental_start = time.monotonic()
                            updated = fit_tuned(family, found, training, level, previous)
                            incremental_seconds = time.monotonic() - incremental_start
                            same = model.state == updated.state
                            path.update(incremental_seconds=incremental_seconds, equivalent=same)
                            if same and incremental_seconds <= full_seconds:
                                model = updated
                                path["selected"] = "incremental"
                                result.incremental_from[name] = previous_id
                        result.training_paths[name] = path
                    if later:
                        validation_key = key + "|validation"
                        validated = self.work.tuned(validation_key)
                        if validated is None:
                            forecasts = validation_forecasts(family, found, training, level, later)
                            targets = np.concatenate([block for _, block in later])
                            validated = replace(
                                found,
                                probabilities=forecasts,
                                losses=log_losses(forecasts, training.outcomes.numbers[targets]),
                            )
                            self.work.keep_tuned(validation_key, validated)
                        found = validated
                except Interrupted:
                    raise
                except Exception as exc:
                    result.failed[name] = f"{type(exc).__name__}: {exc}"
                    continue
                result.tuned[name], result.models[name] = found, model
                result.seconds[name] = round(time.monotonic() - started, 3)
            if later:
                result.validation_periods = tuple(
                    training.records[index].period_id for _, block in later for index in block
                )
                self._build_ensembles(
                    result, training, level, later, tuning_dataset, resources, stage
                )
        return result

    def _search_result(self, key: str, name: str, search: Callable) -> Tuned:
        from .model_tuning import Trials

        found = self.work.tuned(key)
        if found is None:
            trial_log = Trials(
                self.work.trial_records(key), lambda row: self.work.keep_trial(key, name, row)
            )
            found = search(trials=trial_log)
            self.work.keep_tuned(key, found)
            self.work.compact_search(key)
        return found

    def _latest_version(self, name: str) -> tuple[str | None, Model | None]:
        ids = [key for key, row in self.store.models().items() if row["model_name"] == name]
        if not ids:
            return None, None
        model_id = max(ids, key=lambda key: int(key.rpartition("-v")[2]))
        try:
            return model_id, self.store.load_model(model_id)
        except CheckpointError:
            return None, None

    def _build_ensembles(
        self,
        result,
        training,
        level,
        folds,
        dataset,
        resources,
        stage,
    ) -> None:
        from .model_tuning import ensemble_configuration, ensemble_names, tune_ensemble

        singles = dict(result.tuned)
        sizes = [len(block) for _, block in folds]
        targets = np.concatenate([block for _, block in folds])
        numbers = training.outcomes.numbers[targets]
        count = int((training.inputs.past_results >= level).sum())
        for name in ensemble_names(count, singles):
            started = time.monotonic()
            key = tuning_key(
                name,
                dataset,
                level,
                resources,
                {
                    "members": {member: result.search_keys[member] for member in singles},
                    "validation_folds": sizes,
                },
            )
            result.search_keys[name] = key
            try:
                found = self._search_result(
                    key,
                    name,
                    lambda trials, name=name: tune_ensemble(
                        name,
                        singles,
                        numbers,
                        sizes,
                        budget=resources.budget,
                        report=stage,
                        trials=trials,
                    )[0],
                )
                members, weights, diversity = ensemble_configuration(
                    name, singles, numbers, found.settings
                )
            except Interrupted:
                raise
            except Exception as exc:
                result.failed[name] = f"{type(exc).__name__}: {exc}"
                continue
            result.ensemble_diversity[name] = {**diversity, "weights": weights.tolist()}
            result.seconds[name] = round(time.monotonic() - started, 3)
            if len(members) > 1:
                result.tuned[name] = found
                result.ensemble_members[name] = members

    def _start(
        self,
        sequence: SequenceReport,
        plan: _Plan,
        stop: Callable[[], bool],
        stage: Callable[[str], None],
        resources: Resources,
        device_update: Callable[[str, str], None],
    ) -> dict:
        """Tune, choose one challenger and save every checkpoint, all before the test block."""
        first = int(plan.targets[0])
        last = int(plan.targets[-1])
        rounds = build_rounds(
            sequence, latest=len(sequence.items) - max(first - MAX_TRAINING_ROUNDS, 0)
        )
        training = rounds.take(np.arange(first - (len(sequence.items) - len(rounds))))
        eligible = training.take(training.inputs.past_results >= plan.level)
        if len(eligible) < MIN_TRAINING:
            raise LearningError("Too few earlier rounds are left for training.")
        dataset = _fingerprint(training.records)
        boundary = sequence.items[first].record.period_id
        if int(training.records[-1].period_id) >= int(boundary):
            raise LearningError("Training rounds would overlap the test block.")
        errors = self._error_learning(sequence, boundary)
        if any(int(item["last_period"]) >= int(boundary) for item in errors["evidence"]):
            raise LearningError("Feedback from the test block would reach training.")
        if self.governance.exists():
            periods = [record.period_id for record in training.records]
            periods += [sequence.items[index].record.period_id for index in range(first, last + 1)]
            if assert_not_used_for_tuning(self.governance, DEFAULT_DATASET_VERSION, periods):
                raise LearningError(
                    "Training or test periods fall inside the reserved prospective holdout."
                )
        feedback = errors["causes"]
        result = self._learn(
            training, eligible, plan.level, dataset, stop, stage, resources, feedback, device_update
        )

        existing = self.store.models()
        versions: dict[str, int] = {}
        for row in existing.values():
            versions[row["model_name"]] = max(
                versions.get(row["model_name"], 0), row["model_version"]
            )
        created = now()
        rows: list[tuple[str, dict]] = []
        ids: dict[str, str] = {}
        identity: dict[str, dict] = {}
        changes = {}

        def add(name: str, model: Model, details: dict) -> None:
            checkpoint, digest = model.to_checkpoint()
            version = versions.get(name, 0) + 1
            ids[name] = f"{name}-v{version}"
            identity[name] = {"model_id": ids[name], "checkpoint_sha256": digest}
            previous = existing.get(f"{name}-v{version - 1}")
            changes[ids[name]] = {
                "previous_version": previous["model_version"] if previous else None,
                "previous_settings": previous["settings"] if previous else None,
                "settings": model.settings,
                "features_added": sorted(
                    set(model.state.get("names", ()))
                    - set(previous["training_scores"]["features"] if previous else ())
                ),
                "features_removed": sorted(
                    set(previous["training_scores"]["features"] if previous else ())
                    - set(model.state.get("names", ()))
                ),
                "incremental_from": result.incremental_from.get(name),
            }
            fit_sample = eligible if name in ADVANCED else training
            window = model.settings.get("window")
            if window:
                fit_sample = fit_sample.take(slice(-window, None))
            fitted = log_losses(model.predict(fit_sample.inputs), fit_sample.outcomes.numbers)
            rows.append(
                (
                    "learning_models",
                    {
                        "model_id": ids[name],
                        "model_name": name,
                        "model_version": version,
                        "created_at": created,
                        "settings": model.settings,
                        "training_dataset_version": dataset,
                        "training_records": len(training),
                        "training_last_period": training.records[-1].period_id,
                        "training_scores": {
                            "parameters": model.parameters,
                            "training_log_loss": float(fitted.mean()),
                            "fitted_rounds": len(fit_sample),
                            "fitted_number_counts": np.bincount(
                                fit_sample.outcomes.numbers, minlength=NUMBERS
                            ).tolist(),
                            "features": model.state.get("names", []),
                            "selection": model.state.get("selection"),
                            **details,
                        },
                        "checkpoint": checkpoint,
                        "checkpoint_sha256": digest,
                    },
                )
            )

        def add_tuned(name: str) -> None:
            found, model = result.tuned[name], result.models[name]
            selected = next(row for row in found.scores if row.get("selected"))
            details = {
                "tuning": list(found.scores),
                "tuning_log_loss": selected["log_loss"],
                "validation_log_loss": float(found.losses.mean()),
                "optimization_key": result.search_keys[name],
                "seconds": result.seconds.get(name),
                "training_paths": result.training_paths.get(name),
                "tuning_rounds": selected["rounds"],
                "stable_features": found.stable_features,
            }
            if name in ADVANCED:
                details |= {
                    "eligible_rounds": len(eligible),
                    "overfitted": found.overfitted,
                    "calibration_exponent": found.exponent,
                    "seconds": result.seconds.get(name),
                }
                for key in ("importance", "memory", "rounds_learned"):
                    if key in model.state:
                        details[key] = model.state[key]
                if name in result.ensemble_members:
                    details["ensemble_diversity"] = result.ensemble_diversity[name]
                    details["members"] = dict(
                        zip(
                            (ids.get(member, member) for member in result.ensemble_members[name]),
                            model.state["weights"],
                            strict=True,
                        )
                    )
            add(name, model, details)

        champion = self.champion()
        if champion is None:
            add(
                EQUAL_CHANCES,
                fit_model(EQUAL_CHANCES, {}, training, plan.level),
                {"tuning": [], "stable_features": {}},
            )
            champion_id = ids[EQUAL_CHANCES]
            rows.append(
                self._event_row(
                    "champion_set",
                    None,
                    champion_id,
                    {
                        "previous": None,
                        "after_period": training.records[-1].period_id,
                        "reason": "Every other model has to beat equal chances first.",
                    },
                )
            )
        else:
            champion_id = champion["model_id"]
            equal = next(row for row in existing.values() if row["model_name"] == EQUAL_CHANCES)
            identity[EQUAL_CHANCES] = {key: equal[key] for key in ("model_id", "checkpoint_sha256")}
        for name in result.tuned:
            if name not in result.ensemble_members:
                add_tuned(name)
        equal = fit_model(EQUAL_CHANCES, {}, training, plan.level)
        for name, members in result.ensemble_members.items():
            state = {
                "members": [identity[member] for member in members],
                "weights": result.ensemble_diversity[name]["weights"],
            }
            result.models[name] = finished_model(
                name,
                result.tuned[name].settings,
                state,
                training,
            ).with_members(tuple(result.models.get(member, equal) for member in members))
            add_tuned(name)
        names = [name for name, item in result.tuned.items() if not item.overfitted]
        promotion_allowed = bool(names)
        if not names:
            names = list(result.tuned)
        if not names:
            raise LearningError(
                "No model produced a completed experiment. See optimization history."
            )
        choice = names[simplest_within_error([result.tuned[name].losses for name in names])]
        cycle = len(self._finished_runs()) + 1
        test = sequence.records[first : last + 1]
        run = {
            "run_id": str(uuid.uuid4()),
            "cycle": cycle,
            "created_at": created,
            "cause": ", ".join(plan.causes),
            "dataset_version": _fingerprint(sequence.records[: last + 1]),
            "test_first_period": test[0].period_id,
            "test_last_period": test[-1].period_id,
            "test_rounds": len(plan.targets),
            "champion_id": champion_id,
            "challenger_id": ids[choice],
            "details": {
                "past_results": plan.level,
                "models": [ids[name] for name in result.tuned],
                "training_dataset_version": dataset,
                "training_first_period": training.records[0].period_id,
                "training_last_period": training.records[-1].period_id,
                "training_rounds": len(training),
                "eligible_rounds": len(eligible),
                "skipped_rounds": len(test) - len(plan.targets),
                "error_allowance": ERROR_ALLOWANCE / (cycle * (cycle + 1)),
                "order": sequence.order,
                "chronology_verified": sequence.chronology_verified,
                "catalogue_features": len(CATALOGUE),
                "eligible_features": len(dataset_features(plan.level)),
                "model_decisions": _model_decisions(len(eligible), result),
                "optimization_searches": result.search_keys,
                "ensemble_screening": result.ensemble_diversity,
                "failed_models": result.failed,
                "overfitted_models": [
                    name for name, item in result.tuned.items() if item.overfitted
                ],
                "drift": result.drift,
                "feedback_signals": feedback,
                "error_learning": errors,
                "early_checks": plan.checks,
                "model_changes": changes,
                "retrain_every": self.store.retrain_every(),
                "promotion_allowed": promotion_allowed,
                "ensemble_validation": {
                    "first_period": result.validation_periods[0],
                    "last_period": result.validation_periods[-1],
                    "rounds": len(result.validation_periods),
                }
                if result.validation_periods
                else None,
                "resources": {
                    "profile": resources.profile,
                    "threads": resources.threads,
                    "device": resources.device,
                    "trial_limit": resources.budget.trials,
                    "search_seconds_per_model": resources.budget.seconds,
                    "elapsed_model_seconds": sum(result.seconds.values()),
                },
            },
        }
        rows.append(("learning_runs", run))
        rows.append(
            self._event_row(
                "started", run["run_id"], ids[choice], {"cause": run["cause"], "cycle": cycle}
            )
        )
        with self.store.writer() as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            if int(run["test_first_period"]) <= self._validation_boundary(self._finished_runs()):
                raise LearningError(
                    "New monitoring decisions changed the independent test boundary."
                )
            self.store.append(connection, rows)
        return run

    def _finish(
        self,
        run: dict,
        sequence: SequenceReport,
        stop: Callable[[], bool],
        progress: Callable[[int, int], None] | None,
    ) -> LearningUpdate:
        details = run["details"]
        past = _positions(sequence)
        periods = [record.period_id for record in sequence.records]
        first = periods.index(run["test_first_period"])
        rounds = build_rounds(sequence, latest=len(periods) - first)
        targets = np.flatnonzero(past[first:] >= details["past_results"])
        entries = self._entries() + [
            (
                "challenger" if model_id == run["challenger_id"] else "reference",
                model_id,
                self.store.load_model(model_id),
            )
            for model_id in details["models"]
        ]
        made = self._simulate(
            entries,
            rounds.inputs.take(targets),
            [rounds.records[row].period_id for row in targets],
            run["run_id"],
            stop,
            progress,
        )
        if made is None:
            self._event("interrupted", run_id=run["run_id"], details={})
            return LearningUpdate(
                "interrupted",
                "Stopped. The simulation continues from the same round next time.",
                run_id=run["run_id"],
            )
        return self._decide(run, sequence.records[:first], made)

    def _decide(self, run: dict, earlier: tuple[ResultRecord, ...], made: int) -> LearningUpdate:
        details = run["details"]
        champion = self.champion()
        block = self.block(run)
        challenger_id = run["challenger_id"]
        losses = {
            model_id: log_losses(data.probabilities["number"], data.actual["number"])
            for model_id, data in block.items()
        }
        decision = compare(
            losses[champion["model_id"]], losses[challenger_id], details["error_allowance"]
        )
        baseline = self._baseline_id()
        baseline_loss = np.full(len(losses[challenger_id]), math.log(NUMBERS))
        baseline_test = compare(baseline_loss, losses[challenger_id], details["error_allowance"])
        decision["beats_champion"] = decision["improved"]
        decision["beats_equal_chances"] = baseline_test["improved"]
        decision["eligible_for_promotion"] = details.get("promotion_allowed", True)
        decision["improved"] = (
            decision["eligible_for_promotion"]
            and decision["beats_champion"]
            and baseline_test["improved"]
        )
        models = self.store.models()
        validation = {
            model_id: {
                "model_version": models[model_id]["model_version"],
                "training_records": models[model_id]["training_records"],
                "fitted_rounds": models[model_id]["training_scores"].get("fitted_rounds"),
                "scores": {target: target_scores(data, target) for target in TARGETS},
            }
            for model_id, data in block.items()
        }
        previous_scores = validation[champion["model_id"]]["scores"]
        candidate_scores = validation[challenger_id]["scores"]
        accuracy = {
            target: {
                "previous": previous_scores[target]["accuracy"],
                "candidate": candidate_scores[target]["accuracy"],
                "updated": (
                    candidate_scores[target] if decision["improved"] else previous_scores[target]
                )["accuracy"],
            }
            for target in TARGETS
        }
        report = {
            "decision": {
                **decision,
                "champion_id": champion["model_id"],
                "challenger_id": challenger_id,
                "equal_chances_id": baseline,
                "against_equal_chances": baseline_test,
            },
            "validation": validation,
            "accuracy_comparison": accuracy,
            "models": {
                model_id: analyze_errors(
                    models[model_id],
                    data,
                    training_numbers=self._training_numbers(models[model_id], earlier),
                    skipped_rounds=details["skipped_rounds"],
                )
                for model_id, data in block.items()
            },
        }
        improved = decision["improved"]
        rows = [
            (
                "learning_reports",
                {"run_id": run["run_id"], "created_at": now(), "report": report},
            ),
            self._event_row(
                "promoted" if improved else "retained",
                run["run_id"],
                challenger_id if improved else champion["model_id"],
                {
                    "previous": champion["model_id"],
                    "after_period": run["test_last_period"],
                    "reason": decision_text(decision),
                }
                if improved
                else {"challenger": challenger_id, "reason": decision_text(decision)},
            ),
        ]
        with self.store.writer() as connection:
            self.store.save(connection, rows)
        return LearningUpdate(
            "promoted" if improved else "retained",
            decision_text(decision),
            (run["cause"],),
            made,
            run_id=run["run_id"],
            decision=report["decision"],
        )

    def block(self, run: dict) -> dict[str, Scored]:
        """Verified predictions of every model on one run's test rounds, aligned by round."""
        rows: dict[str, list[dict]] = {}
        first, last = int(run["test_first_period"]), int(run["test_last_period"])
        benchmarks = {run["champion_id"], self.champion()["model_id"], self._baseline_id()}
        found = self.store.scoring_rows(
            "evaluated_at IS NOT NULL AND "
            f"(run_id=? OR model_id IN ({','.join('?' * len(benchmarks))}))",
            (run["run_id"], *sorted(benchmarks)),
        )
        # A champion may also have scored rounds here that were not part of the test.
        wanted = {row["period_id"] for row in found if row["model_id"] == run["challenger_id"]}
        for row in found:
            if first <= int(row["period_id"]) <= last and row["period_id"] in wanted:
                rows.setdefault(row["model_id"], []).append(row)
        return {
            model_id: scored(group) for model_id, group in rows.items() if len(group) == len(wanted)
        }


def _early_test(
    name: str, kind: str, index: int, rounds: int, p_value: float, last_period: int
) -> dict:
    level = budget_level(kind, index)
    return {
        "name": name,
        "kind": kind,
        "checkpoint": index,
        "rounds": rounds,
        "level": level,
        "p_value": p_value,
        "found": bool(p_value <= level),
        "last_period": str(last_period),
    }


def _causes(tests: list[dict]) -> list[str]:
    return [
        f"{test['name']}: {'; '.join(test['systematic']).lower()}"
        if test["kind"] == "review"
        else test["name"]
        for test in tests
        if test["found"]
    ]


def worse_than_stated(data: Scored) -> float:
    """One-sided p-value that log loss is above what the model's own probabilities imply."""
    from scipy.stats import norm

    chances = np.maximum(data.probabilities["number"], 1e-12)
    logs = -np.log(chances)
    expected = (chances * logs).sum(axis=1)
    variance = (chances * logs**2).sum(axis=1) - expected**2
    excess = (log_losses(chances, data.actual["number"]) - expected).sum()
    if variance.sum() <= 1e-9:
        return 1.0
    return float(norm.sf(excess / math.sqrt(variance.sum())))


def decision_text(decision: dict) -> str:
    fit = (
        f"On {decision['rounds']:,} rounds neither model had seen, the challenger fitted the "
        f"results {times(decision['times_better'])} times as well as the champion; "
        f"{decision['required_times_better']:,.0f} times is required."
    )
    if decision["improved"]:
        return f"Challenger promoted. {fit}"
    if not decision.get("eligible_for_promotion", True):
        fit += " No model passed the earlier overfitting screen."
    elif decision.get("beats_champion") and not decision.get("beats_equal_chances"):
        fit += " The challenger did not establish a meaningful advantage over equal chances."
    elif decision["times_better"] >= decision["required_times_better"]:
        fit += " The average gain per round was too small or too uncertain."
    return f"Champion kept. {fit}"


def times(value: float) -> str:
    if value >= 1e6:
        return "over a million"
    return f"{value:,.0f}" if value >= 100 else f"{value:.2g}"

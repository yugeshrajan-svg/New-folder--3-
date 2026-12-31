"""Read-only data for the floating desktop research dashboard."""

from __future__ import annotations

from dataclasses import dataclass, field
from threading import Lock
from time import monotonic

from .database import HistoryRepository
from .domain import ResultRecord
from .feedback_verification import audit
from .feedback_verification import summary as review_summary
from .learning_metrics import LABELS, REFERENCE, TARGETS, scored, target_calibration, target_scores
from .learning_models import EQUAL_CHANCES
from .learning_report import model_title
from .model_registry import registry_status
from .round_estimates import read_estimates
from .self_learning import LearningError, LearningUpdate, SelfLearning, training_sequence
from .sessions import SessionStore
from .sessions import is_active as session_is_active
from .training_jobs import HELD_STATES, job_recovery, job_state

_CHANCES = {
    target: dict(zip(LABELS[target], map(float, REFERENCE[target]), strict=True))
    for target in TARGETS
}
_ACTIVE_JOBS = {"running", "pausing", "stopping", "saving", "limiting"} | HELD_STATES
_INTERRUPTED_JOBS = {"recoverable", "failed", "lost"}
# After a new round the status below the prediction waits at most this long for it.
PREVIEW_FIRST_SECONDS = 10.0


@dataclass(frozen=True, slots=True)
class FloatingSnapshot:
    record_count: int
    recent_results: tuple[ResultRecord, ...]
    newly_collected: int
    last_sync: str | None
    collection_errors: tuple[str, ...]
    champion: str | None
    model_version: int | None
    training_status: str
    training_detail: str
    registered_models: int
    available_models: int
    eligible_models: int
    accuracy: dict[str, dict]
    calibration: dict[str, dict]
    last_training: str | None
    next_trigger: str
    recent_evaluations: tuple[dict, ...]
    theoretical_chances: dict[str, dict[str, float]]
    verification: dict = field(default_factory=dict)
    review: dict | None = None
    current_estimate: dict | None = None
    estimate_history: tuple[dict, ...] = ()
    consecutive: int = 0
    champion_id: str | None = None
    preview_mode: bool = False
    preview: dict = field(default_factory=dict)

    @property
    def latest_result(self) -> ResultRecord | None:
        return self.recent_results[0] if self.recent_results else None

    @property
    def shows_equal_chances(self) -> bool:
        return (
            not self.preview_mode
            and self.latest_result is not None
            and (self.champion_id or "").rpartition("-v")[0] == EQUAL_CHANCES
        )


class FloatingResearchReader:
    """Cache expensive reads until the saved history or research archive changes."""

    def __init__(self, repository: HistoryRepository):
        self.repository = repository
        self.learning = SelfLearning(repository)
        self._sessions = SessionStore(repository)
        self._lock = Lock()
        self._history_key = self._sync_key = self._plan_key = self._score_key = None
        self._recent_results: tuple[ResultRecord, ...] = ()
        self._sequence = None
        self._chronology_error = ""
        self._sync: dict = {}
        self._champion: str | None = None
        self._champion_id: str | None = None
        self._model_version: int | None = None
        self._last_training: str | None = None
        self._step = LearningUpdate("waiting", "No history is stored yet.")
        self._registry: list[dict] = []
        self._recent_evaluations: tuple[dict, ...] = ()
        self._accuracy: dict[str, dict] = {}
        self._calibration: dict[str, dict] = {}
        self._verification: dict = {}
        self._review: dict | None = None
        self._status = ("waiting", "", "")
        self._behind_since: float | None = None
        self._fast_key = None
        self._fast_shown = False
        self._fresh_preview: dict = {}

    def _session_active(self, source_id: str) -> bool:
        """True while no research session has ever been tracked for this
        database (installations that have not adopted session tracking are
        unaffected) or the session for ``source_id`` is open and not stale.
        Sessions are saved with the paired game ID, so they are looked up with it."""
        return not self._sessions.exists() or session_is_active(
            self._sessions, source_id, self._sync.get("game_id")
        )

    def _preview_first(self, key) -> bool:
        """After a new round, show its prediction before the slow status is rebuilt.

        Rebuilding the history checks, training plan and scores takes seconds while the
        new round is still being processed, but its prediction is saved within about
        0.3 s. Until the prediction has been shown once, or ``PREVIEW_FIRST_SECONDS``
        have passed, a refresh reads only the newest results and the prediction.
        """
        if self._history_key is None or key == self._history_key or key[0] is None:
            self._behind_since = None
            return False
        if self._behind_since is None:
            self._behind_since = monotonic()
        if key != self._fast_key:
            self._fast_key, self._fast_shown = key, False
        if self._fast_shown or monotonic() - self._behind_since >= PREVIEW_FIRST_SECONDS:
            self._behind_since = None
            return False
        self._recent_results = tuple(self.repository.fetch_records(limit=10, newest_first=True))
        self._fresh_preview = self._preview()
        self._fast_shown = self._fresh_preview.get("state") != "waiting"
        return True

    def _read_history(self, key, exists: bool) -> None:
        if key == self._history_key:
            return
        records = self.repository.fetch_records() if exists else []
        self._recent_results = tuple(reversed(records[-10:]))
        try:
            self._sequence = training_sequence(records)
            self._chronology_error = ""
        except LearningError as error:
            self._sequence = None
            self._chronology_error = str(error)
        self._history_key = key

    def _read_plan(self, key) -> None:
        if key == self._plan_key:
            return
        champion = self.learning.champion()
        model_id = champion["model_id"] if champion else None
        self._champion_id = model_id
        self._champion = model_title(model_id) if model_id else None
        self._model_version, self._last_training = self.learning.store.training_metadata(model_id)
        if self._sequence is None:
            self._step = LearningUpdate("unavailable", self._chronology_error)
            self._registry = registry_status(0)
        else:
            self._step = self.learning.next_step(self._sequence)
            self._registry = registry_status(self.learning.training_size(self._sequence))
        self._plan_key = key

    def _read_scores(self, key) -> None:
        if key == self._score_key:
            return
        store = self.learning.store
        data = scored(store.scoring_rows("evaluated_at IS NOT NULL AND role='champion'"))
        self._accuracy = {}
        for target in TARGETS:
            correct = int((data.predicted[target] == data.actual[target]).sum())
            scores = target_scores(data, target)
            self._accuracy[target] = {
                "evaluated": len(data),
                "correct": correct,
                "incorrect": len(data) - correct,
                "accuracy": correct / len(data) if len(data) else None,
                **{
                    key: scores.get(key)
                    for key in ("log_loss", "chance_log_loss", "brier", "chance_brier")
                },
            }
        self._verification = audit(store)
        self._review = review_summary(next(iter(store.reviews(1)), None))
        self._calibration = {target: target_calibration(data, target) for target in TARGETS}
        self._recent_evaluations = tuple(
            {**row, "title": model_title(row["model_id"])} for row in store.recent_simulations()
        )
        self._score_key = key

    def _training_status(self, automatic: bool) -> tuple[str, str, str]:
        job = self.learning.work.latest(read_only=True)
        state = job_state(job)
        step = self._step
        if state in _ACTIVE_JOBS | _INTERRUPTED_JOBS:
            detail = (job.get("result") or {}).get("message") or job["stage"]
            if state == "running" and job["total"]:
                detail = f"{detail} · {job['done']:,}/{job['total']:,}"
        else:
            state, detail = step.status, step.message

        if job_recovery(job) and (job["manual"] or automatic):
            trigger = "Continue the interrupted training job."
        elif not automatic:
            trigger = "Automatic retraining is off."
        elif state in HELD_STATES:
            trigger = "Resume the held training job."
        elif state in _ACTIVE_JOBS:
            trigger = "After this job finishes."
        elif state in _INTERRUPTED_JOBS:
            trigger = "Start training to continue."
        else:
            trigger = step.message
        return state, detail, trigger

    def read(self) -> FloatingSnapshot:
        """Take a snapshot in a background worker, without scheduling or training."""
        with self._lock:
            try:
                file = self.repository.path.stat()
            except FileNotFoundError:
                file = None
            identity = (file.st_dev, file.st_ino) if file else None
            count, revision = self.repository.collection_revision() if file else (0, (0, 0))
            if (identity, revision) != self._sync_key:
                self._sync = self.repository.integration_status()
                self._sync_key = identity, revision
            preview_mode = self.learning.store.preview_mode()
            if preview_mode and self._preview_first((identity, count)):
                return self._snapshot(count, preview_mode, self._fresh_preview)
            self._read_history((identity, count), file is not None)
            event, prediction, evaluated, automatic, interval = (
                self.learning.store.monitoring_revision()
            )
            self._read_plan((identity, count, event, interval))
            self._read_scores((identity, prediction, evaluated, event))
            self._status = self._training_status(automatic)
            return self._snapshot(count, preview_mode, self._preview() if preview_mode else {})

    def _snapshot(self, count: int, preview_mode: bool, preview: dict) -> FloatingSnapshot:
        """The cached status with the newest results and prediction."""
        state, detail, trigger = self._status
        sync = self._sync["last_sync"]
        eligible = sum(row["status"] == "active" for row in self._registry)
        current, history = None, ()
        if self._recent_results:
            current, history = read_estimates(
                self.learning.store,
                self._recent_results[0].period_id,
                session_active=self._session_active,
            )
            if (
                not self._verification.get("verified")
                or self._sequence is None
                or (current and current["model_id"] != self._champion_id)
            ):
                current = None
        consecutive = (
            self._sequence.items[-1].position_in_segment + 1
            if self._sequence and self._sequence.items
            else 0
        )
        return FloatingSnapshot(
            preview_mode=preview_mode,
            preview=preview,
            current_estimate=current,
            estimate_history=history,
            consecutive=consecutive,
            champion_id=self._champion_id,
            record_count=count,
            recent_results=self._recent_results,
            newly_collected=sync["inserted"] if sync else 0,
            last_sync=sync["synchronized_at"] if sync else None,
            collection_errors=tuple(row["message"] for row in self._sync["recent_errors"]),
            champion=self._champion,
            model_version=self._model_version,
            training_status=state,
            training_detail=detail,
            registered_models=len(self._registry),
            available_models=sum(row["status"] != "not installed" for row in self._registry),
            eligible_models=eligible if self._sequence is not None else 0,
            accuracy=self._accuracy,
            calibration=self._calibration,
            last_training=self._last_training,
            next_trigger=trigger,
            recent_evaluations=self._recent_evaluations,
            theoretical_chances=_CHANCES,
            verification=self._verification,
            review=self._review,
        )

    def _preview(self) -> dict:
        from .research_preview import read_snapshot

        latest = self._recent_results[0].period_id if self._recent_results else None
        return read_snapshot(
            self.learning.store, latest, session_active=self._session_active
        )

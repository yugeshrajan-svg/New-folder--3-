"""Shared entry point for imports, desktop scheduling and offline workers."""

from __future__ import annotations

from dataclasses import dataclass

from .database import HistoryRepository
from .feature_store import FeatureStore, FeatureUpdate
from .self_learning import LearningError, LearningUpdate
from .training_jobs import HELD_STATES, job_recovery, job_state
from .training_worker import TrainingService


@dataclass(frozen=True)
class TrainingState:
    features: FeatureUpdate
    learning: LearningUpdate
    automatic: bool
    job: dict | None = None

    @property
    def recovery(self) -> bool:
        return bool(job_recovery(self.job) and (self.job["manual"] or self.automatic))

    @property
    def blocked(self) -> bool:
        state = job_state(self.job)
        return state in HELD_STATES or (state in {"failed", "lost"} and not self.recovery)

    @property
    def scheduled(self) -> bool:
        if self.features.status == "failed" or self.learning.status == "failed":
            return False
        if self.blocked:
            return False
        return self.recovery or (self.automatic and self.learning.status == "due")


class TrainingController:
    """Call refresh after a committed batch, or tick from a background scheduler."""

    def __init__(self, repository: HistoryRepository):
        self.features = FeatureStore(repository)
        self.worker = TrainingService(repository)

    def refresh(self, *, trigger="scheduler", duplicates=0, conflicts=0) -> TrainingState:
        features = self.features.update(
            trigger=trigger,
            duplicates=duplicates,
            conflicts=conflicts,
            log_unchanged=trigger == "import",
        )
        learning = self.worker.learning
        update = learning.observe()
        if update.status == "failed":
            return TrainingState(features, update, False)
        try:
            automatic = learning.store.automatic()
            job = self.worker.file.latest()
        except Exception as exc:
            # A settings read must never make a committed import look lost.
            return TrainingState(features, LearningUpdate("failed", str(exc)), False)
        return TrainingState(features, update, automatic, job)

    def tick(self, **options) -> LearningUpdate:
        return self.run(manual=False, **options)

    def control(self, action: str, job_id: int | None = None) -> dict | None:
        return self.worker.file.request_control(action, job_id)

    def rollback(self, expected: str | None = None) -> dict:
        return self.worker.learning.rollback(expected)

    def run(self, *, manual=True, resume=False, **options) -> LearningUpdate:
        """Wait for the worker. Recheck the schedule before claiming a job."""
        if not self.worker.repository.path.is_file():
            raise LearningError(f"Database not found: {self.worker.repository.path}")
        state = self.refresh(trigger="manual" if manual else "scheduler")
        if state.features.status == "failed":
            raise LearningError(state.features.message)
        if state.learning.status == "failed":
            raise LearningError(state.learning.message)
        if not manual and not state.scheduled:
            held = job_state(state.job)
            if state.blocked:
                return LearningUpdate(
                    "waiting", f"Training is {held}. Start or resume it when ready."
                )
            if not state.automatic:
                return LearningUpdate("waiting", "Automatic training is disabled.")
            return state.learning
        return self.worker.run(
            manual=manual,
            resume=resume,
            recover=not manual and state.recovery,
            **options,
        )

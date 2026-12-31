"""Authorized historical intake and offline research status for local adapters."""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from itertools import islice
from threading import Lock
from typing import Protocol

from .database import BatchIdentityConflict, DatabaseError, HistoryRepository
from .domain import HistoricalBatch, history_identifier
from .importers import MAX_ROWS, canonical_header, parse_rows
from .learning_metrics import performance, scored
from .learning_models import EQUAL_CHANCES
from .learning_report import DISCLAIMER, model_title, reliability
from .research_sequence import build_sequence
from .round_estimates import record_next
from .self_learning import SelfLearning
from .service import ImportOutcome, ImportService, ValidationFailed
from .training_controller import TrainingController
from .training_jobs import job_state

_LOG = logging.getLogger(__name__)
SYNC_ERRORS = {
    "validation": "The batch did not contain valid completed history.",
    "partial": "Invalid rows were rejected. Valid rows were synchronized.",
    "identity": "The batch ID was previously used for different content.",
    "storage": "The batch could not be saved. Check the database and retry.",
    "integrity": "The database failed its integrity check.",
    "analysis": "History was saved. Feature or research refresh needs attention.",
    "training": "History was saved. Automatic training could not run.",
    "backup": "History was saved. The automatic backup needs attention.",
    "transport": "A local connection request was rejected. Check the pairing and payload.",
}


@dataclass(frozen=True, slots=True)
class SourceAuthorization:
    """A local caller's grant for one named source, optionally scoped to a game."""

    source_id: str
    name: str
    authorized: bool
    game_id: str | None = None

    def __post_init__(self) -> None:
        history_identifier(self.source_id, "Source ID")
        if self.game_id is not None:
            history_identifier(self.game_id, "Game ID")
        if not isinstance(self.name, str) or not self.name.strip() or len(self.name) > 4096:
            raise ValueError("Source name must be 1–4,096 characters.")


def source_identifier(namespace: str, scope: str) -> str:
    """Derive a stable source ID without storing a complete authorized URL in it."""
    return f"{namespace}-{hashlib.sha256(scope.encode('utf-8')).hexdigest()[:24]}"


class HistoryReceiver:
    """Single intake path for authorized, completed results from local adapters.

    ``session_gate``, if given, is called with no arguments before anything
    else on every ``receive()``; a stopped research session returning False
    rejects the batch outright, before any row is parsed or written. It is
    optional and defaults to always-allowed, so every existing caller that
    constructs a ``HistoryReceiver`` for something other than a live, session-
    tracked collection (a CSV import, ``collect()``'s generic adapters) is
    completely unaffected.
    """

    def __init__(
        self,
        repository: HistoryRepository,
        authorization: SourceAuthorization,
        *,
        session_gate: Callable[[], bool] | None = None,
    ):
        if authorization.authorized is not True:
            raise PermissionError("Confirm that you may collect this history first.")
        self.repository = repository
        self.authorization = authorization
        self.service = ImportService(repository)
        self._session_gate = session_gate
        self._status_lock = Lock()
        self._prediction_lock = Lock()
        self._status_revision: tuple[int, tuple[int, int]] | None = None
        self._status_snapshot: dict = {}
        self._prediction_reader = None

    def prediction_status(self) -> dict:
        """A source-scoped, secret-free prediction view for the paired extension."""
        from .floating_research import FloatingResearchReader
        from .prediction_view import prediction_payload, waiting_reason

        with self._prediction_lock:
            # The public preview is already stored and source-scoped. Reading it
            # must not rebuild the unrelated champion dashboard and its reviews
            # on every history change. That work can exceed Chrome's deadline.
            store = SelfLearning(self.repository).store
            if store.preview_mode():
                from .research_preview import read_snapshot

                latest = self.repository.fetch_records(limit=1, newest_first=True)
                return read_snapshot(
                    store,
                    latest[0].period_id if latest else None,
                    source_id=self.authorization.source_id,
                )
            if self._prediction_reader is None:
                self._prediction_reader = FloatingResearchReader(self.repository)
            snapshot = self._prediction_reader.read()
            if snapshot.preview_mode:
                from .research_preview import read_snapshot

                return read_snapshot(
                    self._prediction_reader.learning.store,
                    snapshot.latest_result.period_id if snapshot.latest_result else None,
                    source_id=self.authorization.source_id,
                )
            current = snapshot.current_estimate
            if current and current.get("source_id") != self.authorization.source_id:
                current = None
            latest = snapshot.latest_result.period_id if snapshot.latest_result else None
            view = prediction_payload(latest, current)
            view["reason"] = (
                "Waiting for the matching result."
                if view["state"] == "ready"
                else waiting_reason(snapshot)
            )
            return view

    def sync_status(self) -> dict:
        """Read the current history summary and only this paired source's sync metadata."""
        with self._status_lock:
            revision = self.repository.collection_revision()
            if revision != self._status_revision:
                # History is append-only. Unchanged row counts need no gap rescan.
                if self._status_revision is None or revision[0] != self._status_revision[0]:
                    database = self.repository.status()
                    missing = database.missing_periods
                    self._status_snapshot.update(
                        database_count=database.records,
                        latest_completed_period=database.latest_completed_period,
                        missing_periods=missing if missing < 2**53 else str(missing),
                    )
                sync = self.repository.integration_status(source_id=self.authorization.source_id)
                latest = sync["last_sync"]
                last_success = latest["synchronized_at"] if latest else None
                failure = sync["last_error"]
                self._status_snapshot.update(
                    last_successful_sync=last_success,
                    sync_error=(
                        SYNC_ERRORS.get(failure["kind"])
                        if failure and (not last_success or failure["occurred_at"] > last_success)
                        else None
                    ),
                )
                self._status_revision = revision
            return dict(self._status_snapshot)

    def record_error(self, kind: str) -> None:
        message = SYNC_ERRORS[kind]
        try:
            self.repository.record_sync_error(self.authorization.source_id, kind, message)
        except (DatabaseError, OSError, sqlite3.Error):
            _LOG.warning("Could not write the local synchronization event. %s", message)

    def check_connection(self) -> None:
        try:
            self.repository.check_receiver_integrity()
        except (DatabaseError, OSError, sqlite3.Error):
            self.record_error("integrity")
            raise
        saved = self.repository.integration_status()["game_id"]
        if saved is not None and saved != self.authorization.game_id:
            self.record_error("validation")
            raise ValueError("Use the game ID already paired with this database.")

    def _rows(self, rows: Iterable[Mapping]):
        for raw in rows:
            if not isinstance(raw, Mapping):
                yield raw
                continue
            row = {}
            for key, value in raw.items():
                canonical = canonical_header(key) if isinstance(key, str) else key
                if canonical in {"game_id", "source_id"}:
                    if value != getattr(self.authorization, canonical):
                        raise ValueError("Row provenance does not match the authorized source.")
                elif canonical != "data_source":
                    row[key] = value
            yield row

    def _show_next(self, identity: HistoricalBatch) -> None:
        """Predict the next round first, so the display does not wait for the checks."""
        from .research_preview import record_shown

        try:
            record_shown(
                SelfLearning(self.repository).store, identity, session_active=self._session_gate
            )
        except Exception:
            # The same forecast is tried again after the checks, which reports the reason.
            _LOG.exception("Could not prepare the early research preview")

    def receive(
        self,
        batch: HistoryBatch,
        *,
        naive_timezone: str = "UTC",
        desktop_schedules: bool = False,
    ) -> ImportOutcome:
        """Save valid rows and refresh derived history. Desktop callers schedule through the UI."""
        if self._session_gate is not None and not self._session_gate():
            raise PermissionError(
                "The research session is stopped; new collection is not accepted."
            )
        try:
            source = self.authorization
            if batch.game_id is not None and batch.game_id != source.game_id:
                raise ValueError("Batch game ID does not match the authorized game.")
            if batch.source_id is not None and batch.source_id != source.source_id:
                raise ValueError("Batch source ID does not match the authorized source.")
            identity = HistoricalBatch(source.source_id, batch.collected_at, source.game_id)
            rows = batch.rows
            if batch.batch_id is not None:
                rows = list(islice(rows, MAX_ROWS + 1))
                if len(rows) > MAX_ROWS:
                    raise ValueError(f"A batch can contain at most {MAX_ROWS:,} rows.")
                # A retry must preserve the collection stamp and the submitted rows.
                serialized = json.dumps(
                    [
                        source.game_id,
                        source.source_id,
                        identity.collected_at.isoformat(),
                        rows,
                    ],
                    sort_keys=True,
                    allow_nan=False,
                    separators=(",", ":"),
                )
                identity = replace(
                    identity,
                    batch_id=batch.batch_id,
                    payload_sha256=hashlib.sha256(serialized.encode("utf-8")).hexdigest(),
                )
            report = parse_rows(
                self._rows(rows),
                source_name=source.name,
                naive_timezone=naive_timezone,
                collection_timestamp=identity.collected_at,
            )
            if not report.records:
                raise ValidationFailed(report)
            outcome = self.service.commit(
                report,
                source_name=source.name,
                allow_partial=True,
                historical_batch=replace(identity, invalid_rows=report.invalid_rows),
                after_save=lambda: self._show_next(identity),
            )
        except BatchIdentityConflict:
            self.record_error("identity")
            raise
        except (ValueError, TypeError, AttributeError):
            self.record_error("validation")
            raise
        except (DatabaseError, OSError, RuntimeError, sqlite3.Error):
            self.record_error("storage")
            raise

        if report.invalid_rows and not outcome.replayed:
            self.record_error("partial")
        if outcome.backup_warning:
            self.record_error("backup")
        if outcome.feature_warning or outcome.learning_warning:
            self.record_error("analysis")
        if outcome.training_due and not desktop_schedules:
            try:
                update = TrainingController(self.repository).tick()
                outcome = replace(outcome, learning_update=update, training_due=False)
            except (DatabaseError, OSError, sqlite3.Error, ValueError):
                self.record_error("training")
                outcome = replace(outcome, learning_warning=SYNC_ERRORS["training"])
        if (
            outcome.insertion.inserted
            and not outcome.replayed
            and not outcome.insertion.conflicts
            and not report.invalid_rows
            and not outcome.feature_warning
            and not outcome.learning_warning
            and outcome.learning_update
            and (outcome.learning_update.verification or {}).get("verified")
        ):
            try:
                record_next(
                    SelfLearning(self.repository), identity, session_active=self._session_gate
                )
            except Exception:
                # A model failure must not cause Chrome to resubmit a committed batch.
                _LOG.exception("Could not prepare the next research estimate")
                self.record_error("analysis")
                outcome = replace(outcome, learning_warning="History saved. Estimate unavailable.")
        # Preview is independent of champion qualification and validation evidence.
        preview_store = None
        try:
            from .research_preview import match_results, record_round_failure
            from .research_preview import record_next as record_preview

            preview_store = SelfLearning(self.repository).store
            match_results(preview_store)
            if (
                outcome.insertion.inserted
                and not outcome.replayed
                and preview_store.preview_mode()
            ):
                reason = record_preview(preview_store, identity, session_active=self._session_gate)
                if reason:
                    outcome = replace(
                        outcome,
                        learning_warning=reason,
                    )
        except Exception as exc:
            _LOG.exception("Could not update the prospective research preview")
            if preview_store is not None:
                try:
                    record_round_failure(
                        preview_store, f"Research inference unavailable: {exc}"
                    )
                except Exception:
                    _LOG.exception("Could not persist the research inference failure")
            outcome = replace(
                outcome,
                learning_warning=f"Research inference unavailable: {exc}",
            )
        return outcome


@dataclass(frozen=True, slots=True)
class HistoryBatch:
    rows: Iterable[Mapping]
    collected_at: datetime  # with a time zone
    game_id: str | None = None
    source_id: str | None = None
    batch_id: str | None = None


class HistorySource(Protocol):
    """A page or file with finished rounds that the user is allowed to collect."""

    name: str
    authorized: bool  # true only after the user confirmed their permission

    def read(self) -> HistoryBatch | None:
        """Finished rounds already visible to the user, or None when there is nothing new."""


def collect(
    source: HistorySource, repository: HistoryRepository, *, naive_timezone: str = "UTC"
) -> ImportOutcome | None:
    """Store one batch through the normal validation, duplicate check and backup."""
    if not source.authorized:
        raise PermissionError("Confirm that you may collect this history first.")
    batch = source.read()
    if batch is None or not batch.rows:
        return None
    receiver = HistoryReceiver(
        repository,
        SourceAuthorization(
            getattr(source, "source_id", None) or source_identifier("local", source.name),
            source.name,
            source.authorized,
            getattr(source, "game_id", None),
        ),
    )
    return receiver.receive(batch, naive_timezone=naive_timezone)


@dataclass(frozen=True, slots=True)
class DashboardState:
    """Research status for a small always-visible view. It holds no forecast."""

    record_count: int
    latest_period: str | None
    missing_periods: int
    champion: str | None
    evaluated_rounds: int
    reliability: str
    training: str  # "running", "due" or "waiting"
    training_message: str
    disclaimer: str = DISCLAIMER
    latest_result: dict | None = None
    newly_imported: int = 0
    duplicates_rejected: int = 0
    conflicting_records: int = 0
    last_sync: dict | None = None
    last_error: dict | None = None
    eligible_training_records: int = 0
    automatic_retraining: bool = False


def dashboard_state(repository: HistoryRepository) -> DashboardState:
    """Only reads; cheap enough to refresh after every import."""
    sequence = build_sequence(repository.fetch_records(), order="period")
    learning = SelfLearning(repository)
    champion = learning.champion()
    rows = (
        learning.store.scoring_rows("evaluated_at IS NOT NULL AND role='champion'")
        if champion
        else []
    )
    verdict = "Nothing evaluated yet"
    if rows:
        only_reference = {row["model_name"] for row in rows} == {EQUAL_CHANCES}
        verdict = reliability(performance(scored(rows)), reference=only_reference)["verdict"]
    step = learning.next_step(sequence)
    job = learning.work.latest()
    status = job_state(job)
    last = sequence.records[-1] if sequence.records else None
    sync = repository.integration_status(last.period_id if last else None)
    metrics = repository.metrics()
    return DashboardState(
        record_count=len(sequence.items),
        latest_period=sequence.records[-1].period_id if sequence.records else None,
        missing_periods=sequence.missing_periods,
        champion=model_title(champion["model_id"]) if champion else None,
        evaluated_rounds=len(rows),
        reliability=verdict,
        training=status if status in {"running", "paused", "stopped", "limited"} else step.status,
        training_message=job["stage"] if status == "running" else step.message,
        latest_result={
            "period_id": last.period_id,
            "number": last.number,
            "colour": last.colour,
            "size": last.size,
            "collection_timestamp": last.collection_timestamp,
            **(sync["latest_origin"] or {}),
        }
        if last
        else None,
        newly_imported=sync["last_sync"]["inserted"] if sync["last_sync"] else 0,
        duplicates_rejected=metrics.duplicates_rejected,
        conflicting_records=metrics.conflicting_records,
        last_sync=sync["last_sync"],
        last_error=sync["last_error"],
        eligible_training_records=learning.training_size(sequence),
        automatic_retraining=learning.store.automatic(),
    )

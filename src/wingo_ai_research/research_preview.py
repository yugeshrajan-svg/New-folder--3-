"""Prospective, unvalidated research estimates, isolated from champion evidence.

Predictions and outcomes are append-only. Reads never run inference or backfill a
forecast. The selected checkpoint is pinned; other eligible families are scored
in the background without changing promotion, validation, or training settings.
"""

from __future__ import annotations

import json
import logging
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Lock

import numpy as np

from .domain import HistoricalBatch
from .feature_engine import MAX_CONTEXT, MAX_LAG
from .learning_metrics import LABELS, TARGETS
from .learning_models import next_inputs
from .learning_store import LearningStore
from .periods import period_distance
from .round_estimates import MAX_AGE, next_period
from .self_learning import training_sequence

MODEL_ID = "selected_features-v4"
MODEL_NAME = "Selected Features"
MODEL_VERSION = 4
NOTICE = "Research Preview · Unvalidated model estimates"
_LOG = logging.getLogger(__name__)
_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="research-preview")
_JOBS: dict[str, Future] = {}
_JOB_LOCK = Lock()
_FAILURE_KEY = "research_preview_failure"


def _exists(connection) -> bool:
    return bool(
        connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='preview_forecasts'"
        ).fetchone()
    )


def initialize(store: LearningStore) -> None:
    store.initialize()
    with store.writer() as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("""CREATE TABLE IF NOT EXISTS preview_forecasts (
            id INTEGER PRIMARY KEY,
            source_id TEXT NOT NULL, game_id TEXT NOT NULL,
            period_id TEXT NOT NULL, after_period TEXT NOT NULL REFERENCES results(period_id),
            model_id TEXT NOT NULL REFERENCES learning_models(model_id),
            past_results INTEGER NOT NULL, input_snapshot TEXT NOT NULL,
            number_probabilities TEXT NOT NULL, colour_probabilities TEXT NOT NULL,
            size_probabilities TEXT NOT NULL,
            predicted_number INTEGER NOT NULL CHECK(predicted_number BETWEEN 0 AND 9),
            predicted_colour TEXT NOT NULL, predicted_size TEXT NOT NULL,
            estimated_at TEXT NOT NULL, expires_at TEXT NOT NULL,
            UNIQUE(source_id, game_id, model_id, period_id)
        )""")
        connection.execute("""CREATE TABLE IF NOT EXISTS preview_outcomes (
            prediction_id INTEGER PRIMARY KEY REFERENCES preview_forecasts(id),
            actual_number INTEGER NOT NULL, actual_colour TEXT NOT NULL, actual_size TEXT NOT NULL,
            number_correct INTEGER NOT NULL CHECK(number_correct IN (0,1)),
            colour_correct INTEGER NOT NULL CHECK(colour_correct IN (0,1)),
            size_correct INTEGER NOT NULL CHECK(size_correct IN (0,1)),
            evaluated_at TEXT NOT NULL
        )""")
        for table in ("preview_forecasts", "preview_outcomes"):
            for action in ("UPDATE", "DELETE"):
                connection.execute(
                    f"CREATE TRIGGER IF NOT EXISTS {table}_no_{action.lower()} BEFORE {action} "
                    f"ON {table} BEGIN SELECT RAISE(ABORT, 'Preview records are permanent'); END"
                )
        connection.execute("""CREATE TRIGGER IF NOT EXISTS preview_forecasts_no_replace
            BEFORE INSERT ON preview_forecasts WHEN EXISTS (
                SELECT 1 FROM preview_forecasts WHERE source_id=NEW.source_id
                AND game_id=NEW.game_id AND model_id=NEW.model_id AND period_id=NEW.period_id)
            BEGIN SELECT RAISE(IGNORE); END""")
        connection.execute("""CREATE TRIGGER IF NOT EXISTS preview_outcomes_no_replace
            BEFORE INSERT ON preview_outcomes WHEN EXISTS (
                SELECT 1 FROM preview_outcomes WHERE prediction_id=NEW.prediction_id)
            BEGIN SELECT RAISE(IGNORE); END""")
        connection.execute("""CREATE TRIGGER IF NOT EXISTS preview_before_original
            BEFORE INSERT ON preview_forecasts WHEN EXISTS (
                SELECT 1 FROM results WHERE period_id=NEW.period_id)
            BEGIN SELECT RAISE(ABORT, 'Original result already stored'); END""")
        connection.execute("""CREATE TRIGGER IF NOT EXISTS preview_outcomes_match
            BEFORE INSERT ON preview_outcomes WHEN NOT EXISTS (
                SELECT 1 FROM preview_forecasts p JOIN results r ON r.period_id=p.period_id
                JOIN history_record_origin o ON o.period_id=r.period_id
                JOIN history_receipts b ON b.import_run_id=o.import_run_id
                LEFT JOIN result_provenance v ON v.period_id=r.period_id
                WHERE p.id=NEW.prediction_id AND b.source_id=p.source_id
                AND COALESCE(b.game_id,'')=p.game_id
                AND b.collected_at>p.estimated_at
                AND r.imported_at>p.estimated_at
                AND (v.timestamp_kind!='event' OR r.timestamp>p.estimated_at)
                AND r.number=NEW.actual_number AND r.colour=NEW.actual_colour
                AND r.size=NEW.actual_size
                AND NEW.number_correct=(p.predicted_number=r.number)
                AND NEW.colour_correct=(p.predicted_colour=r.colour)
                AND NEW.size_correct=(p.predicted_size=r.size))
            BEGIN SELECT RAISE(ABORT, 'Preview outcome does not match a later original'); END""")


def match_results(store: LearningStore) -> None:
    if not store.exists():
        return
    with store.writer() as connection, connection:
        if not _exists(connection):
            return
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            """INSERT OR IGNORE INTO preview_outcomes
            SELECT p.id, r.number, r.colour, r.size,
                   p.predicted_number=r.number, p.predicted_colour=r.colour,
                   p.predicted_size=r.size, ?
            FROM preview_forecasts p JOIN results r ON r.period_id=p.period_id
            JOIN history_record_origin o ON o.period_id=r.period_id
            JOIN history_receipts b ON b.import_run_id=o.import_run_id
            LEFT JOIN result_provenance v ON v.period_id=r.period_id
            WHERE b.source_id=p.source_id AND COALESCE(b.game_id,'')=p.game_id
              AND b.collected_at>p.estimated_at
              AND r.imported_at>p.estimated_at
              AND (v.timestamp_kind!='event' OR r.timestamp>p.estimated_at)
              AND NOT EXISTS (SELECT 1 FROM preview_outcomes z WHERE z.prediction_id=p.id)
        """,
            (datetime.now(UTC).isoformat(timespec="microseconds"),),
        )


def _context(store: LearningStore, batch: HistoricalBatch):
    if not batch.collected_at <= datetime.now(UTC) < batch.collected_at + MAX_AGE:
        return None, "The original result is outside the 30-second inference freshness window."
    records = store.repository.fetch_records()
    if not records:
        return None, "No original result history is available."
    segment = training_sequence(records).segments[-1][-MAX_CONTEXT:]
    latest = segment[-1].period_id
    target = next_period(latest)
    if target is None:
        return None, "The latest original period cannot have a successor."
    marks = ",".join("?" for _ in segment)
    with store.reader() as connection:
        origins = dict(
            connection.execute(
                "SELECT o.period_id, b.collected_at FROM history_record_origin o "
                "JOIN history_receipts b USING(import_run_id) WHERE b.source_id=? "
                f"AND b.game_id IS ? AND o.period_id IN ({marks})",
                (batch.source_id, batch.game_id, *(r.period_id for r in segment)),
            )
        )
    if origins.get(latest) != batch.collected_at.isoformat(timespec="microseconds"):
        return None, "The latest original result is not from this paired source."
    for offset, record in enumerate(reversed(segment)):
        if record.period_id not in origins:
            segment = segment[len(segment) - offset :]
            break
    if len(segment) < MAX_LAG:
        return None, f"The latest original result has fewer than {MAX_LAG} consecutive rounds."
    return (records, segment, latest, target, next_inputs(segment)), None


def _record(store: LearningStore, batch: HistoricalBatch, context, model_id: str) -> str | None:
    from .advanced_models import pack

    records, segment, latest, target, inputs = context
    metadata = store.models().get(model_id)
    if not metadata:
        return "The Selected Features v4 checkpoint is not available for this original result."
    if int(metadata["training_last_period"] or 0) > int(latest):
        return "The selected checkpoint was trained beyond the latest original result."
    with store.reader() as connection:
        if connection.execute(
            "SELECT 1 FROM preview_forecasts WHERE source_id=? AND game_id=? AND model_id=? "
            "AND period_id=?",
            (batch.source_id, batch.game_id or "", model_id, target),
        ).fetchone():
            return None
    model = store.load_model(model_id)
    if model.family != metadata["model_name"]:
        raise ValueError("Checkpoint family does not match its stored model identity.")
    if model_id == MODEL_ID and (
        metadata["model_name"] != "selected_features" or metadata["model_version"] != 4
    ):
        raise ValueError("Research Preview requires the Selected Features v4 checkpoint.")
    if len(segment) < model.state.get("level", 0):
        return "The selected checkpoint needs more consecutive original rounds."
    distributions = {
        key: np.asarray(value[0], dtype=float) for key, value in model.probabilities(inputs).items()
    }
    for key in TARGETS:
        values = distributions[key]
        if (
            values.shape != (len(LABELS[key]),)
            or not np.isfinite(values).all()
            or (values < 0).any()
            or (values > 1).any()
            or not np.isclose(values.sum(), 1, atol=1e-6, rtol=0)
        ):
            raise ValueError(f"Invalid {key} probability distribution from {model_id}")
    choices = {key: LABELS[key][int(distributions[key].argmax())] for key in TARGETS}
    snapshot = model.snapshot(inputs)
    snapshot["catalogue_values"] = pack(inputs.features[0].astype("<f8", copy=False))
    expiry = batch.collected_at + MAX_AGE
    with store.writer() as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        now = datetime.now(UTC)
        enabled = connection.execute(
            "SELECT value FROM learning_meta WHERE key='research_preview'"
        ).fetchone()
        if now < datetime.fromisoformat(metadata["created_at"]):
            return "The issuance clock precedes this checkpoint’s creation."
        if (
            now >= expiry
            or not enabled
            or enabled[0] != "on"
            or connection.execute("SELECT COUNT(*) FROM results").fetchone()[0] != len(records)
            or connection.execute("SELECT 1 FROM results WHERE period_id=?", (target,)).fetchone()
        ):
            if now >= expiry:
                return "The original result expired before inference completed."
            if not enabled or enabled[0] != "on":
                return "Research Preview was disabled during inference."
            if connection.execute("SELECT COUNT(*) FROM results").fetchone()[0] != len(records):
                return "History changed during inference."
            return None
        connection.execute(
            """INSERT OR IGNORE INTO preview_forecasts (
            source_id, game_id, period_id, after_period, model_id, past_results, input_snapshot,
            number_probabilities, colour_probabilities, size_probabilities,
            predicted_number, predicted_colour, predicted_size, estimated_at, expires_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                batch.source_id,
                batch.game_id or "",
                target,
                latest,
                model_id,
                len(segment),
                json.dumps(snapshot, allow_nan=False),
                *(json.dumps(distributions[key].tolist(), allow_nan=False) for key in TARGETS),
                int(choices["number"]),
                choices["colour"],
                choices["size"],
                now.isoformat(timespec="microseconds"),
                expiry.isoformat(),
            ),
        )
        return None


def _background(store, batch, context):
    latest = {}
    for model_id, metadata in store.models().items():
        name = metadata["model_name"]
        if name not in latest or metadata["model_version"] > latest[name][1]:
            latest[name] = model_id, metadata["model_version"]
    for model_id, _ in latest.values():
        if model_id == MODEL_ID:
            continue
        try:
            if datetime.now(UTC) >= batch.collected_at + MAX_AGE:
                break
            _record(store, batch, context, model_id)
        except Exception:
            _LOG.exception("Research background estimate unavailable for %s", model_id)


def record_failure(store: LearningStore, reason: str) -> None:
    """Persist the precise inference reason without changing preview settings."""
    initialize(store)
    with store.writer() as connection, connection:
        connection.execute(
            "INSERT OR REPLACE INTO learning_meta VALUES (?, ?)",
            (_FAILURE_KEY, reason),
        )


def _clear_failure(store: LearningStore) -> None:
    with store.writer() as connection, connection:
        connection.execute("DELETE FROM learning_meta WHERE key=?", (_FAILURE_KEY,))


def record_next(
    store: LearningStore, batch: HistoricalBatch, *, background=True
) -> str | None:
    match_results(store)
    if not store.preview_mode():
        return None
    initialize(store)
    context, reason = _context(store, batch)
    if reason:
        record_failure(store, reason)
        return reason
    reason = _record(store, batch, context, MODEL_ID)
    if reason:
        record_failure(store, reason)
        return reason
    _clear_failure(store)
    if background:
        key = str(store.repository.path)
        with _JOB_LOCK:
            if key not in _JOBS or _JOBS[key].done():
                _JOBS[key] = _POOL.submit(_background, store, batch, context)
    return None


def wait_for_background(store: LearningStore, timeout=40) -> None:
    with _JOB_LOCK:
        job = _JOBS.get(str(store.repository.path))
    if job is not None:
        job.result(timeout=timeout)


def seed_current(store: LearningStore) -> None:
    """On opt-in, issue only if the last original is still fresh; never backfill."""
    rows = store.repository.fetch_records()
    if not rows:
        return
    sync = store.repository.integration_status(rows[-1].period_id)
    origin, receipt = sync["latest_origin"], sync["last_sync"]
    if not origin or not receipt or receipt["source_id"] != origin["source_id"]:
        return
    record_next(
        store,
        HistoricalBatch(
            source_id=origin["source_id"],
            game_id=origin["game_id"],
            collected_at=datetime.fromisoformat(receipt["collected_at"]),
        ),
    )


def wrong_streaks(rows: list[dict], target: str) -> dict:
    completed, current, previous, longest = [], 0, None, 0
    for row in rows:
        period = row["period_id"]
        if previous is not None and period_distance(previous, period) != 1:
            current = 0  # An unobserved gap does not complete a streak.
        if row[f"{target}_correct"]:
            if current:
                completed.append(current)
            current = 0
        else:
            current += 1
        longest = max(longest, current)
        previous = period
    return dict(
        minimum=min(completed) if completed else None,
        maximum=longest or None,
        average=sum(completed) / len(completed) if completed else None,
        current=current if rows else None,
        completed_runs=len(completed),
        evaluated=len(rows),
    )


def _public(row: dict) -> dict:
    actual = row.get("actual_number") is not None
    probabilities = {}
    for target in TARGETS:
        values = json.loads(row[f"{target}_probabilities"])
        label = str(row[f"predicted_{target}"])
        probabilities[target] = values[LABELS[target].index(label)]
    return dict(
        id=row["id"],
        period_id=row["period_id"],
        number=row["predicted_number"],
        colour=row["predicted_colour"],
        size=row["predicted_size"],
        probabilities=probabilities,
        probability_text={key: f"{value:.2%}" for key, value in probabilities.items()},
        tied={
            key: sum(
                abs(value - probabilities[key]) <= 1e-12
                for value in json.loads(row[f"{key}_probabilities"])
            )
            > 1
            for key in TARGETS
        },
        estimated_at=row["estimated_at"],
        expires_at=row["expires_at"],
        actual={key: row.get(f"actual_{key}") for key in TARGETS},
        status={
            key: ("Correct" if row[f"{key}_correct"] else "Wrong")
            if actual
            else (
                "Pending"
                if datetime.fromisoformat(row["expires_at"]) > datetime.now(UTC)
                else "Expired"
            )
            for key in TARGETS
        },
    )


def read_snapshot(store: LearningStore, latest: str | None, *, source_id=None) -> dict:
    payload = dict(
        mode="research_preview",
        model_name=MODEL_NAME,
        model_version=MODEL_VERSION,
        validation="unvalidated_research",
        notice=NOTICE,
        period_id=next_period(latest) if latest else None,
        after_period=latest,
        number=None,
        colour=None,
        size=None,
        probabilities={},
        state="waiting",
        expires_at=None,
        reason="Waiting for a fresh original result.",
        results=[],
        last_result=None,
        wrong_streaks={key: wrong_streaks([], key) for key in TARGETS},
    )
    if not store.exists() or latest is None:
        return payload
    with store.reader() as connection:
        connection.execute("BEGIN")
        newest = connection.execute(
            "SELECT period_id FROM results ORDER BY LENGTH(LTRIM(period_id,'0')) DESC, "
            "LTRIM(period_id,'0') DESC, period_id DESC LIMIT 1"
        ).fetchone()
        if newest:
            latest = newest[0]
            payload["after_period"] = latest
            payload["period_id"] = next_period(latest)
        if not connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='history_record_origin'"
        ).fetchone():
            return payload
        origin = connection.execute(
            "SELECT b.source_id, COALESCE(b.game_id,'') AS game_id FROM history_record_origin o "
            "JOIN history_receipts b USING(import_run_id) WHERE o.period_id=?",
            (latest,),
        ).fetchone()
        if not origin or (source_id is not None and source_id != origin["source_id"]):
            payload["reason"] = "Waiting for an original result from this paired source."
            return payload
        if not connection.execute(
            "SELECT 1 FROM learning_models WHERE model_id=?", (MODEL_ID,)
        ).fetchone():
            payload["reason"] = (
                "Selected Features v4 checkpoint is not available in this workspace."
            )
            return payload
        if not _exists(connection):
            return payload
        failure = connection.execute(
            "SELECT value FROM learning_meta WHERE key=?", (_FAILURE_KEY,)
        ).fetchone()
        rows = [
            dict(row)
            for row in connection.execute(
                "SELECT p.id, p.period_id, p.after_period, p.estimated_at, p.expires_at, "
                "p.predicted_number, p.predicted_size, p.predicted_colour, p.number_probabilities, "
                "p.size_probabilities, p.colour_probabilities, r.* "
                "FROM preview_forecasts p LEFT JOIN preview_outcomes r "
                "ON r.prediction_id=p.id WHERE p.source_id=? AND p.game_id=? AND p.model_id=? "
                "ORDER BY LENGTH(p.period_id), p.period_id, p.id",
                (origin["source_id"], origin["game_id"], MODEL_ID),
            )
        ]
        rows.sort(key=lambda row: (int(row["period_id"]), row["id"]))
        current = next(
            (
                row
                for row in reversed(rows)
                if row["period_id"] == payload["period_id"]
                and row["after_period"] == latest
                and row["actual_number"] is None
            ),
            None,
        )
        resolved = [row for row in rows if row["actual_number"] is not None]
        payload["results"] = [_public(row) for row in reversed(rows[-10:])]
        payload["last_result"] = _public(resolved[-1]) if resolved else None
        payload["wrong_streaks"] = {key: wrong_streaks(resolved, key) for key in TARGETS}
        if current:
            payload.update(
                {
                    key: value
                    for key, value in _public(current).items()
                    if key not in ("actual", "status")
                }
            )
            payload["snapshot_id"] = current["id"]
            active = datetime.fromisoformat(current["expires_at"]) > datetime.now(UTC)
            payload["state"] = "ready" if active else "expired"
            payload["reason"] = (
                "Waiting for the matching original result."
                if active
                else "Estimate expired · awaiting a fresh original result."
            )
        elif failure:
            payload["reason"] = failure[0]
        return payload

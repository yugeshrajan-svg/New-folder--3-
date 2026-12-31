"""Prospective, unvalidated research estimates, isolated from champion evidence.

Predictions and outcomes are append-only. Reads never run inference or backfill a
forecast. The selected checkpoint is pinned; other eligible families are scored
in the background without changing promotion, validation, or training settings.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Lock

import numpy as np

from . import live_bayesian, method_comparison
from .domain import HistoricalBatch
from .feature_engine import MAX_CONTEXT, MAX_LAG
from .learning_metrics import LABELS, REFERENCE, TARGETS
from .learning_models import family_of, next_inputs
from .learning_store import LearningStore
from .periods import period_distance
from .round_estimates import MAX_AGE, next_period
from .self_learning import training_sequence

MODEL_ID = "selected_features-v4"
MODEL_NAME = "Selected Features"
MODEL_VERSION = 4
NOTICE = "Research Preview · Unvalidated model estimates"
# The user's pick for each category: the family with the shortest losing streaks in the
# live rounds seen by 2026-12-21. A walk-forward check found no pick better than chance.
CATEGORY_PICKS = {
    "colour": live_bayesian.NAME,
    "size": live_bayesian.NAME,
    "number": "size_pattern",
}
CATEGORY_NAME = "One model per category"
_LOG = logging.getLogger(__name__)
_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="research-preview")
_JOBS: dict[str, Future] = {}
_JOB_LOCK = Lock()
_FAILURE_KEY = "research_preview_failure"
# In the "both" view Selected Features v4 keeps its own reason, apart from the
# per-category models' reason under _FAILURE_KEY.
_V4_FAILURE_KEY = "research_preview_failure_selected_features"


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


def _newest_versions(store) -> dict[str, str]:
    newest = {}
    for model_id, metadata in store.models().items():
        name, version = metadata["model_name"], metadata["model_version"]
        if name not in newest or version > newest[name][1]:
            newest[name] = model_id, version
    return {name: model_id for name, (model_id, _) in newest.items()}


def _background(store, batch, context):
    try:
        live_bayesian.record(store, batch, context, batch.collected_at + MAX_AGE)
    except Exception:
        _LOG.exception("Live Bayesian estimate unavailable")
    latest = _newest_versions(store)
    # Picks shown per category go first, so they appear as early in the round as possible.
    picks = set(CATEGORY_PICKS.values())
    for name in sorted(latest, key=lambda name: name not in picks):
        model_id = latest[name]
        if model_id == MODEL_ID:
            continue
        try:
            if datetime.now(UTC) >= batch.collected_at + MAX_AGE:
                break
            _record(store, batch, context, model_id)
        except Exception:
            _LOG.exception("Research background estimate unavailable for %s", model_id)


def record_failure(store: LearningStore, reason: str, *, key: str = _FAILURE_KEY) -> None:
    """Persist the precise inference reason without changing preview settings."""
    initialize(store)
    with store.writer() as connection, connection:
        connection.execute(
            "INSERT OR REPLACE INTO learning_meta VALUES (?, ?)",
            (key, reason),
        )


def record_round_failure(store: LearningStore, reason: str) -> None:
    """A reason that stops every model this round: in "both", both panes show it."""
    record_failure(store, reason)
    if store.preview_view() == "both":
        record_failure(store, reason, key=_V4_FAILURE_KEY)


def _clear_failure(store: LearningStore, *, key: str = _FAILURE_KEY) -> None:
    with store.writer() as connection, connection:
        connection.execute("DELETE FROM learning_meta WHERE key=?", (key,))


def _v4_outcome(store: LearningStore, reason: str | None) -> None:
    """In "both", v4's own reason goes only to the v4 pane."""
    if reason:
        record_failure(store, reason, key=_V4_FAILURE_KEY)
    else:
        _clear_failure(store, key=_V4_FAILURE_KEY)


def record_next(
    store: LearningStore,
    batch: HistoricalBatch,
    *,
    background=True,
    session_active: Callable[[], bool] | None = None,
) -> str | None:
    """``session_active``, if given, is called with no arguments before anything
    else; a stopped research session returning False skips the preview entirely.
    It is optional and defaults to always-allowed, so every existing caller is
    unaffected."""
    if session_active is not None and not session_active():
        return None
    match_results(store)
    if not store.preview_mode():
        return None
    initialize(store)
    context, reason = _context(store, batch)
    if reason:
        record_round_failure(store, reason)
        return reason
    reason = _record(store, batch, context, MODEL_ID)
    both = store.preview_view() == "both"
    if both:
        _v4_outcome(store, reason)
    if reason:
        if not both:
            record_failure(store, reason)
        return reason
    if store.preview_view() not in ("per_category", "both"):  # Those keep their models' reason.
        _clear_failure(store)
    if background:
        key = str(store.repository.path)
        with _JOB_LOCK:
            if key not in _JOBS or _JOBS[key].done():
                _JOBS[key] = _POOL.submit(_background, store, batch, context)
    return None


def record_shown(
    store: LearningStore,
    batch: HistoricalBatch,
    *,
    session_active: Callable[[], bool] | None = None,
) -> None:
    """Issue only what the display shows, straight after a result is saved. ``record_next``
    still runs after the slower checks and adds the other models."""
    if (session_active is not None and not session_active()) or not store.preview_mode():
        return
    match_results(store)
    initialize(store)
    context, reason = _context(store, batch)
    both = store.preview_view() == "both"
    if reason and both:
        record_failure(store, reason, key=_V4_FAILURE_KEY)
    # "both" shows the per-category models too; v4 follows straight after, below.
    per_category = both or store.preview_view() == "per_category"
    if not reason and per_category:
        reason = live_bayesian.record(store, batch, context, batch.collected_at + MAX_AGE)
        for name, model_id in _newest_versions(store).items():
            if name in CATEGORY_PICKS.values():
                reason = _record(store, batch, context, model_id) or reason
    elif not reason:
        reason = _record(store, batch, context, MODEL_ID)
    if reason:
        record_failure(store, reason)
    else:
        _clear_failure(store)
    if context is not None:
        # The model not on show comes next (about 0.2 s), not after the slow checks, so
        # Bayesian and Selected Features v4 are always ready together. Its reason stays
        # out of the shown view's status; ``record_next`` tries it again if needed.
        try:
            if per_category:
                shown = _record(store, batch, context, MODEL_ID)
                if both:
                    _v4_outcome(store, shown)
            else:
                live_bayesian.record(store, batch, context, batch.collected_at + MAX_AGE)
        except Exception:
            _LOG.exception("Early estimate for the model not on show unavailable")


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


def track_record(rows: list[dict], target: str) -> dict:
    """Share right beside the best constant guess, with winning and losing runs."""
    flipped = [{**row, f"{target}_correct": not row[f"{target}_correct"]} for row in rows]
    wins, losses = wrong_streaks(flipped, target), wrong_streaks(rows, target)
    correct = sum(bool(row[f"{target}_correct"]) for row in rows)
    return dict(
        evaluated=len(rows),
        correct=correct,
        accuracy=correct / len(rows) if rows else None,
        chance=float(max(REFERENCE[target])),
        longest_win=wins["maximum"],
        current_win=wins["current"],
        longest_loss=losses["maximum"],
        current_loss=losses["current"],
    )


def _combine(rows: dict[str, dict]) -> dict:
    """One row from each category's own model, all for the same period."""
    result = dict(rows["number"])
    for target in ("colour", "size"):
        for key in (
            f"predicted_{target}",
            f"{target}_probabilities",
            f"actual_{target}",
            f"{target}_correct",
        ):
            result[key] = rows[target][key]
    result["estimated_at"] = max(row["estimated_at"] for row in rows.values())
    result["expires_at"] = min(row["expires_at"] for row in rows.values())
    return result


def _family_title(name: str) -> str:
    return live_bayesian.TITLE if name == live_bayesian.NAME else family_of(name).title


def _title(model_id: str) -> str:
    if model_id == live_bayesian.NAME:
        return live_bayesian.TITLE
    name, _, version = model_id.rpartition("-v")
    return f"{family_of(name).title} v{version}"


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


_COMPUTE = object()  # No comparison handed in: work it out.


def read_snapshot(
    store: LearningStore,
    latest: str | None,
    *,
    source_id=None,
    session_active: Callable[[str], bool] | None = None,
) -> dict:
    """``session_active``, if given, is called with the preview's own source id;
    a stopped or interrupted session makes an otherwise unexpired estimate
    read as expired, so the dashboard clears it through the same "ready" vs
    "expired" state it already displays. Optional, defaults to always-active.

    In the "both" view the result is the Selected Features v4 payload, so a reader
    that knows one model still works, with each model's own payload under ``panes``."""
    view = store.preview_view()
    options = dict(source_id=source_id, session_active=session_active)
    if view != "both":
        return _read_view(store, latest, view, failure_key=_FAILURE_KEY, **options)
    first = _read_view(
        store, latest, "selected_features", failure_key=_V4_FAILURE_KEY, **options
    )
    shared = first["comparison"] if first["comparison"] is not None else _COMPUTE
    second = _read_view(
        store, latest, "per_category", failure_key=_FAILURE_KEY, comparison=shared, **options
    )
    return {
        **first,
        "view": "both",
        "panes": {"selected_features": first, "per_category": second},
    }


def _read_view(
    store: LearningStore,
    latest: str | None,
    view: str,
    *,
    source_id,
    session_active,
    failure_key: str,
    comparison=_COMPUTE,
) -> dict:
    """One model's payload: ``view`` is "selected_features" or "per_category"."""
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
        view="selected_features",
        title=f"{MODEL_NAME} v{MODEL_VERSION}",
        models={},
        track={key: track_record([], key) for key in TARGETS},
        comparison=None,
    )
    per_category = view == "per_category"
    if per_category:
        payload.update(
            view="per_category", model_name=CATEGORY_NAME, model_version=None, title=CATEGORY_NAME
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
        if per_category:
            trained = {
                row[0] for row in connection.execute("SELECT model_name FROM learning_models")
            }
            missing = sorted(set(CATEGORY_PICKS.values()) - trained - {live_bayesian.NAME})
            if missing:
                payload["reason"] = "Not trained yet: " + ", ".join(
                    family_of(name).title for name in missing
                )
                return payload
        elif not connection.execute(
            "SELECT 1 FROM learning_models WHERE model_id=?", (MODEL_ID,)
        ).fetchone():
            payload["reason"] = (
                "Selected Features v4 checkpoint is not available in this workspace."
            )
            return payload
        if not _exists(connection):
            return payload
        payload["comparison"] = (
            method_comparison.compare(
                connection,
                str(store.repository.path),
                origin["source_id"],
                origin["game_id"],
                latest,
            )
            if comparison is _COMPUTE
            else comparison
        )
        failure = connection.execute(
            "SELECT value FROM learning_meta WHERE key=?", (failure_key,)
        ).fetchone()
        picked = CATEGORY_PICKS if per_category else {}
        names = sorted(set(picked.values())) or ["selected_features"]
        condition = (
            f"m.model_name IN ({','.join('?' for _ in names)})" if picked else "p.model_id=?"
        )
        rows = [
            dict(row)
            for row in connection.execute(
                "SELECT p.id, p.model_id, m.model_name, p.period_id, p.after_period, "
                "p.estimated_at, p.expires_at, "
                "p.predicted_number, p.predicted_size, p.predicted_colour, p.number_probabilities, "
                "p.size_probabilities, p.colour_probabilities, r.* "
                "FROM preview_forecasts p JOIN learning_models m ON m.model_id=p.model_id "
                "LEFT JOIN preview_outcomes r "
                f"ON r.prediction_id=p.id WHERE p.source_id=? AND p.game_id=? AND {condition} "
                "ORDER BY LENGTH(p.period_id), p.period_id, p.id",
                (origin["source_id"], origin["game_id"], *(names if picked else [MODEL_ID])),
            )
        ]
        if live_bayesian.NAME in names:
            rows += live_bayesian.rows(connection, origin["source_id"], origin["game_id"])
        rows.sort(key=lambda row: (int(row["period_id"]), row["id"]))
        # Each category is scored on its own model's rows, across that model's versions.
        # If two versions predicted one period, only the first forecast counts.
        chosen = {key: rows for key in TARGETS}
        if picked:
            first: dict[tuple, dict] = {}
            for row in rows:
                first.setdefault((row["model_name"], row["period_id"]), row)
            chosen = {
                key: [row for (name, _), row in first.items() if name == picked[key]]
                for key in TARGETS
            }
            periods = {key: {row["period_id"]: row for row in chosen[key]} for key in TARGETS}
            rows = [
                _combine({key: periods[key][period] for key in TARGETS})
                for period in periods["number"]
                if all(period in periods[key] for key in TARGETS)
            ]
            payload["models"] = {
                key: _title(chosen[key][-1]["model_id"])
                if chosen[key]
                else _family_title(picked[key])
                for key in TARGETS
            }
            payload["title"] = " · ".join(
                f"{key.title()}: {payload['models'][key]}" for key in ("colour", "size", "number")
            )
        scored = {
            key: [row for row in chosen[key] if row["actual_number"] is not None]
            for key in TARGETS
        }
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
        payload["wrong_streaks"] = {key: wrong_streaks(scored[key], key) for key in TARGETS}
        payload["track"] = {key: track_record(scored[key], key) for key in TARGETS}
        if current:
            payload.update(
                {
                    key: value
                    for key, value in _public(current).items()
                    if key not in ("actual", "status")
                }
            )
            payload["snapshot_id"] = current["id"]
        elif failure:
            payload["reason"] = failure[0]
    # The session check opens its own connection, so it waits until this read has ended:
    # inside it, a committing writer would wait on this read and this read on the writer.
    if current:
        active = datetime.fromisoformat(current["expires_at"]) > datetime.now(UTC) and (
            session_active is None or session_active(origin["source_id"])
        )
        payload["state"] = "ready" if active else "expired"
        payload["reason"] = (
            "Waiting for the matching original result."
            if active
            else "Estimate expired · awaiting a fresh original result."
        )
    return payload

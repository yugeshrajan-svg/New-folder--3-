"""One prospective number estimate per period, separate from offline simulations."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import numpy as np

from .domain import MAX_PERIOD_DIGITS, HistoricalBatch
from .feature_engine import MAX_CONTEXT, MAX_LAG
from .learning_models import EQUAL_CHANCES, NUMBERS, next_inputs
from .learning_store import LearningStore
from .self_learning import SelfLearning, training_sequence

MIN_SCORE = 0.20
# A collection timestamp is only a freshness bound, never the game's clock.
MAX_AGE = timedelta(seconds=30)


def next_period(period: str) -> str | None:
    candidate = str(int(period) + 1).zfill(len(period))
    return candidate if len(candidate) <= MAX_PERIOD_DIGITS else None


def strongest_number(scores) -> int | None:
    """Abstain on a tie, weak evidence or an invalid model output."""
    values = np.asarray(scores, dtype=float)
    if (
        values.shape != (NUMBERS,)
        or not np.isfinite(values).all()
        or (values < 0).any()
        or not np.isclose(values.sum(), 1.0, atol=1e-6, rtol=0)
        or values.max() < MIN_SCORE
        or (values >= values.max() - 1e-9).sum() != 1
    ):
        return None
    return int(values.argmax())


def record_next(
    learning: SelfLearning,
    batch: HistoricalBatch,
    *,
    session_active: Callable[[], bool] | None = None,
) -> None:
    """Score only the successor of a fresh new collection. Never forecast a backfill.

    ``session_active``, if given, is called with no arguments before anything
    else; a stopped research session returning False skips scoring entirely,
    so a closed session never produces a new estimate. It is optional and
    defaults to always-allowed, so every existing caller is unaffected.
    """
    if session_active is not None and not session_active():
        return
    expires = batch.collected_at + MAX_AGE
    if not batch.collected_at <= datetime.now(UTC) < expires:
        return
    champion = learning.champion()
    if not champion:
        return
    store = learning.store
    model_id = champion["model_id"]
    if model_id.rpartition("-v")[0] == EQUAL_CHANCES:
        return
    metadata = store.models()[model_id]
    records = learning.repository.fetch_records()
    segment = training_sequence(records).segments[-1][-MAX_CONTEXT:]
    latest = segment[-1].period_id
    target = next_period(latest)
    if not target or int(metadata["training_last_period"]) > int(latest):
        return

    # Two paired sources can have identical display names. Bound the model
    # input by the actual receipt identities as well as numeric continuity.
    marks = ",".join("?" for _ in segment)
    with store.reader() as connection:
        origins = dict(
            connection.execute(
                "SELECT period_id, collected_at FROM history_record_origin "
                "JOIN history_receipts USING (import_run_id) "
                f"WHERE source_id=? AND game_id IS ? AND period_id IN ({marks})",
                (batch.source_id, batch.game_id, *(row.period_id for row in segment)),
            )
        )
    if origins.get(latest) != batch.collected_at.isoformat(timespec="microseconds"):
        return
    for offset, record in enumerate(reversed(segment)):
        if record.period_id not in origins:
            segment = segment[len(segment) - offset :]
            break
    if len(segment) < MAX_LAG:
        return
    model = store.load_model(model_id)
    if len(segment) < model.state.get("level", 0):
        return
    scores = model.predict(next_inputs(segment))[0]
    number = strongest_number(scores)
    if number is None:
        return
    # A new result or a concurrent collector can arrive during inference.
    # Recheck under the write lock. First estimate wins, including on retries.
    with store.writer() as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        stamp = datetime.now(UTC)
        count = connection.execute("SELECT COUNT(*) FROM results").fetchone()[0]
        if (
            stamp < datetime.fromisoformat(metadata["created_at"])
            or stamp >= expires
            or count != len(records)
            or learning.champion() != champion
        ):
            return
        connection.execute(
            """CREATE TABLE IF NOT EXISTS round_estimates (
                period_id TEXT PRIMARY KEY NOT NULL,
                after_period TEXT NOT NULL REFERENCES results(period_id),
                source_id TEXT NOT NULL,
                model_id TEXT NOT NULL REFERENCES learning_models(model_id),
                past_results INTEGER NOT NULL,
                predicted_number INTEGER NOT NULL CHECK(predicted_number BETWEEN 0 AND 9),
                score REAL NOT NULL CHECK(score BETWEEN 0 AND 1),
                estimated_at TEXT NOT NULL,
                expires_at TEXT NOT NULL
            )"""
        )
        for action in ("UPDATE", "DELETE"):
            connection.execute(
                f"CREATE TRIGGER IF NOT EXISTS round_estimates_no_{action.lower()} "
                f"BEFORE {action} ON round_estimates "
                "BEGIN SELECT RAISE(ABORT, 'Round estimates are permanent'); END"
            )
        connection.execute(
            "CREATE TRIGGER IF NOT EXISTS round_estimates_no_replace "
            "BEFORE INSERT ON round_estimates WHEN EXISTS "
            "(SELECT 1 FROM round_estimates WHERE period_id=NEW.period_id) "
            "BEGIN SELECT RAISE(IGNORE); END"
        )
        connection.execute(
            "INSERT INTO round_estimates VALUES (?,?,?,?,?,?,?,?,?)",
            (
                target,
                latest,
                batch.source_id,
                model_id,
                len(segment),
                number,
                float(scores[number]),
                stamp.isoformat(timespec="microseconds"),
                expires.isoformat(),
            ),
        )


def read_estimates(
    store: LearningStore,
    latest: str,
    *,
    session_active: Callable[[str], bool] | None = None,
) -> tuple[dict | None, tuple[dict, ...]]:
    """Return the current estimate and the last ten independently matched outcomes.

    ``session_active``, if given, is called with the current estimate's
    ``source_id``; a stopped or interrupted session makes an otherwise
    unexpired estimate inactive, so a dashboard that only displays an active
    estimate clears it through the same path it already uses for expiry. It
    is optional and defaults to always-active, so every existing caller is
    unaffected.
    """
    if not store.exists():
        return None, ()
    with store.reader() as connection:
        connection.execute("BEGIN")
        if not connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='round_estimates'"
        ).fetchone():
            return None, ()
        current = connection.execute(
            "SELECT * FROM round_estimates e WHERE period_id=? AND after_period=? "
            "AND NOT EXISTS (SELECT 1 FROM results WHERE period_id=e.period_id)",
            (next_period(latest), latest),
        ).fetchone()
        completed = tuple(
            map(
                dict,
                connection.execute(
                    "SELECT e.*, r.number AS actual_number FROM round_estimates e "
                    "JOIN results r USING (period_id) JOIN history_record_origin o "
                    "USING (period_id) JOIN history_receipts b "
                    "ON b.import_run_id=o.import_run_id "
                    "WHERE b.source_id=e.source_id AND b.collected_at>e.estimated_at "
                    "AND r.imported_at>e.estimated_at ORDER BY e.rowid DESC LIMIT 10"
                ),
            )
        )
    # The session check opens its own connection, so it waits until this read has ended:
    # inside it, a committing writer would wait on this read and this read on the writer.
    active = (
        current
        and datetime.fromisoformat(current["expires_at"]) > datetime.now(UTC)
        and (session_active is None or session_active(current["source_id"]))
    )
    return dict(current) if active else None, completed

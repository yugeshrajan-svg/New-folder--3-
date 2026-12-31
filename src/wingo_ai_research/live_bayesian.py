"""Bayesian averaging that relearns from every stored round just before each forecast.

It is a research display, separate from the trained checkpoints: it never enters
validation, promotion or the champion's evidence. Forecasts are append-only and saved
before their result is known, so its record counts live rounds only. In a replay of
1,616 earlier rounds it was not measurably better than chance.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import numpy as np

from .advanced_models import _CONTEXTS, bayesian_state, predict_bayesian
from .dataset_audit import expected_labels
from .domain import HistoricalBatch
from .feature_engine import encode_records
from .learning_metrics import LABELS, TARGETS
from .learning_store import LearningStore
from .self_learning import training_sequence

NAME = "bayesian_live"
TITLE = "Bayesian (learns every round)"
MIN_ROUNDS = 300
SETTINGS = {"strength": 300, "window": 0}
_RULES = [expected_labels(number) for number in range(10)]
COLOUR_TABLE = np.array([[c == label for label in LABELS["colour"]] for c, _ in _RULES], float)
SIZE_TABLE = np.array([[s == label for label in LABELS["size"]] for _, s in _RULES], float)


def _exists(connection) -> bool:
    return bool(
        connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='live_bayesian'"
        ).fetchone()
    )


def initialize(store: LearningStore) -> None:
    with store.reader() as connection:
        if _exists(connection):
            return
    with store.writer() as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("""CREATE TABLE IF NOT EXISTS live_bayesian (
            id INTEGER PRIMARY KEY,
            source_id TEXT NOT NULL, game_id TEXT NOT NULL,
            period_id TEXT NOT NULL, after_period TEXT NOT NULL REFERENCES results(period_id),
            learned_rounds INTEGER NOT NULL, settings TEXT NOT NULL,
            number_probabilities TEXT NOT NULL, colour_probabilities TEXT NOT NULL,
            size_probabilities TEXT NOT NULL,
            predicted_number INTEGER NOT NULL CHECK(predicted_number BETWEEN 0 AND 9),
            predicted_colour TEXT NOT NULL, predicted_size TEXT NOT NULL,
            estimated_at TEXT NOT NULL, expires_at TEXT NOT NULL,
            UNIQUE(source_id, game_id, period_id)
        )""")
        for action in ("UPDATE", "DELETE"):
            connection.execute(
                f"CREATE TRIGGER IF NOT EXISTS live_bayesian_no_{action.lower()} BEFORE {action} "
                "ON live_bayesian BEGIN SELECT RAISE(ABORT, 'Live forecasts are permanent'); END"
            )
        connection.execute("""CREATE TRIGGER IF NOT EXISTS live_bayesian_no_replace
            BEFORE INSERT ON live_bayesian WHEN EXISTS (
                SELECT 1 FROM live_bayesian WHERE source_id=NEW.source_id
                AND game_id=NEW.game_id AND period_id=NEW.period_id)
            BEGIN SELECT RAISE(IGNORE); END""")
        connection.execute("""CREATE TRIGGER IF NOT EXISTS live_bayesian_before_original
            BEFORE INSERT ON live_bayesian WHEN EXISTS (
                SELECT 1 FROM results WHERE period_id=NEW.period_id)
            BEGIN SELECT RAISE(ABORT, 'Original result already stored'); END""")


def learn(records) -> tuple[dict, int]:
    """Fit on every stored round; a missing period hides the rounds before it, as in training."""
    codes, numbers = [[] for _ in _CONTEXTS], []
    for segment in training_sequence(records).segments:
        encoded = encode_records(tuple(segment))
        fields = {
            "number": encoded.numbers,
            "exact_colour": encoded.colours,
            "size": encoded.sizes,
        }
        numbers.append(encoded.numbers)
        for output, (_, field, size, count) in zip(codes, _CONTEXTS, strict=True):
            known = np.full(len(segment), -1 if field else 0)
            if field and len(segment) > count:
                known[count:] = sum(
                    fields[field][count - 1 - lag : len(segment) - 1 - lag] * size**lag
                    for lag in range(count)
                )
            output.append(known)
    outcomes = np.concatenate(numbers)
    return bayesian_state([np.concatenate(c) for c in codes], outcomes, SETTINGS), len(outcomes)


def record(store: LearningStore, batch: HistoricalBatch, context, expiry: datetime) -> str | None:
    """Save the forecast for the next round, or say why there is none."""
    records, _, latest, target, inputs = context
    if len(records) < MIN_ROUNDS:
        return f"Bayesian learning needs {MIN_ROUNDS} stored rounds; {len(records)} so far."
    initialize(store)
    with store.reader() as connection:
        if connection.execute(
            "SELECT 1 FROM live_bayesian WHERE source_id=? AND game_id=? AND period_id=?",
            (batch.source_id, batch.game_id or "", target),
        ).fetchone():
            return None
    state, learned = learn(records)
    number = predict_bayesian(state, inputs)[0]
    shares = {"number": number, "colour": number @ COLOUR_TABLE, "size": number @ SIZE_TABLE}
    if not all(np.isfinite(v).all() and np.isclose(v.sum(), 1) for v in shares.values()):
        raise ValueError("Invalid probability from live Bayesian learning")
    choice = {key: LABELS[key][int(shares[key].argmax())] for key in TARGETS}
    with store.writer() as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        now = datetime.now(UTC)
        if now >= expiry:
            return "The original result expired before inference completed."
        if connection.execute("SELECT 1 FROM results WHERE period_id=?", (target,)).fetchone():
            return None
        connection.execute(
            """INSERT INTO live_bayesian (source_id, game_id, period_id, after_period,
            learned_rounds, settings, number_probabilities, colour_probabilities,
            size_probabilities, predicted_number, predicted_colour, predicted_size,
            estimated_at, expires_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                batch.source_id,
                batch.game_id or "",
                target,
                latest,
                learned,
                json.dumps(SETTINGS),
                *(json.dumps(shares[key].tolist(), allow_nan=False) for key in TARGETS),
                int(choice["number"]),
                choice["colour"],
                choice["size"],
                now.isoformat(timespec="microseconds"),
                expiry.isoformat(),
            ),
        )
    return None


def rows(connection, source_id: str, game_id: str) -> list[dict]:
    """Forecasts beside results that arrived later, in the shape of the preview ledger."""
    if not _exists(connection):
        return []
    found = [
        dict(row)
        for row in connection.execute(
            """SELECT p.id, p.period_id, p.after_period, p.estimated_at, p.expires_at,
            p.predicted_number, p.predicted_size, p.predicted_colour, p.number_probabilities,
            p.size_probabilities, p.colour_probabilities, p.learned_rounds,
            r.number AS actual_number, r.colour AS actual_colour, r.size AS actual_size,
            p.predicted_number=r.number AS number_correct,
            p.predicted_colour=r.colour AS colour_correct, p.predicted_size=r.size AS size_correct
            FROM live_bayesian p LEFT JOIN (
                SELECT r.period_id, r.number, r.colour, r.size, r.imported_at, r.timestamp,
                       b.source_id, COALESCE(b.game_id,'') AS game_id, b.collected_at,
                       v.timestamp_kind
                FROM results r JOIN history_record_origin o ON o.period_id=r.period_id
                JOIN history_receipts b ON b.import_run_id=o.import_run_id
                LEFT JOIN result_provenance v ON v.period_id=r.period_id
            ) r ON r.period_id=p.period_id AND r.source_id=p.source_id AND r.game_id=p.game_id
                AND r.collected_at>p.estimated_at AND r.imported_at>p.estimated_at
                AND (r.timestamp_kind IS NOT 'event' OR r.timestamp>p.estimated_at)
            WHERE p.source_id=? AND p.game_id=?""",
            (source_id, game_id),
        )
    ]
    for row in found:
        row.update(model_id=NAME, model_name=NAME)
    return sorted(found, key=lambda row: (int(row["period_id"]), row["id"]))

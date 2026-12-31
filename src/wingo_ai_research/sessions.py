"""Persisted, idempotent research-session tracking.

A session is an append-only event log, in the same spirit as ``learning_store.py``:
rows are never updated or deleted. "Is a session currently active?" and "was it
interrupted?" are always derived by reading the latest events for a scope, never
stored as a separately mutated flag, so a crash or an app restart can never leave
that flag stale or inconsistent with the facts actually recorded.

Each session has an explicit ``session_id`` (a UUID minted when it opens, never
derived from timing) so every later event refers to a stable identity. Every
event carries an ``idempotency_key``; a duplicate key is silently ignored (not
an error), so a retried batch, a repeated heartbeat tick, or a re-delivered
stop() call can never create a second event or corrupt derived state.

The inactivity threshold used to decide whether a session has been interrupted
is a parameter, not a hardcoded constant: the app is normally used only a few
hours a day, so "no new activity for a while" must be configurable rather than
assumed.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from .database import DatabaseError, HistoryRepository
from .dataset_audit import audit_periods
from .domain import ResultRecord

_VERSION = "1"
EVENTS = ("opened", "heartbeat", "batch", "interruption_detected", "closed")
# A session with no new activity for this long, and no explicit close, is an
# interruption (a crash, a lost connection) rather than the user's own daily
# stop/start. Callers may override this per call.
DEFAULT_HEARTBEAT_TIMEOUT = timedelta(minutes=10)

_TABLE = """CREATE TABLE research_sessions (
    id INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL,
    event TEXT NOT NULL CHECK(event IN ('opened','heartbeat','batch',
        'interruption_detected','closed')),
    source_id TEXT NOT NULL,
    game_id TEXT,
    occurred_at TEXT NOT NULL,
    period_id TEXT,
    counts_json TEXT,
    reason TEXT,
    idempotency_key TEXT NOT NULL
)"""
_INDEXES = (
    "CREATE INDEX research_sessions_scope_idx "
    "ON research_sessions(source_id, game_id, occurred_at)",
    "CREATE INDEX research_sessions_session_idx ON research_sessions(session_id, occurred_at)",
    "CREATE UNIQUE INDEX research_sessions_key_idx ON research_sessions(idempotency_key)",
)
_NO_REPLACE = (
    "CREATE TRIGGER research_sessions_no_replace BEFORE INSERT ON research_sessions "
    "WHEN EXISTS (SELECT 1 FROM research_sessions WHERE idempotency_key=NEW.idempotency_key) "
    "BEGIN SELECT RAISE(IGNORE); END"
)
_NO_MUTATE = tuple(
    f"CREATE TRIGGER research_sessions_no_{action.lower()} BEFORE {action} ON research_sessions "
    f"BEGIN SELECT RAISE(ABORT, 'research_sessions rows are permanent'); END"
    for action in ("UPDATE", "DELETE")
)


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def _scope_key(game_id: str | None) -> object:
    return "" if game_id is None else game_id


@dataclass(frozen=True, slots=True)
class SessionSummary:
    session_id: str
    source_id: str
    game_id: str | None
    started_at: str
    ended_at: str | None
    end_reason: str | None
    first_period: str | None
    last_period: str | None
    collected_records: int
    duplicate_records: int
    conflicting_records: int
    connection_interruptions: int
    missing_periods: int
    eligible_training_records: int

    def as_dict(self) -> dict:
        return {
            "session_id": self.session_id,
            "source_id": self.source_id,
            "game_id": self.game_id,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "end_reason": self.end_reason,
            "first_period": self.first_period,
            "last_period": self.last_period,
            "collected_records": self.collected_records,
            "duplicate_records": self.duplicate_records,
            "conflicting_records": self.conflicting_records,
            "connection_interruptions": self.connection_interruptions,
            "missing_periods": self.missing_periods,
            "eligible_training_records": self.eligible_training_records,
        }


class SessionStore:
    """Session events for one history database. Call initialize() before use."""

    def __init__(self, repository: HistoryRepository):
        self.repository = repository

    def exists(self) -> bool:
        if not self.repository.path.is_file():
            return False
        with self._open("ro") as connection:
            return self._ready(connection)

    @contextmanager
    def _open(self, mode: str) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(
            f"{self.repository.path.as_uri()}?mode={mode}", uri=True, timeout=30
        )
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA busy_timeout = 5000")
            yield connection
        finally:
            connection.close()

    @staticmethod
    def _ready(connection: sqlite3.Connection) -> bool:
        present = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name IN ('research_sessions', 'research_sessions_meta')"
            )
        }
        if not present:
            return False
        if present == {"research_sessions", "research_sessions_meta"}:
            row = connection.execute(
                "SELECT value FROM research_sessions_meta WHERE key='version'"
            ).fetchone()
            if row and row[0] == _VERSION:
                return True
        raise DatabaseError("The session tables were made by another version; left unchanged.")

    def initialize(self) -> None:
        self.repository.initialize()
        with self._open("rw") as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            if self._ready(connection):
                return
            connection.execute(
                "CREATE TABLE research_sessions_meta "
                "(key TEXT PRIMARY KEY NOT NULL, value TEXT NOT NULL)"
            )
            connection.execute(
                "INSERT INTO research_sessions_meta VALUES ('version', ?)", (_VERSION,)
            )
            connection.execute(_TABLE)
            for statement in _INDEXES:
                connection.execute(statement)
            connection.execute(_NO_REPLACE)
            for statement in _NO_MUTATE:
                connection.execute(statement)

    @contextmanager
    def reader(self) -> Iterator[sqlite3.Connection]:
        with self._open("ro") as connection:
            if not self._ready(connection):
                raise DatabaseError("No session history is stored yet.")
            yield connection

    @contextmanager
    def writer(self) -> Iterator[sqlite3.Connection]:
        with self._open("rw") as connection:
            self._ready(connection)
            yield connection

    def _append(
        self,
        connection: sqlite3.Connection,
        *,
        session_id: str,
        event: str,
        source_id: str,
        game_id: str | None,
        occurred_at: datetime,
        idempotency_key: str,
        period_id: str | None = None,
        counts: dict | None = None,
        reason: str | None = None,
    ) -> None:
        connection.execute(
            "INSERT INTO research_sessions "
            "(session_id, event, source_id, game_id, occurred_at, period_id, "
            "counts_json, reason, idempotency_key) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                session_id,
                event,
                source_id,
                game_id,
                _iso(occurred_at),
                period_id,
                json.dumps(counts, separators=(",", ":")) if counts is not None else None,
                reason,
                idempotency_key,
            ),
        )


def open_session(
    store: SessionStore,
    source_id: str,
    game_id: str | None = None,
    *,
    when: datetime | None = None,
) -> str:
    """Start a new, explicitly identified session for this source/game scope."""
    session_id = uuid.uuid4().hex
    moment = when or _now()
    with store.writer() as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        store._append(
            connection,
            session_id=session_id,
            event="opened",
            source_id=source_id,
            game_id=game_id,
            occurred_at=moment,
            idempotency_key=f"{session_id}:opened",
        )
    return session_id


def record_heartbeat(
    store: SessionStore,
    session_id: str,
    source_id: str,
    game_id: str | None,
    *,
    idempotency_key: str,
    when: datetime | None = None,
) -> None:
    with store.writer() as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        store._append(
            connection,
            session_id=session_id,
            event="heartbeat",
            source_id=source_id,
            game_id=game_id,
            occurred_at=when or _now(),
            idempotency_key=idempotency_key,
        )


def record_batch(
    store: SessionStore,
    session_id: str,
    source_id: str,
    game_id: str | None,
    *,
    period_id: str,
    counts: dict,
    idempotency_key: str,
    when: datetime | None = None,
) -> None:
    with store.writer() as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        store._append(
            connection,
            session_id=session_id,
            event="batch",
            source_id=source_id,
            game_id=game_id,
            occurred_at=when or _now(),
            period_id=period_id,
            counts=counts,
            idempotency_key=idempotency_key,
        )


def close_session(
    store: SessionStore,
    session_id: str,
    source_id: str,
    game_id: str | None,
    *,
    reason: str = "stopped",
    when: datetime | None = None,
) -> None:
    with store.writer() as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        store._append(
            connection,
            session_id=session_id,
            event="closed",
            source_id=source_id,
            game_id=game_id,
            occurred_at=when or _now(),
            reason=reason,
            idempotency_key=f"{session_id}:closed",
        )


def _latest_event(connection: sqlite3.Connection, source_id: str, game_id: str | None) -> dict | None:
    row = connection.execute(
        "SELECT * FROM research_sessions WHERE source_id=? AND game_id IS ? "
        "ORDER BY occurred_at DESC, id DESC LIMIT 1",
        (source_id, game_id),
    ).fetchone()
    return dict(row) if row else None


def reconcile_interruptions(
    store: SessionStore,
    source_id: str,
    game_id: str | None = None,
    *,
    threshold: timedelta = DEFAULT_HEARTBEAT_TIMEOUT,
    when: datetime | None = None,
) -> bool:
    """Persist that a session went silent, if its last event is older than ``threshold``.

    Idempotent: calling this repeatedly (every refresh, every app start) appends
    at most one ``interruption_detected`` event per open session, because the
    event it would append has a fixed key and the no-replace trigger absorbs the
    repeat. Returns whether an interruption was (newly or previously) recorded
    for the session currently open in this scope.
    """
    moment = when or _now()
    # Called about once a second: take the write lock only when there is something to write.
    with store.reader() as connection:
        latest = _latest_event(connection, source_id, game_id)
    if latest is None or latest["event"] in ("closed", "interruption_detected"):
        return bool(latest and latest["event"] == "interruption_detected")
    if moment - datetime.fromisoformat(latest["occurred_at"]) <= threshold:
        return False
    with store.writer() as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        latest = _latest_event(connection, source_id, game_id)
        if latest is None or latest["event"] in ("closed", "interruption_detected"):
            return bool(latest and latest["event"] == "interruption_detected")
        age = moment - datetime.fromisoformat(latest["occurred_at"])
        if age <= threshold:
            return False
        store._append(
            connection,
            session_id=latest["session_id"],
            event="interruption_detected",
            source_id=source_id,
            game_id=game_id,
            occurred_at=moment,
            reason=f"no activity for {age}",
            idempotency_key=f"{latest['session_id']}:interruption_detected",
        )
        return True


def is_active(
    store: SessionStore,
    source_id: str,
    game_id: str | None = None,
    *,
    threshold: timedelta = DEFAULT_HEARTBEAT_TIMEOUT,
    when: datetime | None = None,
) -> bool:
    """True only while a session is open, not explicitly closed, and not stale.

    This does not itself persist an interruption; call ``reconcile_interruptions``
    first (as the app does on every batch and at startup) if a stale-but-not-yet-
    recorded session should be classified before this check runs.
    """
    if not store.exists():
        return False
    moment = when or _now()
    with store.reader() as connection:
        latest = _latest_event(connection, source_id, game_id)
    if latest is None or latest["event"] in ("closed", "interruption_detected"):
        return False
    age = moment - datetime.fromisoformat(latest["occurred_at"])
    return age <= threshold


def current_session_id(store: SessionStore, source_id: str, game_id: str | None = None) -> str | None:
    if not store.exists():
        return None
    with store.reader() as connection:
        latest = _latest_event(connection, source_id, game_id)
    if latest is None or latest["event"] in ("closed",):
        return None
    return latest["session_id"]


def list_sessions(store: SessionStore) -> list[tuple[str, str, str | None]]:
    """Every distinct (session_id, source_id, game_id) ever opened, oldest first."""
    if not store.exists():
        return []
    with store.reader() as connection:
        rows = connection.execute(
            "SELECT DISTINCT session_id, source_id, game_id FROM research_sessions "
            "WHERE event='opened' ORDER BY occurred_at"
        ).fetchall()
    return [(row["session_id"], row["source_id"], row["game_id"]) for row in rows]


def summarize(
    store: SessionStore,
    session_id: str,
    records: list[ResultRecord] | None = None,
) -> SessionSummary:
    """Describe one session from its own events, plus the stored history they touched.

    ``records`` (all stored results, in period order) is accepted so a caller
    summarizing many sessions pays the history scan once; it is fetched from
    ``store.repository`` when omitted.
    """
    with store.reader() as connection:
        events = connection.execute(
            "SELECT * FROM research_sessions WHERE session_id=? ORDER BY occurred_at, id",
            (session_id,),
        ).fetchall()
    if not events:
        raise DatabaseError(f"No session {session_id!r} is recorded.")
    opened = events[0]
    closed = next((row for row in events if row["event"] == "closed"), None)
    interruptions = sum(1 for row in events if row["event"] == "interruption_detected")
    batches = [row for row in events if row["event"] == "batch"]
    counts = [json.loads(row["counts_json"]) if row["counts_json"] else {} for row in batches]
    periods = [row["period_id"] for row in batches if row["period_id"]]
    source_id, game_id = opened["source_id"], opened["game_id"]
    if records is None:
        records = store.repository.fetch_records()
    session_records = [
        record
        for record in records
        if record.period_id in set(periods) and record.data_source == source_id
    ]
    gap_report = audit_periods(session_records) if session_records else {"missing_periods": 0}
    return SessionSummary(
        session_id=session_id,
        source_id=source_id,
        game_id=game_id,
        started_at=opened["occurred_at"],
        ended_at=closed["occurred_at"] if closed else None,
        end_reason=closed["reason"] if closed else None,
        first_period=periods[0] if periods else None,
        last_period=periods[-1] if periods else None,
        collected_records=sum(c.get("inserted", 0) for c in counts),
        duplicate_records=sum(c.get("duplicates", 0) for c in counts),
        conflicting_records=sum(c.get("conflicts", 0) for c in counts),
        connection_interruptions=interruptions,
        missing_periods=gap_report["missing_periods"],
        eligible_training_records=len(session_records),
    )

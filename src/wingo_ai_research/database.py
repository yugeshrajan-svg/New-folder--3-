"""Transactional local SQLite storage with exact period identities.

Each operation owns its connection, so a repository may be used from a Qt
worker without sharing a thread-bound sqlite3 connection.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .backup import BackupManager
from .domain import HistoricalBatch, ResultRecord
from .periods import period_distance

SCHEMA_VERSION = 2

# Avoid CAST(... AS INTEGER): real period IDs may exceed SQLite's signed64
# range. Stripping leading zeros lets length/text ordering compare any ID.
_PERIOD_ORDER = "length(ltrim(period_id, '0')), ltrim(period_id, '0'), length(period_id), period_id"


class DatabaseError(RuntimeError):
    """The database is uninitialized or has an unsupported schema."""


class BatchIdentityConflict(ValueError):
    """A sender reused an accepted batch ID for different content."""


@dataclass(frozen=True, slots=True)
class InsertReport:
    inserted: int
    duplicates: int
    conflicts: int

    @property
    def processed(self) -> int:
        return self.inserted + self.duplicates + self.conflicts


@dataclass(frozen=True, slots=True)
class MissingPeriodRange:
    start: int
    end: int

    @property
    def count(self) -> int:
        return self.end - self.start + 1


@dataclass(frozen=True, slots=True)
class MissingPeriodReport:
    ranges: tuple[MissingPeriodRange, ...]
    total_missing: int
    ambiguous_numeric_ids: tuple[tuple[str, ...], ...] = ()
    unquantified_boundaries: int = 0


@dataclass(frozen=True, slots=True)
class DatabaseStatus:
    path: Path
    records: int
    missing_periods: int
    first_period: str | None
    last_period: str | None
    schema_version: int
    ambiguous_numeric_ids: tuple[tuple[str, ...], ...] = ()

    @property
    def latest_completed_period(self) -> str | None:
        """Largest observed numeric period; imports must only contain completed results."""
        return self.last_period


@dataclass(frozen=True, slots=True)
class CollectionMetrics:
    import_runs: int
    new_records: int
    duplicates_rejected: int
    conflicting_records: int


def _record_json(record: ResultRecord) -> str:
    return json.dumps(
        {
            "period_id": record.period_id,
            "number": record.number,
            "colour": record.colour,
            "size": record.size,
            "timestamp": record.timestamp.isoformat(timespec="microseconds"),
            "collection_timestamp": record.collection_timestamp.isoformat(timespec="microseconds")
            if record.collection_timestamp
            else None,
            "data_source": record.data_source,
            "timestamp_kind": record.timestamp_kind,
        },
        ensure_ascii=True,
    )


def _missing_report(period_ids: Iterable[str]) -> MissingPeriodReport:
    """Analyze ordered numeric IDs without enumerating absent periods.

    Leading-zero aliases retain separate DB identities, but count as one
    numeric position for gap analysis. Date/series resets are unquantified
    boundaries, never a numeric interval to backfill.
    """
    ranges: list[MissingPeriodRange] = []
    aliases: list[tuple[str, ...]] = []
    previous: int | None = None
    current_group: list[str] = []
    missing = 0
    boundaries = 0
    for period_id in period_ids:
        numeric_id = int(period_id)
        if previous is not None and numeric_id == previous:
            current_group.append(period_id)
            continue
        if len(current_group) > 1:
            aliases.append(tuple(current_group))
        if previous is not None:
            distance = period_distance(current_group[0], period_id)
            if distance is None:
                boundaries += 1
            elif distance > 1:
                gap = MissingPeriodRange(previous + 1, numeric_id - 1)
                ranges.append(gap)
                missing += gap.count
        previous = numeric_id
        current_group = [period_id]
    if len(current_group) > 1:
        aliases.append(tuple(current_group))
    return MissingPeriodReport(tuple(ranges), missing, tuple(aliases), boundaries)


class HistoryRepository:
    """A file-backed result repository. Call initialize() before use."""

    def __init__(self, path: str | Path) -> None:
        if str(path) == ":memory:":
            raise ValueError("Use a file path; each operation opens its own SQLite connection.")
        self.path = Path(path).expanduser().resolve()

    def _connect(self, *, create: bool = False, readonly: bool = False) -> sqlite3.Connection:
        if not create and not self.path.is_file():
            raise DatabaseError("Database does not exist. Call initialize() first.")
        mode = "rwc" if create else ("ro" if readonly else "rw")
        connection: sqlite3.Connection | None = None
        try:
            # URI mode=rw/ro prevents accidentally recreating a database removed
            # between the existence check and sqlite3.connect(). as_uri() also
            # escapes spaces and literal '?'/'#' in user-chosen file paths.
            connection = sqlite3.connect(f"{self.path.as_uri()}?mode={mode}", uri=True, timeout=5.0)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA busy_timeout = 5000")
            return connection
        except sqlite3.DatabaseError as exc:
            if connection is not None:
                connection.close()
            raise DatabaseError(f"Cannot open the local SQLite database: {exc}") from exc

    @staticmethod
    def _check_results_columns(connection: sqlite3.Connection) -> None:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(results)")}
        expected = {
            "period_id",
            "number",
            "colour",
            "size",
            "timestamp",
            "imported_at",
            "source_name",
        }
        if columns != expected:
            raise DatabaseError("The results table does not match the supported schema.")

    @classmethod
    def _check_schema(cls, connection: sqlite3.Connection) -> None:
        try:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version != SCHEMA_VERSION:
                raise DatabaseError(
                    f"Unsupported database schema {version}; expected {SCHEMA_VERSION}."
                )
            cls._check_results_columns(connection)
            for table, expected in {
                "result_provenance": {"period_id", "collection_timestamp", "timestamp_kind"},
                "import_runs": {
                    "id",
                    "started_at",
                    "source_name",
                    "inserted",
                    "duplicates",
                    "conflicts",
                },
                "conflict_records": {
                    "id",
                    "import_run_id",
                    "period_id",
                    "existing_record",
                    "incoming_record",
                },
            }.items():
                columns = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
                if columns != expected:
                    raise DatabaseError(f"The {table} table does not match the supported schema.")
        except sqlite3.DatabaseError as exc:
            raise DatabaseError(
                f"The database is corrupt or is not a valid SQLite file: {exc}"
            ) from exc

    @staticmethod
    def _create_phase2_tables(connection: sqlite3.Connection) -> None:
        connection.execute(
            """CREATE TABLE result_provenance (
                period_id TEXT PRIMARY KEY NOT NULL REFERENCES results(period_id),
                collection_timestamp TEXT NOT NULL,
                timestamp_kind TEXT NOT NULL CHECK(timestamp_kind IN ('event', 'collection'))
            )"""
        )
        connection.execute(
            """INSERT INTO result_provenance(period_id, collection_timestamp, timestamp_kind)
               SELECT period_id, imported_at, 'event' FROM results"""
        )
        connection.execute(
            """CREATE TABLE import_runs (
                id INTEGER PRIMARY KEY,
                started_at TEXT NOT NULL,
                source_name TEXT NOT NULL,
                inserted INTEGER NOT NULL CHECK(inserted >= 0),
                duplicates INTEGER NOT NULL CHECK(duplicates >= 0),
                conflicts INTEGER NOT NULL CHECK(conflicts >= 0)
            )"""
        )
        connection.execute(
            """CREATE TABLE conflict_records (
                id INTEGER PRIMARY KEY,
                import_run_id INTEGER NOT NULL REFERENCES import_runs(id),
                period_id TEXT NOT NULL,
                existing_record TEXT NOT NULL,
                incoming_record TEXT NOT NULL
            )"""
        )
        connection.execute("CREATE INDEX conflict_period_idx ON conflict_records(period_id)")

    def initialize(self) -> None:
        """Create schema2, or migrate Phase1 without altering its result table.

        Newer schema versions are refused, never downgraded. Version0 files
        can only be adopted when they do not already contain user tables;
        unrelated data is not silently treated as an application database.
        The schema lock precedes version checks so simultaneous application
        launches can safely initialize the same new file.
        """
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.is_file():
            preflight = self._connect(readonly=True)
            try:
                version = preflight.execute("PRAGMA user_version").fetchone()[0]
                if version == 1:
                    self._check_results_columns(preflight)
            except sqlite3.DatabaseError as exc:
                raise DatabaseError(f"Cannot inspect the SQLite database: {exc}") from exc
            finally:
                preflight.close()
            if version == 1:
                # No writer transaction is held during online backup. The migration
                # rechecks the version after acquiring its own exclusive writer lock.
                BackupManager(self).create_backup(reason="pre-migration")
        connection = self._connect(create=True)
        try:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                version = connection.execute("PRAGMA user_version").fetchone()[0]
                if version > SCHEMA_VERSION or version < 0:
                    raise DatabaseError(f"Unsupported database schema version {version}.")
                if version == SCHEMA_VERSION:
                    self._check_schema(connection)
                    return
                if version == 1:
                    self._check_results_columns(connection)
                    self._create_phase2_tables(connection)
                    connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                    self._check_schema(connection)
                    return
                if connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchone():
                    raise DatabaseError(
                        "Unversioned database contains existing tables and cannot be "
                        "migrated automatically. Choose a new database file."
                    )
                connection.execute(
                    """CREATE TABLE results (
                        period_id TEXT PRIMARY KEY NOT NULL
                            CHECK(length(period_id) BETWEEN 1 AND 64
                                  AND period_id NOT GLOB '*[^0-9]*'),
                        number INTEGER NOT NULL
                            CHECK(typeof(number) = 'integer' AND number BETWEEN 0 AND 9),
                        colour TEXT NOT NULL CHECK(colour IN
                            ('red', 'green', 'violet', 'red+violet', 'green+violet')),
                        size TEXT NOT NULL CHECK(size IN ('small', 'big')),
                        timestamp TEXT NOT NULL,
                        imported_at TEXT NOT NULL,
                        source_name TEXT NOT NULL
                    )"""
                )
                connection.execute("CREATE INDEX results_timestamp_idx ON results(timestamp)")
                self._create_phase2_tables(connection)
                connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                self._check_schema(connection)
        except sqlite3.DatabaseError as exc:
            raise DatabaseError(f"Cannot initialize the SQLite database: {exc}") from exc
        finally:
            connection.close()

    @staticmethod
    def _integration_schema(connection: sqlite3.Connection) -> None:
        """Add receiver metadata without changing the existing schema or prediction keys."""
        connection.execute(
            """CREATE TABLE IF NOT EXISTS history_stream (
                id INTEGER PRIMARY KEY CHECK(id=1), game_id TEXT NOT NULL
            )"""
        )
        connection.execute(
            """CREATE TABLE IF NOT EXISTS history_receipts (
                import_run_id INTEGER PRIMARY KEY REFERENCES import_runs(id),
                source_id TEXT NOT NULL,
                game_id TEXT,
                batch_id TEXT,
                payload_sha256 TEXT,
                collected_at TEXT NOT NULL,
                synchronized_at TEXT NOT NULL,
                invalid_rows INTEGER NOT NULL CHECK(invalid_rows >= 0),
                UNIQUE(source_id, batch_id)
            )"""
        )
        connection.execute(
            """CREATE TABLE IF NOT EXISTS history_record_origin (
                period_id TEXT PRIMARY KEY REFERENCES results(period_id),
                import_run_id INTEGER NOT NULL REFERENCES history_receipts(import_run_id)
            )"""
        )
        connection.execute(
            """CREATE TABLE IF NOT EXISTS history_sync_errors (
                id INTEGER PRIMARY KEY, occurred_at TEXT NOT NULL,
                source_id TEXT NOT NULL, kind TEXT NOT NULL, message TEXT NOT NULL
            )"""
        )

    @staticmethod
    def _has_integration(connection: sqlite3.Connection) -> bool:
        return (
            connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='history_receipts'"
            ).fetchone()
            is not None
        )

    @staticmethod
    def _find_receipt(
        connection: sqlite3.Connection, batch: HistoricalBatch
    ) -> InsertReport | None:
        if batch.batch_id is None:
            return None
        row = connection.execute(
            "SELECT b.payload_sha256, i.inserted, i.duplicates, i.conflicts "
            "FROM history_receipts b JOIN import_runs i ON i.id=b.import_run_id "
            "WHERE b.source_id=? AND b.batch_id=?",
            (batch.source_id, batch.batch_id),
        ).fetchone()
        if row is None:
            return None
        if row["payload_sha256"] != batch.payload_sha256:
            raise BatchIdentityConflict(
                "This batch ID was already accepted with different content."
            )
        return InsertReport(row["inserted"], row["duplicates"], row["conflicts"])

    def receipt(self, batch: HistoricalBatch) -> InsertReport | None:
        if batch.batch_id is None or not self.path.is_file():
            return None
        connection = self._connect(readonly=True)
        try:
            self._check_schema(connection)
            return (
                self._find_receipt(connection, batch) if self._has_integration(connection) else None
            )
        finally:
            connection.close()

    def integration_status(
        self, period_id: str | None = None, *, source_id: str | None = None
    ) -> dict:
        """Persisted receiver facts, without carrying any pairing secrets or live-session state."""
        result = {
            "game_id": None,
            "last_sync": None,
            "last_error": None,
            "latest_origin": None,
            "recent_errors": [],
            "revision": (0, 0),
        }
        if not self.path.is_file():
            return result
        connection = self._connect(readonly=True)
        try:
            self._check_schema(connection)
            if not self._has_integration(connection):
                return result
            with connection:
                connection.execute("BEGIN")
                parameters = () if source_id is None else (source_id,)
                receipt_filter = "" if source_id is None else "WHERE b.source_id=? "
                error_filter = "" if source_id is None else "WHERE source_id=? "
                stream = connection.execute(
                    "SELECT game_id FROM history_stream WHERE id=1"
                ).fetchone()
                last = connection.execute(
                    "SELECT b.*, i.inserted, i.duplicates, "
                    "i.conflicts FROM history_receipts b "
                    "JOIN import_runs i ON i.id=b.import_run_id "
                    f"{receipt_filter}ORDER BY b.import_run_id DESC LIMIT 1",
                    parameters,
                ).fetchone()
                errors = [
                    dict(row)
                    for row in connection.execute(
                        "SELECT id, occurred_at, source_id, kind, message FROM history_sync_errors "
                        f"{error_filter}ORDER BY id DESC LIMIT 10",
                        parameters,
                    )
                ]
                origin = (
                    connection.execute(
                        "SELECT b.game_id, b.source_id FROM history_record_origin o "
                        "JOIN history_receipts b USING (import_run_id) WHERE o.period_id=?",
                        (period_id,),
                    ).fetchone()
                    if period_id is not None
                    else None
                )
            return {
                "game_id": stream["game_id"] if stream else None,
                "last_sync": {
                    key: last[key]
                    for key in (
                        "source_id",
                        "game_id",
                        "batch_id",
                        "collected_at",
                        "synchronized_at",
                        "inserted",
                        "duplicates",
                        "conflicts",
                        "invalid_rows",
                    )
                }
                if last
                else None,
                "last_error": errors[0] if errors else None,
                "recent_errors": errors,
                "revision": (
                    last["import_run_id"] if last else 0,
                    errors[0]["id"] if errors else 0,
                ),
                "latest_origin": dict(origin) if origin else None,
            }
        finally:
            connection.close()

    def collection_revision(self) -> tuple[int, tuple[int, int]]:
        """Lightweight signal for new history and for syncs that only rejected rows."""
        connection = self._connect(readonly=True)
        try:
            self._check_schema(connection)
            with connection:
                connection.execute("BEGIN")
                count = connection.execute("SELECT COUNT(*) FROM results").fetchone()[0]
                if not self._has_integration(connection):
                    return count, (0, 0)
                receipt, error = connection.execute(
                    "SELECT COALESCE((SELECT MAX(import_run_id) FROM history_receipts), 0), "
                    "COALESCE((SELECT MAX(id) FROM history_sync_errors), 0)"
                ).fetchone()
                return count, (receipt, error)
        finally:
            connection.close()

    def record_sync_error(self, source_id: str, kind: str, message: str) -> None:
        self.initialize()
        connection = self._connect()
        try:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                self._integration_schema(connection)
                connection.execute(
                    "INSERT INTO history_sync_errors(occurred_at, source_id, kind, message) "
                    "VALUES (?, ?, ?, ?)",
                    (
                        datetime.now(UTC).isoformat(timespec="microseconds"),
                        source_id,
                        kind,
                        message,
                    ),
                )
        finally:
            connection.close()

    def check_receiver_integrity(self) -> None:
        """Check the database before opening an external collection session."""
        self.initialize()
        connection = self._connect(readonly=True)
        try:
            with connection:
                connection.execute("BEGIN")
                healthy = all(row[0] == "ok" for row in connection.execute("PRAGMA quick_check"))
                broken_ref = connection.execute("PRAGMA foreign_key_check").fetchone()
                missing_origin = connection.execute(
                    "SELECT 1 FROM results r LEFT JOIN result_provenance p USING (period_id) "
                    "WHERE p.period_id IS NULL LIMIT 1"
                ).fetchone()
                if not healthy or broken_ref or missing_origin:
                    raise DatabaseError("The history database failed its integrity check.")
        finally:
            connection.close()

    def import_records(
        self, records: Iterable[ResultRecord], source_name: str = ""
    ) -> InsertReport:
        return self._import_records(records, source_name, None)[0]

    def receive_records(
        self,
        records: Iterable[ResultRecord],
        source_name: str,
        batch: HistoricalBatch,
    ) -> tuple[InsertReport, bool]:
        """Commit history, first-seen provenance, and an optional retry receipt atomically."""
        return self._import_records(records, source_name, batch)

    def _import_records(
        self,
        records: Iterable[ResultRecord],
        source_name: str,
        batch: HistoricalBatch | None,
    ) -> tuple[InsertReport, bool]:
        """Validate the entire batch, then insert in one transaction.

        Identical records are duplicates. A previously stored period with
        different result fields is a conflict: it is counted and preserved,
        never overwritten. Any storage failure rolls back the whole batch.
        """
        if not isinstance(source_name, str):
            raise ValueError("Source name must be a string.")
        if len(source_name) > 4096 or "\x00" in source_name:
            raise ValueError("Source name must contain at most 4096 characters and no NUL bytes.")
        collected_now = datetime.now(UTC)
        validated: list[ResultRecord] = []
        for record in records:
            if not isinstance(record, ResultRecord):
                raise ValueError("All imported records must be ResultRecord instances.")
            # Reconstruct to protect the persistence boundary even if a caller
            # deliberately bypassed a frozen dataclass's initialization.
            validated.append(
                ResultRecord(
                    record.period_id,
                    record.number,
                    record.colour,
                    record.size,
                    record.timestamp,
                    collection_timestamp=record.collection_timestamp or collected_now,
                    data_source=record.data_source or source_name,
                    timestamp_kind=record.timestamp_kind,
                )
            )
        inserted = duplicates = conflicts = 0
        imported_at = collected_now.isoformat(timespec="microseconds")
        connection = self._connect()
        try:
            self._check_schema(connection)
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                if batch is not None:
                    self._integration_schema(connection)
                    previous = self._find_receipt(connection, batch)
                    if previous is not None:
                        return previous, True
                    stream = connection.execute(
                        "SELECT game_id FROM history_stream WHERE id=1"
                    ).fetchone()
                    if stream and batch.game_id != stream["game_id"]:
                        raise ValueError("This database is paired with a different game ID.")
                    if stream is None and batch.game_id is not None:
                        connection.execute(
                            "INSERT INTO history_stream VALUES (1, ?)", (batch.game_id,)
                        )
                run_id = connection.execute(
                    "INSERT INTO import_runs"
                    "(started_at, source_name, inserted, duplicates, conflicts) "
                    "VALUES (?, ?, 0, 0, 0)",
                    (imported_at, source_name),
                ).lastrowid
                if batch is not None:
                    connection.execute(
                        "INSERT INTO history_receipts "
                        "(import_run_id, source_id, game_id, batch_id, payload_sha256, "
                        "collected_at, "
                        "synchronized_at, invalid_rows) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            run_id,
                            batch.source_id,
                            batch.game_id,
                            batch.batch_id,
                            batch.payload_sha256,
                            batch.collected_at.isoformat(timespec="microseconds"),
                            imported_at,
                            batch.invalid_rows,
                        ),
                    )
                for record in validated:
                    values = (
                        record.period_id,
                        record.number,
                        record.colour,
                        record.size,
                        record.timestamp.isoformat(timespec="microseconds"),
                    )
                    cursor = connection.execute(
                        """INSERT INTO results
                           (period_id, number, colour, size, timestamp, imported_at, source_name)
                           VALUES (?, ?, ?, ?, ?, ?, ?)
                           ON CONFLICT(period_id) DO NOTHING""",
                        (*values, imported_at, record.data_source or source_name),
                    )
                    if cursor.rowcount == 1:
                        connection.execute(
                            "INSERT INTO result_provenance "
                            "(period_id, collection_timestamp, timestamp_kind) VALUES (?, ?, ?)",
                            (
                                record.period_id,
                                record.collection_timestamp.isoformat(timespec="microseconds")
                                if record.collection_timestamp
                                else imported_at,
                                record.timestamp_kind,
                            ),
                        )
                        if batch is not None:
                            connection.execute(
                                "INSERT INTO history_record_origin VALUES (?, ?)",
                                (record.period_id, run_id),
                            )
                        inserted += 1
                        continue
                    existing = connection.execute(
                        "SELECT r.*, p.collection_timestamp, p.timestamp_kind "
                        "FROM results r JOIN result_provenance p USING (period_id) "
                        "WHERE r.period_id = ?",
                        (record.period_id,),
                    ).fetchone()
                    same_payload = existing is not None and (
                        existing["number"],
                        existing["colour"],
                        existing["size"],
                    ) == (record.number, record.colour, record.size)
                    same_time = existing is not None and (
                        existing["timestamp_kind"] == "collection"
                        or record.timestamp_kind == "collection"
                        or existing["timestamp"] == values[4]
                    )
                    if same_payload and same_time:
                        duplicates += 1
                        if batch is not None:
                            connection.execute(
                                "INSERT INTO history_record_origin VALUES (?, ?) "
                                "ON CONFLICT(period_id) DO NOTHING",
                                (record.period_id, run_id),
                            )
                    else:
                        conflicts += 1
                        if existing is None:
                            raise DatabaseError("Existing result is missing collection provenance.")
                        connection.execute(
                            "INSERT INTO conflict_records "
                            "(import_run_id, period_id, existing_record, incoming_record) "
                            "VALUES (?, ?, ?, ?)",
                            (
                                run_id,
                                record.period_id,
                                _record_json(self._from_row(existing)),
                                _record_json(record),
                            ),
                        )
                connection.execute(
                    "UPDATE import_runs SET inserted=?, duplicates=?, conflicts=? WHERE id=?",
                    (inserted, duplicates, conflicts, run_id),
                )
                if batch is not None:
                    connection.execute(
                        "UPDATE history_receipts SET synchronized_at=? WHERE import_run_id=?",
                        (datetime.now(UTC).isoformat(timespec="microseconds"), run_id),
                    )
        finally:
            connection.close()
        return InsertReport(inserted, duplicates, conflicts), False

    def latest_record(self, period_id: str) -> ResultRecord | None:
        connection = self._connect(readonly=True)
        try:
            self._check_schema(connection)
            row = connection.execute(
                "SELECT r.*, p.collection_timestamp, p.timestamp_kind "
                "FROM results r JOIN result_provenance p USING (period_id) WHERE r.period_id=?",
                (period_id,),
            ).fetchone()
            return self._from_row(row) if row else None
        finally:
            connection.close()

    def fetch_records(
        self, limit: int | None = None, *, newest_first: bool = False
    ) -> list[ResultRecord]:
        """Return results in numeric period order (oldest IDs first by default).

        If supplied, limit selects the first N records in that order.
        """
        if limit is not None and (type(limit) is not int or limit < 0):
            raise ValueError("Limit must be a non-negative integer or None.")
        connection = self._connect(readonly=True)
        try:
            self._check_schema(connection)
            query = (
                "SELECT r.*, p.collection_timestamp, p.timestamp_kind FROM results r "
                "JOIN result_provenance p USING (period_id) "
            )
            # Use the same digit-string order in both directions, including IDs
            # longer than a SQLite integer. Apply the limit after ordering.
            order = (
                "length(ltrim(period_id, '0')) DESC, ltrim(period_id, '0') DESC, "
                "length(period_id) DESC, period_id DESC"
                if newest_first else _PERIOD_ORDER
            )
            query += f"ORDER BY {order}"
            rows = (
                connection.execute(query, ())
                if limit is None
                else connection.execute(query + " LIMIT ?", (limit,))
            )
            return [self._from_row(row) for row in rows]
        finally:
            connection.close()

    @staticmethod
    def _from_row(row: sqlite3.Row) -> ResultRecord:
        return ResultRecord(
            row["period_id"],
            row["number"],
            row["colour"],
            row["size"],
            datetime.fromisoformat(row["timestamp"]),
            collection_timestamp=datetime.fromisoformat(row["collection_timestamp"]),
            data_source=row["source_name"],
            timestamp_kind=row["timestamp_kind"],
        )

    def metrics(self) -> CollectionMetrics:
        """Persisted import counters since schema2 migration (not process lifetime)."""
        connection = self._connect(readonly=True)
        try:
            self._check_schema(connection)
            row = connection.execute(
                "SELECT COUNT(*), COALESCE(SUM(inserted),0), COALESCE(SUM(duplicates),0), "
                "COALESCE(SUM(conflicts),0) FROM import_runs"
            ).fetchone()
            return CollectionMetrics(*row)
        finally:
            connection.close()

    def fetch_conflicts(self, limit: int = 100) -> list[dict]:
        """Return recent persisted conflicts with their import provenance.

        The display limit is bounded independently of the retained audit history.
        Existing and incoming JSON snapshots remain available for human review.
        """
        if type(limit) is not int or not 0 <= limit <= 10_000:
            raise ValueError("Conflict limit must be an integer from 0 through 10000.")
        connection = self._connect(readonly=True)
        try:
            self._check_schema(connection)
            rows = connection.execute(
                "SELECT c.id, c.period_id, i.started_at AS detected_at, i.source_name, "
                "c.existing_record AS existing_json, c.incoming_record AS incoming_json "
                "FROM conflict_records c JOIN import_runs i ON i.id=c.import_run_id "
                "ORDER BY c.id DESC LIMIT ?",
                (limit,),
            )
            return [dict(row) for row in rows]
        finally:
            connection.close()

    def count_records(self) -> int:
        connection = self._connect(readonly=True)
        try:
            self._check_schema(connection)
            return int(connection.execute("SELECT COUNT(*) FROM results").fetchone()[0])
        finally:
            connection.close()

    def detect_missing_periods(self) -> MissingPeriodReport:
        """Return compact interior gaps in the numeric period sequence."""
        connection = self._connect(readonly=True)
        try:
            self._check_schema(connection)
            rows = connection.execute(f"SELECT period_id FROM results ORDER BY {_PERIOD_ORDER}")
            return _missing_report(row[0] for row in rows)
        finally:
            connection.close()

    def status(self) -> DatabaseStatus:
        connection = self._connect(readonly=True)
        try:
            self._check_schema(connection)
            periods = [
                row[0]
                for row in connection.execute(
                    f"SELECT period_id FROM results ORDER BY {_PERIOD_ORDER}"
                )
            ]
            missing = _missing_report(periods)
            return DatabaseStatus(
                self.path,
                len(periods),
                missing.total_missing,
                periods[0] if periods else None,
                periods[-1] if periods else None,
                SCHEMA_VERSION,
                missing.ambiguous_numeric_ids,
            )
        finally:
            connection.close()

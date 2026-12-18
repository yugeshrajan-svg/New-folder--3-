"""Keep generated features up to date with the stored history.

The features live in their own file beside the history database. They are
derived data: deleting the file loses nothing that a refresh cannot rebuild,
and the history database and its backups stay exactly as they were.

Each row carries a digest of every earlier result in its segment. A row is
recalculated only when that digest changes, which covers new results, late
results that fill a gap, and results that are no longer stored.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import zlib
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from .colour import membership_counts
from .database import DatabaseError, HistoryRepository
from .domain import ResultRecord
from .feature_engine import (
    CATALOGUE,
    CATALOGUE_VERSION,
    CONTEXT_LEVELS,
    MAX_LAG,
    Feature,
    compute_features,
    dataset_features,
    decode,
)
from .features import FeatureDataset, FeatureRow
from .research_sequence import SequenceReport, build_sequence
from .statistics import COLOUR_LABELS, SIZE_LABELS

CHUNK = 4096
_STORE_VERSION = "1"
_TABLES = {"feature_store_meta", "feature_rows", "update_log"}


class FeatureStoreError(DatabaseError):
    """The feature file is missing, out of date, or not one this app made."""


@dataclass(frozen=True, slots=True)
class FeatureUpdate:
    status: str  # "updated", "unchanged" or "failed"
    trigger: str
    records: int = 0
    new_rows: int = 0
    recalculated_rows: int = 0
    unchanged_rows: int = 0
    removed_rows: int = 0
    duplicates_rejected: int = 0
    conflicts: int = 0
    feature_count: int = len(CATALOGUE)
    training_rows: dict[int, int] = field(default_factory=lambda: dict.fromkeys(CONTEXT_LEVELS, 0))
    duration_seconds: float = 0.0
    message: str = ""


@dataclass(frozen=True, slots=True)
class TrainingSet:
    """Rows with at least ``level`` past results; nothing in ``values`` is blank.

    ``values`` holds only information from before each record. The records
    themselves are the outcomes and are kept apart from the features.
    """

    level: int
    features: tuple[Feature, ...]
    values: np.ndarray
    records: tuple[ResultRecord, ...]
    segment_ids: tuple[int, ...]
    sequence: SequenceReport

    def as_dataset(self) -> FeatureDataset:
        """The Phase 2 form, so its walk-forward folds apply unchanged."""
        return FeatureDataset(
            tuple(
                FeatureRow(
                    target_period_id=record.period_id,
                    target_timestamp=record.timestamp if record.timestamp_kind == "event" else None,
                    event_timestamp_available=record.timestamp_kind == "event",
                    segment_id=segment_id,
                    features={
                        feature.name: decode(feature, value)
                        for feature, value in zip(self.features, values, strict=True)
                    },
                    number=record.number,
                    colour=record.colour,
                    size=record.size,
                )
                for record, segment_id, values in zip(
                    self.records, self.segment_ids, self.values, strict=True
                )
            ),
            tuple(feature.name for feature in self.features),
            len(self.sequence.items) - len(self.records),
            self.sequence.order,
            self.sequence.chronology_verified,
            self.sequence.warnings,
            MAX_LAG,
            self.level,
        )


def store_path(database: str | Path) -> Path:
    path = Path(database)
    return path.with_name(path.name.removesuffix(".sqlite3") + ".features.sqlite3")


def distributions(records: list[ResultRecord]) -> dict:
    """Current counts. Membership counts overlap, so they can exceed the total."""
    fields = {
        name: Counter(getattr(row, name) for row in records)
        for name in ("number", "colour", "size")
    }
    return {
        "records": len(records),
        "number": {str(number): fields["number"][number] for number in range(10)},
        "exact_colour": {label: fields["colour"][label] for label in COLOUR_LABELS},
        "colour_membership": membership_counts(records),
        "size": {label: fields["size"][label] for label in SIZE_LABELS},
    }


def _signatures(segment: tuple[ResultRecord, ...]) -> list[bytes]:
    """Digest of the results before each row; a row's own outcome is not part of it."""
    digest, signatures = b"", []
    for row in segment:
        signatures.append(digest)
        outcome = f"{row.number}|{row.colour}|{row.size}".encode()
        digest = hashlib.sha256(digest + outcome).digest()[:16]
    return signatures


def _pack(values: np.ndarray) -> bytes:
    return zlib.compress(values.astype("<f8").tobytes(), 1)


def _unpack(blob: bytes) -> np.ndarray:
    return np.frombuffer(zlib.decompress(blob), dtype="<f8")


def _stale_parts(stale: list[bool]) -> Iterator[tuple[int, int]]:
    """Consecutive rows to recalculate, at most ``CHUNK`` at a time."""
    start = None
    for index, value in enumerate([*stale, False]):
        if value and start is None:
            start = index
        if start is not None and (not value or index - start == CHUNK):
            yield start, index
            start = index if value else None


class FeatureStore:
    def __init__(self, repository: HistoryRepository) -> None:
        self.repository = repository
        self.path = store_path(repository.path)

    @contextmanager
    def _connection(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        if not write and not self.path.is_file():
            raise FeatureStoreError("No features have been generated yet. Refresh features first.")
        mode = "rwc" if write else "ro"
        connection = sqlite3.connect(f"{self.path.as_uri()}?mode={mode}", uri=True, timeout=30)
        try:
            connection.row_factory = sqlite3.Row
            with connection:
                if write:
                    # Held while the history is read, so two refreshes cannot interleave.
                    connection.execute("BEGIN IMMEDIATE")
                self._check_schema(connection, create=write)
                yield connection
        finally:
            connection.close()

    def _check_schema(self, connection: sqlite3.Connection, *, create: bool) -> None:
        present = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        if not present and create:
            connection.execute(
                "CREATE TABLE feature_store_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            connection.execute("""CREATE TABLE feature_rows (
                period_id TEXT PRIMARY KEY NOT NULL,
                context INTEGER NOT NULL,
                signature BLOB NOT NULL,
                features BLOB NOT NULL
            )""")
            connection.execute("CREATE INDEX feature_rows_context_idx ON feature_rows(context)")
            connection.execute("""CREATE TABLE update_log (
                id INTEGER PRIMARY KEY,
                finished_at TEXT NOT NULL,
                trigger TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('updated','unchanged','failed')),
                records INTEGER NOT NULL,
                new_rows INTEGER NOT NULL,
                recalculated_rows INTEGER NOT NULL,
                unchanged_rows INTEGER NOT NULL,
                removed_rows INTEGER NOT NULL,
                duplicates INTEGER NOT NULL,
                conflicts INTEGER NOT NULL,
                feature_count INTEGER NOT NULL,
                catalogue_version TEXT NOT NULL,
                training_rows TEXT NOT NULL,
                distributions TEXT,
                duration_seconds REAL NOT NULL,
                message TEXT NOT NULL
            )""")
            connection.execute(
                "INSERT INTO feature_store_meta VALUES ('store_version', ?)", (_STORE_VERSION,)
            )
            return
        if present != _TABLES or self._meta(connection, "store_version") != _STORE_VERSION:
            raise FeatureStoreError(
                f"{self.path.name} is not a feature file this version can use. It was left "
                "unchanged; move it away and refresh to generate a new one."
            )

    @staticmethod
    def _meta(connection: sqlite3.Connection, key: str) -> str | None:
        row = connection.execute(
            "SELECT value FROM feature_store_meta WHERE key=?", (key,)
        ).fetchone()
        return row[0] if row else None

    def _history(self) -> tuple[list[ResultRecord], SequenceReport]:
        records = self.repository.fetch_records()
        return records, build_sequence(records, order="period")

    def update(
        self,
        *,
        trigger: str = "manual",
        duplicates: int = 0,
        conflicts: int = 0,
        log_unchanged: bool = True,
    ) -> FeatureUpdate:
        """Bring the features in line with the stored history and log the result.

        This never raises for a failure: the history is already saved when it
        runs, and derived data must not make a saved import look lost.
        """
        started = time.perf_counter()
        counts = {
            "trigger": trigger,
            "duplicates_rejected": duplicates,
            "conflicts": conflicts,
        }
        try:
            if not self.repository.path.is_file():
                raise DatabaseError(f"Database not found: {self.repository.path}")
            if not self.path.is_file() and not self.repository.count_records():
                return FeatureUpdate(status="unchanged", message="No records stored.", **counts)
            with self._connection(write=True) as connection:
                result, current = self._refresh(connection, counts, started)
                if result.status != "unchanged" or log_unchanged:
                    self._write_log(connection, result, current)
                return result
        except Exception as exc:  # see the docstring
            result = FeatureUpdate(
                status="failed",
                message=str(exc) or type(exc).__name__,
                duration_seconds=time.perf_counter() - started,
                **counts,
            )
            self._log_failure(result)
            return result

    def _refresh(
        self, connection: sqlite3.Connection, counts: dict, started: float
    ) -> tuple[FeatureUpdate, dict]:
        records, sequence = self._history()
        stored = {
            row["period_id"]: row["signature"]
            for row in connection.execute("SELECT period_id, signature FROM feature_rows")
        }
        version = self._meta(connection, "catalogue_version")
        rebuild = version != CATALOGUE_VERSION
        new = recalculated = 0
        training_rows = dict.fromkeys(CONTEXT_LEVELS, 0)
        for segment in sequence.segments:
            signatures = _signatures(segment)
            for level in CONTEXT_LEVELS:
                training_rows[level] += max(len(segment) - level, 0)
            stale = [
                rebuild or stored.get(row.period_id) != signature
                for row, signature in zip(segment, signatures, strict=True)
            ]
            for start, stop in _stale_parts(stale):
                values = compute_features(segment[:stop], start=start)
                connection.executemany(
                    "INSERT OR REPLACE INTO feature_rows VALUES (?, ?, ?, ?)",
                    (
                        (segment[index].period_id, index, signatures[index], _pack(row))
                        for index, row in enumerate(values, start)
                    ),
                )
                known = sum(segment[index].period_id in stored for index in range(start, stop))
                recalculated += known
                new += stop - start - known
        removed = stored.keys() - {row.period_id for row in records}
        connection.executemany(
            "DELETE FROM feature_rows WHERE period_id=?", ((period,) for period in removed)
        )
        if rebuild:
            connection.execute(
                "INSERT OR REPLACE INTO feature_store_meta VALUES ('catalogue_version', ?)",
                (CATALOGUE_VERSION,),
            )
        changed = new + recalculated + len(removed)
        if rebuild and stored:
            message = "The feature list changed, so every row was recalculated."
        elif changed:
            message = f"{new} new, {recalculated} recalculated, {len(removed)} removed."
        else:
            message = "Features already match the stored history."
        result = FeatureUpdate(
            status="updated" if changed else "unchanged",
            records=len(records),
            new_rows=new,
            recalculated_rows=recalculated,
            unchanged_rows=len(records) - new - recalculated,
            removed_rows=len(removed),
            training_rows=training_rows,
            duration_seconds=time.perf_counter() - started,
            message=message,
            **counts,
        )
        return result, distributions(records)

    @staticmethod
    def _write_log(
        connection: sqlite3.Connection, result: FeatureUpdate, current: dict | None
    ) -> None:
        connection.execute(
            "INSERT INTO update_log VALUES (NULL,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                datetime.now(UTC).isoformat(timespec="seconds"),
                result.trigger,
                result.status,
                result.records,
                result.new_rows,
                result.recalculated_rows,
                result.unchanged_rows,
                result.removed_rows,
                result.duplicates_rejected,
                result.conflicts,
                result.feature_count,
                CATALOGUE_VERSION,
                json.dumps(result.training_rows),
                json.dumps(current) if current else None,
                result.duration_seconds,
                result.message,
            ),
        )

    def _log_failure(self, result: FeatureUpdate) -> None:
        """Best effort: whatever stopped the refresh may also stop the log entry."""
        if not self.repository.path.is_file():
            return
        try:
            with self._connection(write=True) as connection:
                self._write_log(connection, result, None)
        except (sqlite3.Error, OSError, FeatureStoreError):
            pass

    def log(self, limit: int = 100) -> list[dict]:
        """Most recent refreshes first; empty when none has run."""
        if type(limit) is not int or limit < 1:
            raise ValueError("limit must be a positive integer")
        if not self.path.is_file():
            return []
        with self._connection() as connection:
            rows = connection.execute("SELECT * FROM update_log ORDER BY id DESC LIMIT ?", (limit,))
            return [
                {
                    **dict(row),
                    "training_rows": {
                        int(level): count
                        for level, count in json.loads(row["training_rows"]).items()
                    },
                    "distributions": json.loads(row["distributions"] or "null"),
                }
                for row in rows
            ]

    def is_current(self) -> bool:
        """Whether every stored record has features made from its present history."""
        if not self.path.is_file():
            return not self.repository.count_records()
        _, sequence = self._history()
        expected = {
            row.period_id: signature
            for segment in sequence.segments
            for row, signature in zip(segment, _signatures(segment), strict=True)
        }
        with self._connection() as connection:
            return self._meta(
                connection, "catalogue_version"
            ) == CATALOGUE_VERSION and expected == {
                row["period_id"]: row["signature"]
                for row in connection.execute("SELECT period_id, signature FROM feature_rows")
            }

    def rows(self) -> dict[str, np.ndarray]:
        """Every stored row, with NaN where too little history existed."""
        with self._connection() as connection:
            return {
                row["period_id"]: _unpack(row["features"])
                for row in connection.execute("SELECT period_id, features FROM feature_rows")
            }

    def training_set(self, level: int) -> TrainingSet:
        """Complete rows for one amount of history, refusing features that are out of date."""
        columns = dataset_features(level)
        _, sequence = self._history()
        wanted = {}
        for segment_id, segment in enumerate(sequence.segments):
            for index, signature in enumerate(_signatures(segment)):
                if index >= level:
                    wanted[segment[index].period_id] = (
                        len(wanted),
                        signature,
                        segment[index],
                        segment_id,
                    )
        values = np.full((len(wanted), len(columns)), np.nan)
        found = 0
        with self._connection() as connection:
            current = self._meta(connection, "catalogue_version") == CATALOGUE_VERSION
            if current:
                for row in connection.execute(
                    "SELECT period_id, signature, features FROM feature_rows WHERE context >= ?",
                    (level,),
                ):
                    target = wanted.get(row["period_id"])
                    if target is not None and target[1] == row["signature"]:
                        values[target[0]] = _unpack(row["features"])[columns]
                        found += 1
        if not current or found != len(wanted):
            raise FeatureStoreError(
                "The generated features do not match the stored history. Refresh features first."
            )
        return TrainingSet(
            level,
            tuple(CATALOGUE[column] for column in columns),
            values,
            tuple(item[2] for item in wanted.values()),
            tuple(item[3] for item in wanted.values()),
            sequence,
        )

"""Dataset cleaning, quarantine, partition and prospective-holdout governance.

Three exclusion layers, kept deliberately separate (append-only, like
``learning_store.py``/``sessions.py``):

* ``dataset_quarantine`` judges a raw historical **result** — a period with
  conflicting stored rows under the same period id can never be trusted for
  training, independent of any prediction made against it.
* ``feature_quality_exclusions`` judges one archived **prediction's feature
  reconstruction** (reproduced / unverifiable / differs, from
  ``feedback_verification``/``model_streaks``) — the result itself stays
  intact even when its prediction's inputs cannot be verified.
* ``prediction_exclusions`` judges a prediction's **evaluation eligibility**
  (training cutoff, timing, issued-before-checkpoint) — again, never the
  result it was scored against.

A historical result quarantined in the first table is excluded from training
entirely; one excluded only in the second or third layer keeps its result
fully usable, with only that one prediction's evaluation marked non-comparable.

``dataset_partitions`` persists exact split membership (not a range, since a
range alone cannot be replayed once quarantined periods are excluded from it)
together with a reproducible fingerprint, the feature catalogue version, and
scope identity, so later phases can read back precisely what a split
contained without recomputing anything.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime

from .database import DatabaseError, HistoryRepository
from .dataset_audit import audit_periods
from .domain import ResultRecord
from .evaluation import _fingerprint

_VERSION = "1"
SPLITS = ("train", "validation", "test", "prospective_holdout")
# The dataset_version SelfLearning checks by default when a holdout has been reserved
# with no narrower scope. A caller that reserves under this label protects every
# automatic training/tuning cycle on that repository without further wiring.
DEFAULT_DATASET_VERSION = "live"
FEATURE_OUTCOMES_TO_RECORD = ("unverifiable", "differs")

_TABLES = """
CREATE TABLE dataset_quarantine (
    id INTEGER PRIMARY KEY,
    period_id TEXT NOT NULL,
    ruleset_version TEXT NOT NULL,
    included INTEGER NOT NULL CHECK(included IN (0, 1)),
    reason TEXT,
    decided_at TEXT NOT NULL,
    idempotency_key TEXT NOT NULL
);
CREATE TABLE feature_quality_exclusions (
    id INTEGER PRIMARY KEY,
    ruleset_version TEXT NOT NULL,
    evidence TEXT NOT NULL,
    prediction_id INTEGER,
    period_id TEXT NOT NULL,
    model_id TEXT NOT NULL,
    outcome TEXT NOT NULL,
    diagnosis TEXT,
    difference_kind TEXT,
    decided_at TEXT NOT NULL,
    idempotency_key TEXT NOT NULL
);
CREATE TABLE prediction_exclusions (
    id INTEGER PRIMARY KEY,
    ruleset_version TEXT NOT NULL,
    evidence TEXT NOT NULL,
    prediction_id INTEGER,
    period_id TEXT NOT NULL,
    model_id TEXT NOT NULL,
    comparable INTEGER NOT NULL CHECK(comparable IN (0, 1)),
    reasons_json TEXT NOT NULL,
    decided_at TEXT NOT NULL,
    idempotency_key TEXT NOT NULL
);
CREATE TABLE dataset_partitions (
    id INTEGER PRIMARY KEY,
    dataset_version TEXT NOT NULL,
    split TEXT NOT NULL CHECK(split IN ('train','validation','test','prospective_holdout')),
    source_id TEXT,
    game_id TEXT,
    feature_catalogue_version TEXT NOT NULL,
    cutoff_period TEXT,
    member_count INTEGER NOT NULL,
    membership_digest TEXT NOT NULL,
    membership_json TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    created_at TEXT NOT NULL,
    idempotency_key TEXT NOT NULL
)
"""
_INDEXES = (
    "CREATE UNIQUE INDEX dataset_quarantine_key_idx ON dataset_quarantine(idempotency_key)",
    "CREATE INDEX dataset_quarantine_period_idx ON dataset_quarantine(period_id)",
    "CREATE UNIQUE INDEX feature_quality_exclusions_key_idx "
    "ON feature_quality_exclusions(idempotency_key)",
    "CREATE INDEX feature_quality_exclusions_period_idx ON feature_quality_exclusions(period_id)",
    "CREATE UNIQUE INDEX prediction_exclusions_key_idx ON prediction_exclusions(idempotency_key)",
    "CREATE INDEX prediction_exclusions_period_idx ON prediction_exclusions(period_id)",
    "CREATE UNIQUE INDEX dataset_partitions_key_idx ON dataset_partitions(idempotency_key)",
    "CREATE INDEX dataset_partitions_version_idx ON dataset_partitions(dataset_version, split)",
)
_APPEND_ONLY_TABLES = (
    "dataset_quarantine",
    "feature_quality_exclusions",
    "prediction_exclusions",
    "dataset_partitions",
)
_NO_REPLACE = tuple(
    f"CREATE TRIGGER {table}_no_replace BEFORE INSERT ON {table} "
    f"WHEN EXISTS (SELECT 1 FROM {table} WHERE idempotency_key=NEW.idempotency_key) "
    "BEGIN SELECT RAISE(IGNORE); END"
    for table in _APPEND_ONLY_TABLES
)
_NO_MUTATE = tuple(
    f"CREATE TRIGGER {table}_no_{action.lower()} BEFORE {action} ON {table} "
    f"BEGIN SELECT RAISE(ABORT, '{table} rows are permanent'); END"
    for table in _APPEND_ONLY_TABLES
    for action in ("UPDATE", "DELETE")
)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def _digest(period_ids: Sequence[str]) -> str:
    payload = ",".join(sorted(period_ids, key=int))
    return hashlib.sha256(payload.encode()).hexdigest()


class GovernanceStore:
    """Dataset-governance tables for one history database. Call initialize() first."""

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
                "AND name IN ('dataset_quarantine', 'dataset_governance_meta')"
            )
        }
        if not present:
            return False
        if present == {"dataset_quarantine", "dataset_governance_meta"}:
            row = connection.execute(
                "SELECT value FROM dataset_governance_meta WHERE key='version'"
            ).fetchone()
            if row and row[0] == _VERSION:
                return True
        raise DatabaseError("The governance tables were made by another version; left unchanged.")

    def initialize(self) -> None:
        self.repository.initialize()
        with self._open("rw") as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            if self._ready(connection):
                return
            connection.execute(
                "CREATE TABLE dataset_governance_meta "
                "(key TEXT PRIMARY KEY NOT NULL, value TEXT NOT NULL)"
            )
            connection.execute(
                "INSERT INTO dataset_governance_meta VALUES ('version', ?)", (_VERSION,)
            )
            connection.executescript(_TABLES)
            for statement in _INDEXES:
                connection.execute(statement)
            for statement in _NO_REPLACE:
                connection.execute(statement)
            for statement in _NO_MUTATE:
                connection.execute(statement)

    @contextmanager
    def reader(self) -> Iterator[sqlite3.Connection]:
        with self._open("ro") as connection:
            if not self._ready(connection):
                raise DatabaseError("No governance history is stored yet.")
            yield connection

    @contextmanager
    def writer(self) -> Iterator[sqlite3.Connection]:
        with self._open("rw") as connection:
            self._ready(connection)
            yield connection


def audit_database(repository: HistoryRepository) -> dict:
    """Whole-history audit: period integrity plus database-level consistency checks.

    Distinguishes confirmed defects (independently reproducible from the stored
    rows themselves) from the single-detector flags produced elsewhere
    (``quality_reconciliation.reconcile``) — this function never touches
    prediction tables.
    """
    records = repository.fetch_records()
    periods = audit_periods(records)
    connection = repository._connect(readonly=True)
    try:
        integrity = [row[0] for row in connection.execute("PRAGMA integrity_check")]
        foreign_keys = connection.execute("PRAGMA foreign_key_check").fetchall()
    finally:
        connection.close()
    return {
        "confirmed_defects": {
            "conflicting_period_ids": periods["conflicting_period_ids"],
            "numeric_aliases": periods["numeric_aliases"],
            "integrity_check": integrity,
            "foreign_key_violations": len(foreign_keys),
        },
        "flags": {
            "duplicate_rows_within_file": periods["duplicate_rows_within_file"],
            "missing_periods": periods["missing_periods"],
            "missing_ranges": periods["missing_ranges"],
            "unquantified_boundaries": periods["unquantified_boundaries"],
        },
        "total_records": len(records),
        "unique_period_ids": periods["unique_period_ids"],
    }


def compute_quarantine_decisions(records: list[ResultRecord]) -> list[dict]:
    """One decision per distinct period id: conflicting stored rows are quarantined.

    Repeated (duplicate) rows agreeing on the same result are not a defect —
    only period ids with genuinely conflicting stored results are excluded,
    because only those cannot be trusted to mean one specific outcome.
    """
    report = audit_periods(records)
    conflicting = set(report["conflicting_period_ids"])
    seen: dict[str, bool] = {}
    decisions = []
    for record in records:
        if record.period_id in seen:
            continue
        seen[record.period_id] = True
        quarantined = record.period_id in conflicting
        decisions.append(
            {
                "period_id": record.period_id,
                "included": not quarantined,
                "reason": "conflicting stored rows for this period" if quarantined else None,
            }
        )
    return decisions


def apply_quarantine(
    store: GovernanceStore, ruleset_version: str, decisions: list[dict], *, when: str | None = None
) -> None:
    """Persist quarantine decisions for one ruleset version (idempotent, append-only).

    Rerunning with the same ``ruleset_version`` changes nothing (the no-replace
    trigger absorbs repeats); a new ``ruleset_version`` adds a fresh, independent
    set of rows alongside the old ones, which are never touched.
    """
    moment = when or _now()
    with store.writer() as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        for decision in decisions:
            connection.execute(
                "INSERT INTO dataset_quarantine "
                "(period_id, ruleset_version, included, reason, decided_at, idempotency_key) "
                "VALUES (?,?,?,?,?,?)",
                (
                    decision["period_id"],
                    ruleset_version,
                    1 if decision["included"] else 0,
                    decision.get("reason"),
                    moment,
                    f"{decision['period_id']}:{ruleset_version}",
                ),
            )


def quarantined_periods(store: GovernanceStore, ruleset_version: str) -> set[str]:
    with store.reader() as connection:
        rows = connection.execute(
            "SELECT period_id FROM dataset_quarantine WHERE ruleset_version=? AND included=0",
            (ruleset_version,),
        ).fetchall()
    return {row[0] for row in rows}


def record_feature_quality_exclusions(
    store: GovernanceStore, ruleset_version: str, row_log: list[dict], *, when: str | None = None
) -> int:
    """Persist feature-reconstruction findings for every non-reproduced prediction row."""
    moment = when or _now()
    written = 0
    with store.writer() as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        for row in row_log:
            outcome = row.get("feature_outcome")
            if outcome not in FEATURE_OUTCOMES_TO_RECORD:
                continue
            key_subject = row.get("prediction_id") or row["period_id"]
            key = f"{row['evidence']}:{key_subject}:{row['model_id']}:{ruleset_version}"
            connection.execute(
                "INSERT INTO feature_quality_exclusions "
                "(ruleset_version, evidence, prediction_id, period_id, model_id, outcome, "
                "diagnosis, difference_kind, decided_at, idempotency_key) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    ruleset_version,
                    row["evidence"],
                    row.get("prediction_id"),
                    row["period_id"],
                    row["model_id"],
                    outcome,
                    row.get("feature_diagnosis"),
                    row.get("feature_difference_kind"),
                    moment,
                    key,
                ),
            )
            written += 1
    return written


def record_prediction_exclusions(
    store: GovernanceStore, ruleset_version: str, row_log: list[dict], *, when: str | None = None
) -> int:
    """Persist evaluation-eligibility findings for every prediction row, comparable or not."""
    moment = when or _now()
    written = 0
    with store.writer() as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        for row in row_log:
            key_subject = row.get("prediction_id") or row["period_id"]
            key = f"{row['evidence']}:{key_subject}:{row['model_id']}:{ruleset_version}"
            connection.execute(
                "INSERT INTO prediction_exclusions "
                "(ruleset_version, evidence, prediction_id, period_id, model_id, comparable, "
                "reasons_json, decided_at, idempotency_key) VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    ruleset_version,
                    row["evidence"],
                    row.get("prediction_id"),
                    row["period_id"],
                    row["model_id"],
                    1 if row["comparable"] else 0,
                    json.dumps(list(row["reasons"]), separators=(",", ":")),
                    moment,
                    key,
                ),
            )
            written += 1
    return written


def persist_partition(
    store: GovernanceStore,
    *,
    dataset_version: str,
    split: str,
    period_ids: Sequence[str],
    records: Sequence[ResultRecord],
    feature_catalogue_version: str,
    source_id: str | None = None,
    game_id: str | None = None,
    cutoff_period: str | None = None,
    when: str | None = None,
) -> None:
    """Persist exact split membership, idempotent per (dataset_version, split)."""
    if split not in SPLITS:
        raise ValueError(f"split must be one of {SPLITS}")
    moment = when or _now()
    member_ids = list(period_ids)
    with store.writer() as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            "INSERT INTO dataset_partitions "
            "(dataset_version, split, source_id, game_id, feature_catalogue_version, "
            "cutoff_period, member_count, membership_digest, membership_json, fingerprint, "
            "created_at, idempotency_key) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                dataset_version,
                split,
                source_id,
                game_id,
                feature_catalogue_version,
                cutoff_period,
                len(member_ids),
                _digest(member_ids),
                json.dumps(sorted(member_ids, key=int), separators=(",", ":")),
                _fingerprint(records),
                moment,
                f"{dataset_version}:{split}",
            ),
        )


def read_partition(store: GovernanceStore, dataset_version: str, split: str) -> dict | None:
    with store.reader() as connection:
        row = connection.execute(
            "SELECT * FROM dataset_partitions WHERE dataset_version=? AND split=?",
            (dataset_version, split),
        ).fetchone()
    if row is None:
        return None
    result = dict(row)
    result["members"] = json.loads(result.pop("membership_json"))
    return result


def reserve_prospective_holdout(
    store: GovernanceStore,
    repository: HistoryRepository,
    *,
    dataset_version: str,
    cutoff_period: str,
    feature_catalogue_version: str,
    source_id: str | None = None,
    game_id: str | None = None,
) -> int:
    """Mark every period at or after ``cutoff_period`` as reserved, untouched holdout.

    Returns the number of periods reserved. Call once per ``dataset_version``;
    a repeat call is a no-op (idempotent on (dataset_version, split)).
    """
    records = repository.fetch_records()
    held = [record for record in records if int(record.period_id) >= int(cutoff_period)]
    persist_partition(
        store,
        dataset_version=dataset_version,
        split="prospective_holdout",
        period_ids=[record.period_id for record in held],
        records=held,
        feature_catalogue_version=feature_catalogue_version,
        source_id=source_id,
        game_id=game_id,
        cutoff_period=cutoff_period,
    )
    return len(held)


@dataclass(frozen=True, slots=True)
class HoldoutViolation:
    period_id: str
    dataset_version: str


def assert_not_used_for_tuning(
    store: GovernanceStore, dataset_version: str, periods: Sequence[str]
) -> list[HoldoutViolation]:
    """Return every period in ``periods`` that falls inside a reserved prospective holdout.

    An empty result means the given periods never touched the reservation.
    Callers decide what empty vs. non-empty means (assert, raise, log) — this
    only reports; it holds no opinion on how a violation should be handled.
    """
    partition = read_partition(store, dataset_version, "prospective_holdout")
    if partition is None:
        return []
    held = set(partition["members"])
    return [
        HoldoutViolation(period_id=period, dataset_version=dataset_version)
        for period in periods
        if period in held
    ]

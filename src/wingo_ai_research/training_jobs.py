"""How much of the machine training may use, and the file that tracks training jobs.

The job file sits beside the history database. It holds progress, stop requests
and finished tuning results, so the app, the command line and a worker process
see the same state and an interrupted search continues where it stopped.
It also keeps the trial archive. Models and predictions live in the history database.
"""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np

from .advanced_models import pack, unpack
from .learning_models import Tuned
from .model_registry import gpu_available, installed
from .model_tuning import Budget

_VERSION = "1"
_CACHE_VERSION = "2"  # raise when tuning changes, so old results are not reused
HEARTBEAT_LIMIT = timedelta(seconds=90)


@dataclass(frozen=True, slots=True)
class Profile:
    title: str
    core_share: float
    budget: Budget
    memory_mib: int = 0


PROFILES = {
    "light": Profile("Light", 0.125, Budget(6, 20), 1024),
    "balanced": Profile("Balanced", 0.5, Budget(15, 60), 2048),
    "advanced": Profile("Advanced", 1.0, Budget(40, 300)),
    "custom": Profile("Custom", 0.5, Budget(20, 90), 1536),
}
CONTROL_STATES = {
    "pause": "paused",
    "stop": "stopped",
    "shutdown": "recoverable",
    "limit": "limited",
}
HELD_STATES = {"paused", "stopped", "limited"}


@dataclass(frozen=True, slots=True)
class Resources:
    """User settings. Zero disables a Custom RAM guard."""

    profile: str = "balanced"
    gpu: bool = False
    cpu_threads: int = 2
    trial_limit: int = 20
    time_limit: int = 90
    ram_mib: int = 1536

    def __post_init__(self):
        if self.profile == "full":
            object.__setattr__(self, "profile", "advanced")
        if self.profile not in PROFILES:
            raise ValueError(f"Choose one of {', '.join(PROFILES)}.")
        if self.profile == "custom":
            for title, value, lower, upper in (
                ("CPU threads", self.cpu_threads, 1, 64),
                ("Trials", self.trial_limit, 1, 500),
                ("Search seconds", self.time_limit, 1, 86400),
                ("RAM limit (MiB)", self.ram_mib, 0, 262144),
            ):
                if type(value) is not int or not lower <= value <= upper:
                    raise ValueError(f"{title} must be between {lower:,} and {upper:,}.")

    @classmethod
    def from_job(cls, job: dict) -> Resources:
        # Old jobs include a measured thread limit alongside the saved preferences.
        return cls(
            **{
                key: value
                for key, value in job["resources"].items()
                if key in cls.__dataclass_fields__
            }
        )

    @property
    def threads(self) -> int:
        cores = os.cpu_count() or 1
        if self.profile == "light":
            return 1
        if self.profile == "custom":
            return min(self.cpu_threads, cores)
        return max(1, min(int(cores * PROFILES[self.profile].core_share), cores - 1, 16))

    @property
    def budget(self) -> Budget:
        if self.profile == "custom":
            return Budget(self.trial_limit, self.time_limit)
        return PROFILES[self.profile].budget

    @property
    def memory_mib(self) -> int:
        return self.ram_mib if self.profile == "custom" else PROFILES[self.profile].memory_mib

    @property
    def device(self) -> str:
        return "cuda" if self.gpu and gpu_available() else "cpu"


def job_recovery(job: dict | None) -> bool:
    if not job or job.get("command") in ("pause", "stop", "limit"):
        return False
    if job["state"] == "recoverable":
        return True
    interrupted = job["state"] == "lost" or (
        job["state"] == "running"
        and _now() - datetime.fromisoformat(job["updated_at"]) >= HEARTBEAT_LIMIT
    )
    if interrupted and job.get("command") == "shutdown":
        return True
    return (interrupted or job.get("command") == "crash") and not job.get("recovery_of")


def job_state(job: dict | None) -> str:
    if not job:
        return "idle"
    if (
        job["state"] == "running"
        and _now() - datetime.fromisoformat(job["updated_at"]) >= HEARTBEAT_LIMIT
    ):
        return CONTROL_STATES.get(
            job.get("command"), "recoverable" if job_recovery(job) else "lost"
        )
    if job["state"] == "running" and job.get("command") in CONTROL_STATES:
        return {"pause": "pausing", "stop": "stopping", "shutdown": "saving", "limit": "limiting"}[
            job["command"]
        ]
    return job["state"]


def jobs_path(database: str | Path) -> Path:
    path = Path(database)
    return path.with_name(path.name.removesuffix(".sqlite3") + ".training.sqlite3")


def _now() -> datetime:
    return datetime.now(UTC)


class TrainingFile:
    def __init__(self, database: str | Path):
        self.path = jobs_path(database)

    @contextmanager
    def _open(self, *, read_only: bool = False) -> Iterator[sqlite3.Connection]:
        database = f"{self.path.absolute().as_uri()}?mode=ro" if read_only else self.path
        connection = sqlite3.connect(database, uri=read_only, timeout=1 if read_only else 30)
        try:
            connection.row_factory = sqlite3.Row
            if read_only:
                yield connection
                return
            with connection:
                connection.execute("PRAGMA journal_mode = WAL")
                connection.execute("CREATE TABLE IF NOT EXISTS meta (version TEXT NOT NULL)")
                row = connection.execute("SELECT version FROM meta").fetchone()
                if row is None:
                    connection.execute("INSERT INTO meta VALUES (?)", (_VERSION,))
                elif row["version"] != _VERSION:
                    raise sqlite3.DatabaseError(
                        f"{self.path.name} was made by another version; delete it to continue."
                    )
                connection.execute(
                    """CREATE TABLE IF NOT EXISTS jobs (
                        id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                        state TEXT NOT NULL, manual INTEGER NOT NULL, pid INTEGER NOT NULL,
                        stage TEXT NOT NULL, done INTEGER NOT NULL, total INTEGER NOT NULL,
                        stop_requested INTEGER NOT NULL, resources TEXT NOT NULL, result TEXT
                    )"""
                )
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS tuning (key TEXT PRIMARY KEY NOT NULL, "
                    "created_at TEXT NOT NULL, content TEXT NOT NULL)"
                )
                connection.execute(
                    """CREATE TABLE IF NOT EXISTS optimization_trials (
                        search_key TEXT NOT NULL, number INTEGER NOT NULL,
                        model TEXT NOT NULL, created_at TEXT NOT NULL,
                        summary TEXT NOT NULL, checkpoint TEXT,
                        PRIMARY KEY(search_key, number)
                    )"""
                )
            additions = {
                "command": "TEXT",
                "usage": "TEXT",
                "device": "TEXT",
                "device_note": "TEXT",
                "recovery_of": "INTEGER",
            }
            present = {row["name"] for row in connection.execute("PRAGMA table_info(jobs)")}
            if additions.keys() - present:
                with connection:
                    connection.execute("BEGIN IMMEDIATE")
                    present = {row["name"] for row in connection.execute("PRAGMA table_info(jobs)")}
                    for column, kind in additions.items():
                        if column not in present:
                            connection.execute(f"ALTER TABLE jobs ADD COLUMN {column} {kind}")
            yield connection
        finally:
            connection.close()

    # --- jobs -----------------------------------------------------------------------------

    def claim(
        self,
        *,
        manual: bool,
        resources: Resources,
        recover: bool = False,
        automatic: bool = False,
        resume: bool = False,
    ) -> tuple[dict, bool]:
        """Start a job, or return the one already running. The second value says which."""
        with self._open() as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            for row in connection.execute("SELECT * FROM jobs WHERE state='running'").fetchall():
                job = self._decode(row)
                if _now() - datetime.fromisoformat(job["updated_at"]) < HEARTBEAT_LIMIT:
                    return job, False
                terminal = CONTROL_STATES.get(job["command"], "lost")
                connection.execute("UPDATE jobs SET state=? WHERE id=?", (terminal, job["id"]))

            previous = connection.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT 1").fetchone()
            previous = self._decode(previous) if previous else None
            held = previous and job_state(previous) in HELD_STATES
            if automatic and held:
                return previous, False
            recovery_of = None
            if resume and previous and job_state(previous) == "paused":
                manual = previous["manual"]
                resources = Resources.from_job(previous)
            elif resume:
                return previous or {}, False
            elif recover and job_recovery(previous):
                recovery_of = previous["id"]
                manual = previous["manual"]
                resources = Resources.from_job(previous)
            elif recover:
                return previous or {}, False
            moment = _now().isoformat()
            key = connection.execute(
                """INSERT INTO jobs
                (created_at, updated_at, state, manual, pid, stage, done, total, stop_requested,
                 resources, recovery_of)
                VALUES (?,?,'running',?,?,'Starting',0,0,0,?,?)""",
                (
                    moment,
                    moment,
                    int(manual),
                    os.getpid(),
                    json.dumps(
                        {
                            **asdict(resources),
                            "threads": resources.threads,
                            "memory_mib": resources.memory_mib,
                            "trials": resources.budget.trials,
                            "seconds": resources.budget.seconds,
                        },
                        separators=(",", ":"),
                    ),
                    recovery_of,
                ),
            ).lastrowid
        return self.job(key), True

    def job(self, key: int) -> dict:
        with self._open() as connection:
            row = connection.execute("SELECT * FROM jobs WHERE id=?", (key,)).fetchone()
        if row is None:
            raise KeyError(f"Training job {key} does not exist.")
        return self._decode(row)

    def jobs(self, limit: int = 20, *, read_only: bool = False) -> list[dict]:
        if not self.path.is_file():
            return []
        with self._open(read_only=read_only) as connection:
            if (
                read_only
                and connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='jobs'"
                ).fetchone()
                is None
            ):
                return []
            rows = connection.execute(
                "SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._decode(row) for row in rows]

    @staticmethod
    def _decode(row: sqlite3.Row) -> dict:
        job = dict(row)
        for key in ("resources", "result", "usage"):
            job[key] = json.loads(job[key]) if job.get(key) else None
        if job.get("command") is None and job["stop_requested"]:
            job["command"] = "stop"
        return {**job, "manual": bool(job["manual"]), "stop_requested": bool(job["stop_requested"])}

    def beat(self, key: int) -> dict:
        self.update(key)
        return self.job(key)

    def update(self, key: int, **values) -> None:
        """Change a running job; finished and lost jobs stay as they are."""
        for key_name in ("result", "usage"):
            if key_name in values:
                values[key_name] = json.dumps(values[key_name])
        values["updated_at"] = _now().isoformat()
        names = ",".join(f"{name}=?" for name in values)
        with self._open() as connection, connection:
            connection.execute(
                f"UPDATE jobs SET {names} WHERE id=? AND state='running'", (*values.values(), key)
            )

    def latest(self, *, read_only: bool = False) -> dict | None:
        return next(iter(self.jobs(1, read_only=read_only)), None)

    def finish(self, key: int, result: dict) -> dict:
        with self._open() as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            job = connection.execute("SELECT * FROM jobs WHERE id=?", (key,)).fetchone()
            command = job["command"]
            state = (
                CONTROL_STATES.get(command, "finished")
                if result["status"] == "interrupted"
                else "finished"
            )
            if state == "paused":
                result.update(
                    status="paused", message="Training paused. Saved progress is ready to resume."
                )
            elif state == "limited":
                result.update(
                    status="limited",
                    message=(
                        "Training reached the RAM limit. "
                        "Choose a higher limit to continue from saved progress."
                    ),
                )
            connection.execute(
                "UPDATE jobs SET state=?, result=?, updated_at=? WHERE id=? AND state='running'",
                (state, json.dumps(result), _now().isoformat(), key),
            )
        return result

    def request_control(self, action: str, key: int | None = None) -> dict | None:
        if action not in CONTROL_STATES:
            raise ValueError("Unknown training control.")
        if not self.path.is_file():
            return None
        with self._open() as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT 1").fetchone()
            if row is None or (key is not None and row["id"] != key):
                return None
            job = self._decode(row)
            if job["state"] == "running":
                # Closing the app must leave an explicit pause or stop in effect.
                if job["command"] in ("pause", "stop", "limit") and action in ("shutdown", "limit"):
                    return job
                connection.execute(
                    "UPDATE jobs SET stop_requested=1, command=? WHERE id=?",
                    (action, job["id"]),
                )
            elif job["state"] == "paused" and action == "stop":
                result = job["result"] or {}
                result.update(
                    status="interrupted",
                    message="Training stopped. Saved checkpoints are available.",
                )
                connection.execute(
                    "UPDATE jobs SET state='stopped', command='stop', result=?, updated_at=? "
                    "WHERE id=?",
                    (json.dumps(result), _now().isoformat(), job["id"]),
                )
            return self._decode(
                connection.execute("SELECT * FROM jobs WHERE id=?", (job["id"],)).fetchone()
            )

    def request_stop(self, key: int) -> None:
        self.request_control("stop", key)

    @contextmanager
    def idle(self):
        """Serialize a champion change with the training lease."""
        with self._open() as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT 1").fetchone()
            yield not row or job_state(self._decode(row)) not in {
                "running",
                "pausing",
                "stopping",
                "saving",
                "limiting",
            }

    # --- finished tuning results ----------------------------------------------------------

    def tuned(self, key: str) -> Tuned | None:
        with self._open() as connection:
            row = connection.execute("SELECT content FROM tuning WHERE key=?", (key,)).fetchone()
        if row is None:
            return None
        data = json.loads(row["content"])
        return Tuned(
            **{
                **data,
                "losses": unpack(data["losses"]),
                "probabilities": unpack(data["probabilities"]),
                "scores": tuple(data["scores"]),
            }
        )

    def keep_tuned(self, key: str, tuned: Tuned) -> None:
        data = {
            **asdict(tuned),
            "losses": pack(np.asarray(tuned.losses, dtype="<f8")),
            "probabilities": pack(np.asarray(tuned.probabilities, dtype="<f8")),
        }
        with self._open() as connection, connection:
            connection.execute(
                "INSERT OR REPLACE INTO tuning VALUES (?,?,?)",
                (key, _now().isoformat(), json.dumps(data)),
            )

    def trial_records(self, key: str) -> list[dict]:
        with self._open() as connection:
            rows = connection.execute(
                "SELECT summary, checkpoint FROM optimization_trials "
                "WHERE search_key=? ORDER BY number",
                (key,),
            ).fetchall()
        return [
            {**json.loads(row["summary"]), "checkpoint": json.loads(row["checkpoint"] or "null")}
            for row in rows
        ]

    def keep_trial(self, key: str, model: str, trial: dict) -> None:
        summary = {k: v for k, v in trial.items() if k != "checkpoint"}
        with self._open() as connection, connection:
            connection.execute(
                "INSERT OR IGNORE INTO optimization_trials VALUES (?,?,?,?,?,?)",
                (
                    key,
                    trial["number"],
                    model,
                    _now().isoformat(),
                    json.dumps(summary, allow_nan=False),
                    json.dumps(trial["checkpoint"], allow_nan=False),
                ),
            )

    def optimization_history(self, limit: int = 100) -> list[dict]:
        if not self.path.is_file():
            return []
        with self._open() as connection:
            rows = connection.execute(
                "SELECT search_key, model, created_at, summary FROM optimization_trials "
                "ORDER BY rowid DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            {
                **{key: row[key] for key in ("search_key", "model", "created_at")},
                **json.loads(row["summary"]),
            }
            for row in rows
        ]

    def compact_search(self, key: str) -> None:
        # The winning forecasts are already durable in tuning. Keep every trial's summary.
        with self._open() as connection, connection:
            connection.execute(
                "UPDATE optimization_trials SET checkpoint=NULL WHERE search_key=?", (key,)
            )


def tuning_key(family: str, dataset: str, level: int, resources: Resources, context: dict) -> str:
    """Two searches share a key only if they would do the same work on the same rounds."""
    return "|".join(
        str(part)
        for part in (
            _CACHE_VERSION,
            family,
            dataset,
            level,
            resources.profile,
            resources.device,
            resources.threads,
            resources.budget.trials,
            resources.budget.seconds,
            json.dumps(context, sort_keys=True, separators=(",", ":")),
            installed("optuna"),
        )
    )

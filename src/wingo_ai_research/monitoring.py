"""Phase 6C: one read-only report on the health of the data, the models and the machine.

``system_health`` covers what the control panel needs after every import:
database integrity, backups and resources. ``health`` adds the models, the
feature snapshots, feedback verification, the shared error budget and the
training jobs, for the AI dashboard and the diagnostics export. Nothing here
writes, trains or changes a setting.

The integrity check reads the whole database (about a second per 100,000
stored predictions), so it runs again only after the database changed and at
most every ``INTEGRITY_INTERVAL``, unless it is asked for.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import threading
from contextlib import suppress
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .backup import BackupManager
from .database import HistoryRepository

INTEGRITY_INTERVAL = timedelta(minutes=10)
BACKUP_AGE_LIMIT = timedelta(hours=26)  # a daily backup, with room for a late start
LOW_DISK_MIB = 2048
CRITICAL_DISK_MIB = 256
LEVELS = ("error", "warning", "info")
_SQLITE_HEADER = b"SQLite format 3\x00"

_lock = threading.Lock()
_integrity: dict[str, tuple[tuple, datetime, dict]] = {}


def _now() -> datetime:
    return datetime.now(UTC)


def _notice(level: str, source: str, message: str) -> dict:
    return {"level": level, "source": source, "message": message}


def _files(path: Path) -> list[Path]:
    return [file for file in (path, path.with_name(path.name + "-wal")) if file.is_file()]


def _state(path: Path) -> tuple:
    return tuple((file.name, file.stat().st_mtime_ns, file.stat().st_size) for file in _files(path))


def _integrity_check(path: Path) -> dict:
    """Page structure, references, result origins and the append-only protection."""
    connection = sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True, timeout=10)
    try:
        with connection:
            connection.execute("BEGIN")
            pages = [row[0] for row in connection.execute("PRAGMA quick_check")]
            references = len(connection.execute("PRAGMA foreign_key_check").fetchall())
            tables = {
                row[0]
                for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            triggers = {
                row[0]
                for row in connection.execute("SELECT name FROM sqlite_master WHERE type='trigger'")
            }
            missing_origin = None
            if {"results", "result_provenance"} <= tables:
                missing_origin = connection.execute(
                    "SELECT COUNT(*) FROM results r LEFT JOIN result_provenance p "
                    "USING (period_id) WHERE p.period_id IS NULL"
                ).fetchone()[0]
    finally:
        connection.close()
    learning = sorted(table for table in tables if table.startswith("learning_"))
    learning = [table for table in learning if table != "learning_meta"]
    unprotected = [
        table for table in learning if not {f"{table}_no_update", f"{table}_no_delete"} <= triggers
    ]
    ok = pages == ["ok"] and not references and not missing_origin and not unprotected
    return {
        "ok": ok,
        "quick_check": "ok" if pages == ["ok"] else "; ".join(pages[:5]),
        "broken_references": references,
        "results_without_origin": missing_origin,
        "protected_tables": len(learning) - len(unprotected),
        "unprotected_tables": unprotected,
    }


def database_health(repository: HistoryRepository, *, force: bool = False) -> dict:
    """Size, record count and the last integrity check of the history database."""
    path = repository.path
    if not path.is_file():
        return {
            "path": str(path),
            "exists": False,
            "size_mib": 0.0,
            "integrity": None,
            "notifications": [_notice("error", "database", f"Database not found: {path}")],
        }
    key, state = str(path.resolve()), _state(path)
    with _lock:
        cached = _integrity.get(key)
    due = (
        force or cached is None or (cached[0] != state and _now() - cached[1] >= INTEGRITY_INTERVAL)
    )
    if due:
        try:
            result = _integrity_check(path)
        except sqlite3.Error as exc:
            result = {
                "ok": False,
                "quick_check": str(exc),
                "broken_references": None,
                "results_without_origin": None,
                "protected_tables": 0,
                "unprotected_tables": [],
            }
        cached = (state, _now(), result)
        with _lock:
            _integrity[key] = cached
    checked_state, checked_at, integrity = cached
    status = repository.status()
    notices = []
    if not integrity["ok"]:
        problems = []
        if integrity["quick_check"] != "ok":
            problems.append(f"page check: {integrity['quick_check']}")
        if integrity["broken_references"]:
            problems.append(f"{integrity['broken_references']:,} broken references")
        if integrity["results_without_origin"]:
            problems.append(f"{integrity['results_without_origin']:,} results without an origin")
        if integrity["unprotected_tables"]:
            problems.append(
                "learning history not append-only: " + ", ".join(integrity["unprotected_tables"])
            )
        notices.append(
            _notice(
                "error",
                "database",
                "The database failed its integrity check ("
                + "; ".join(problems)
                + "). Restore the newest backup before collecting more.",
            )
        )
    return {
        "path": str(path),
        "exists": True,
        "size_mib": round(sum(file.stat().st_size for file in _files(path)) / 1024**2, 2),
        "records": status.records,
        "latest_period": status.latest_completed_period,
        "integrity": {
            **integrity,
            "checked_at": checked_at.isoformat(timespec="seconds"),
            "changed_since": checked_state != state,
        },
        "notifications": notices,
    }


def backup_health(backups: BackupManager) -> dict:
    """The newest backup, its age, and whether the database changed after it."""
    latest = backups.latest_backup()
    exists = backups.repository.path.is_file()
    result = {
        "directory": str(backups.directory),
        "latest": str(latest) if latest else None,
        "count": len(backups._backups()),
        "created_at": None,
        "age_hours": None,
        "outdated": backups.outdated() if exists else False,
        "readable": None,
        "notifications": [],
    }
    if latest is None:
        if exists and backups.repository.status().records:
            result["notifications"].append(
                _notice("warning", "backup", "No backup exists yet; one is made automatically.")
            )
        return result
    created = datetime.fromtimestamp(latest.stat().st_mtime, UTC)
    age = _now() - created
    with latest.open("rb") as file:
        result["readable"] = file.read(16) == _SQLITE_HEADER
    result.update(
        created_at=created.isoformat(timespec="seconds"),
        age_hours=round(age.total_seconds() / 3600, 1),
    )
    if not result["readable"]:
        result["notifications"].append(
            _notice("error", "backup", f"The newest backup is not a readable database: {latest}")
        )
    elif result["outdated"] and age > BACKUP_AGE_LIMIT:
        result["notifications"].append(
            _notice(
                "warning",
                "backup",
                f"The newest backup is {age.total_seconds() / 3600:,.0f} hours old and the "
                "database has changed since.",
            )
        )
    return result


def _memory() -> tuple[float | None, float | None]:
    """Total and available memory of the computer in MiB, where the system tells."""
    total = available = None
    if sys.platform == "win32":
        import ctypes

        class _Status(ctypes.Structure):
            _fields_ = [
                ("length", ctypes.c_ulong),
                ("load", ctypes.c_ulong),
                ("total", ctypes.c_ulonglong),
                ("available", ctypes.c_ulonglong),
                ("total_page", ctypes.c_ulonglong),
                ("available_page", ctypes.c_ulonglong),
                ("total_virtual", ctypes.c_ulonglong),
                ("available_virtual", ctypes.c_ulonglong),
                ("extended", ctypes.c_ulonglong),
            ]

        status = _Status()
        status.length = ctypes.sizeof(_Status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return status.total / 1024**2, status.available / 1024**2
        return None, None
    with suppress(AttributeError, ValueError, OSError):
        total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1024**2
    if sys.platform == "linux":
        with suppress(OSError, ValueError, KeyError):
            with open("/proc/meminfo", encoding="utf-8") as info:
                fields = {key: value for key, _, value in (line.partition(":") for line in info)}
            available = int(fields["MemAvailable"].split()[0]) / 1024
    elif sys.platform == "darwin":
        import re
        import subprocess

        # Free, inactive and speculative pages can be handed to a program at once.
        with suppress(OSError, ValueError, KeyError, AttributeError, subprocess.SubprocessError):
            report = subprocess.check_output(["/usr/bin/vm_stat"], text=True, timeout=1)
            page = int(re.search(r"page size of (\d+) bytes", report).group(1))
            pages = {
                key.strip(): int(value.strip().rstrip("."))
                for key, _, value in (line.partition(":") for line in report.splitlines()[1:])
                if value.strip().rstrip(".").isdigit()
            }
            free = sum(pages[key] for key in ("Pages free", "Pages inactive", "Pages speculative"))
            available = free * page / 1024**2
    return total, available


def resource_health(repository: HistoryRepository, *, settings: dict | None = None) -> dict:
    """Processor, memory, disk and GPU, with the chosen training limits."""
    from .model_registry import gpu_available
    from .training_jobs import Resources
    from .training_worker import _memory_mib

    total, available = _memory()
    resident, peak = _memory_mib()
    folder = repository.path.parent if repository.path.parent.exists() else Path.cwd()
    disk = shutil.disk_usage(folder)
    try:
        resources = Resources(**(settings or {}))
    except (TypeError, ValueError):
        resources = Resources()
    result = {
        "cpu_count": os.cpu_count(),
        "memory_total_mib": total and round(total),
        "memory_available_mib": available and round(available),
        "app_memory_mib": resident and round(resident, 1),
        "app_peak_memory_mib": peak and round(peak, 1),
        "disk_folder": str(folder),
        "disk_free_mib": round(disk.free / 1024**2),
        "disk_total_mib": round(disk.total / 1024**2),
        "gpu_available": gpu_available(),
        "training": {
            **asdict(resources),
            "threads": resources.threads,
            "memory_mib": resources.memory_mib,
            "device": resources.device,
        },
        "notifications": [],
    }
    free = result["disk_free_mib"]
    if free < CRITICAL_DISK_MIB:
        result["notifications"].append(
            _notice("error", "resources", f"Only {free:,} MiB free on the database drive.")
        )
    elif free < LOW_DISK_MIB:
        result["notifications"].append(
            _notice("warning", "resources", f"Only {free:,} MiB free on the database drive.")
        )
    limit = resources.memory_mib
    if total and limit and limit > total:
        result["notifications"].append(
            _notice(
                "warning",
                "resources",
                f"The training RAM limit ({limit:,} MiB) is above this computer's memory "
                f"({total:,.0f} MiB).",
            )
        )
    if resources.gpu and not result["gpu_available"]:
        result["notifications"].append(
            _notice("info", "resources", "GPU training is chosen but no usable GPU was found.")
        )
    return result


def system_health(
    repository: HistoryRepository,
    *,
    backups: BackupManager | None = None,
    force: bool = False,
    settings: dict | None = None,
) -> dict:
    """Database, backups and resources: light enough to run after every import."""
    parts = {
        "database": database_health(repository, force=force),
        "backup": backup_health(backups or BackupManager(repository)),
        "resources": resource_health(repository, settings=settings),
    }
    return _summarised(parts)


def _summarised(parts: dict) -> dict:
    notices = [notice for part in parts.values() for notice in part.get("notifications", ())]
    notices.sort(key=lambda notice: LEVELS.index(notice["level"]))
    worst = notices[0]["level"] if notices else None
    return {
        "checked_at": _now().isoformat(timespec="seconds"),
        "status": {"error": "Problem", "warning": "Needs attention", "info": "Healthy"}.get(
            worst, "Healthy"
        ),
        **parts,
        "notifications": notices,
    }


# --- learning: models, features, verification, budget and jobs ----------------------------


def _model_health(report: dict, learning) -> dict:
    """One row per model type, from the verified evaluations the dashboard already holds."""
    from .learning_models import EQUAL_CHANCES, CheckpointError

    views = {view["key"]: view for view in report["views"]}
    champion = report.get("champion") or {}
    reference = 0
    if learning.store.exists():
        with learning.store.reader() as connection:
            reference = connection.execute(
                "SELECT COUNT(*) FROM learning_predictions p JOIN learning_results r "
                "ON r.prediction_id = p.id JOIN learning_models m ON m.model_id = p.model_id "
                "WHERE m.model_name = ?",
                (EQUAL_CHANCES,),
            ).fetchone()[0]
    latest: dict[str, dict] = {}
    for model in report["models"]:
        latest[model["model_name"]] = model  # versions are listed oldest first
    rows = []
    notices = []
    for entry in report["registry"]["models"]:
        name = entry["name"]
        model = latest.get(name)
        view = views.get(name)
        performance = view["performance"] if view else None
        number = performance["targets"]["number"] if performance else None
        poor = (
            [
                target
                for target, result in performance["calibration"].items()
                if result["p_value"] is not None
                and result["p_value"] * len(performance["calibration"]) <= 0.05
            ]
            if performance and performance["evaluated"]
            else []
        )
        rows.append(
            {
                "name": name,
                "title": entry["title"],
                "group": entry["group"],
                "status": entry["status"],
                "latest_version": model["model_id"] if model else None,
                "champion": bool(model and champion.get("model_id") == model["model_id"]),
                "overfitted": model.get("overfitted") if model else None,
                "evaluated": reference
                if name == EQUAL_CHANCES
                else (performance["evaluated"] if performance else 0),
                "number_accuracy": number and number.get("accuracy"),
                "number_log_loss": number and number.get("log_loss"),
                "chance_log_loss": number and number.get("chance_log_loss"),
                "poorly_calibrated": poor,
                "verdict": "Reference: equal chances by definition"
                if name == EQUAL_CHANCES
                else (view["reliability"]["verdict"] if view else "Not evaluated yet"),
            }
        )
    checkpoints = []
    for role, model_id in (
        ("champion", champion.get("model_id")),
        ("rollback target", champion.get("previous")),
    ):
        if not model_id:
            continue
        try:
            learning.store.load_model(model_id)
            checkpoints.append(
                {
                    "role": role,
                    "model_id": model_id,
                    "verified": True,
                    "message": "Checkpoint digest verified.",
                }
            )
        except CheckpointError as exc:
            checkpoints.append(
                {"role": role, "model_id": model_id, "verified": False, "message": str(exc)}
            )
            notices.append(
                _notice(
                    "error" if role == "champion" else "warning",
                    "models",
                    f"The {role} checkpoint failed verification: {exc}",
                )
            )
    view = views.get("champion")
    if view and view["reliability"]["verdict"].startswith("Worse than equal chances"):
        notices.append(
            _notice(
                "warning",
                "models",
                "The champion fits recent results worse than equal "
                "chances; a rollback or an early cycle follows once the evidence is clear.",
            )
        )
    return {
        "models": rows,
        "checkpoints": checkpoints,
        "champion_verdict": view["reliability"] if view else None,
        "notifications": notices,
    }


def _feature_health(repository: HistoryRepository, learning, *, deep: bool) -> dict:
    from .feature_store import FeatureStore

    store = FeatureStore(repository)
    log = store.log(1) if store.path.is_file() else []
    last = log[0] if log else None
    review = next(iter(learning.store.reviews(1)), None)
    snapshots = (review or {}).get("verification", {}).get("features")
    result = {
        "current": store.is_current() if deep else None,
        "last_refresh": last
        and {
            key: last.get(key)
            for key in ("finished_at", "trigger", "status", "message", "records", "feature_count")
        },
        "snapshots": snapshots,
        "snapshot_review": review and review["marker"]["checkpoint"],
        "notifications": [],
    }
    if last and last.get("status") == "failed":
        result["notifications"].append(
            _notice("error", "features", f"The last feature refresh failed: {last.get('message')}")
        )
    if result["current"] is False:
        result["notifications"].append(
            _notice("info", "features", "Features are refreshed with the next update.")
        )
    differs = (snapshots or {}).get("differs")
    if differs:
        result["notifications"].append(
            _notice(
                "warning",
                "features",
                f"{differs:,} stored predictions had inputs that could not be reproduced; "
                "the reviews leave them out.",
            )
        )
    return result


def _training_health(report: dict) -> dict:
    from .training_jobs import job_state

    jobs = report["registry"]["jobs"]
    rows = [
        {
            "id": job["id"],
            "created_at": job["created_at"],
            "state": job_state(job),
            "manual": job["manual"],
            "stage": job["stage"],
            "message": (job.get("result") or {}).get("message"),
            "usage": job.get("usage") or {},
        }
        for job in jobs
    ]
    notices = []
    latest = rows[0] if rows else None
    if latest and (
        latest["state"] in ("lost", "failed")
        or (jobs[0].get("result") or {}).get("status") == "failed"
    ):
        notices.append(
            _notice("error", "training", f"The last training job failed: {latest['message']}")
        )
    elif latest and latest["state"] == "recoverable":
        notices.append(
            _notice("info", "training", "Interrupted training continues from its saved progress.")
        )
    if report["training"]["status"] == "failed":
        notices.append(_notice("error", "training", report["training"]["message"]))
    return {
        "status": report["training"]["status"],
        "message": report["training"]["message"],
        "last_trained_at": report["training"]["last_trained_at"],
        "finished_cycles": report["training"]["finished_cycles"],
        "jobs": rows,
        "notifications": notices,
    }


def _verification_health(report: dict) -> dict:
    from .feedback_verification import describe

    verification = report["verification"]
    notices = []
    if verification["problems"]:
        notices.append(
            _notice(
                "warning",
                "verification",
                "Feedback verification: " + describe(verification["problems"]),
            )
        )
    return {**verification, "notifications": notices}


def _budget_health(report: dict) -> dict:
    budget = report.get("budget")
    notices = []
    if budget and budget["bound"] > budget["budget"] + 1e-12:
        notices.append(_notice("info", "budget", budget["summary"]))
    return {"budget": budget, "notifications": notices}


def health(
    repository: HistoryRepository,
    report: dict,
    *,
    learning=None,
    backups: BackupManager | None = None,
    deep: bool = False,
) -> dict:
    """Everything above for the dashboard ``report`` that ``learning_report.dashboard`` built."""
    from .self_learning import SelfLearning

    learning = learning or SelfLearning(repository)
    system = system_health(
        repository, backups=backups, force=deep, settings=learning.store.resources()
    )
    parts = {key: system[key] for key in ("database", "backup", "resources")}
    parts["models"] = _model_health(report, learning)
    parts["features"] = _feature_health(repository, learning, deep=deep)
    parts["verification"] = _verification_health(report)
    parts["budget"] = _budget_health(report)
    parts["training"] = _training_health(report)
    return _summarised(parts)


def render_health(report: dict | None) -> list[str]:
    """The health report as Markdown lines, for the learning and diagnostics exports."""
    from .pattern_report import _markdown_table, number_text

    if not report:
        return []
    database, backup = report["database"], report["backup"]
    resources, features = report["resources"], report["features"]
    integrity = database.get("integrity") or {}
    lines = [
        "## Health and reliability",
        "",
        f"Status: **{report['status']}**, checked {report['checked_at']} UTC.",
        "",
    ]
    lines += _markdown_table(
        ["Level", "Source", "Message"],
        (
            [notice["level"], notice["source"], notice["message"]]
            for notice in report["notifications"]
        )
        if report["notifications"]
        else [["ok", "all", "No problems found."]],
    )
    snapshots = features.get("snapshots") or {}
    lines += [
        "",
        *_markdown_table(
            ["Part", "State"],
            [
                [
                    "Database integrity",
                    (
                        f"{'passed' if integrity.get('ok') else 'FAILED'} at "
                        f"{integrity.get('checked_at')}: page check "
                        f"{integrity.get('quick_check')}, "
                        f"{integrity.get('broken_references')} broken references, "
                        f"{integrity.get('results_without_origin')} results without origin, "
                        f"{integrity.get('protected_tables')} append-only learning tables"
                    )
                    if integrity
                    else "database missing",
                ],
                [
                    "Database size",
                    f"{database['size_mib']:,.2f} MiB, {database.get('records', 0):,} records",
                ],
                [
                    "Newest backup",
                    f"{backup['latest']} ({backup['age_hours']} h old, "
                    f"{'changes since' if backup['outdated'] else 'current'})"
                    if backup["latest"]
                    else "none yet",
                ],
                [
                    "Resources",
                    f"{resources['cpu_count']} CPUs, "
                    f"{number_text(resources['memory_total_mib'], 0)} MiB RAM, "
                    f"{resources['disk_free_mib']:,} MiB free disk, app "
                    f"{number_text(resources['app_memory_mib'], 1)} MiB, GPU "
                    f"{'available' if resources['gpu_available'] else 'not available'}; "
                    f"training uses {resources['training']['threads']} threads, "
                    f"{resources['training']['memory_mib']:,} MiB guard, "
                    f"{resources['training']['device']}",
                ],
                [
                    "Feature snapshots",
                    (
                        f"{snapshots.get('reproduced', 0):,} reproduced, "
                        f"{snapshots.get('differs', 0):,} differ, "
                        f"{snapshots.get('unverifiable', 0):,} unverifiable "
                        f"(review {features['snapshot_review']})"
                    )
                    if snapshots
                    else "not reviewed yet",
                ],
                [
                    "Feature rows current",
                    {True: "yes", False: "refreshed with the next update", None: "not checked"}[
                        features["current"]
                    ],
                ],
            ],
        ),
    ]
    models = report["models"]
    if models["checkpoints"]:
        lines += [
            "",
            *_markdown_table(
                ["Checkpoint", "Model", "Verified", "Message"],
                (
                    [
                        item["role"],
                        item["model_id"],
                        "yes" if item["verified"] else "NO",
                        item["message"],
                    ]
                    for item in models["checkpoints"]
                ),
            ),
        ]
    lines += [
        "",
        *_markdown_table(
            [
                "Model type",
                "Status",
                "Latest version",
                "Evaluated",
                "Number log loss",
                "Chance",
                "Poorly calibrated",
                "Verdict",
            ],
            (
                [
                    row["title"] + (" (champion)" if row["champion"] else ""),
                    row["status"],
                    row["latest_version"] or "—",
                    f"{row['evaluated']:,}",
                    number_text(row["number_log_loss"], 4),
                    number_text(row["chance_log_loss"], 4),
                    ", ".join(row["poorly_calibrated"]) or "—",
                    row["verdict"],
                ]
                for row in models["models"]
            ),
        ),
    ]
    budget = report["budget"]["budget"]
    if budget:
        lines += [
            "",
            f"Shared error budget of {budget['champion']} (champion after period "
            f"{budget['since_period']}): {budget['summary']}",
            "",
            *_markdown_table(
                ["Check", "Share", "Spent", "Checks run", "Next level"],
                (
                    [
                        part["title"],
                        f"{part['share']:.0%}",
                        f"{part['spent']:.4%}",
                        "every round" if part["checks"] is None else str(part["checks"]),
                        "—" if part["next_level"] is None else f"{part['next_level']:.5%}",
                    ]
                    for part in budget["parts"]
                ),
            ),
        ]
        rollback = budget.get("rollback")
        if rollback:
            lines += [
                "",
                f"Rollback watch: {rollback['fallback']} fits {rollback['rounds']:,} later "
                f"rounds {rollback['times_better']:,.2f} times as well at its best; "
                f"{rollback['required_times_better']:,.0f} times is required.",
            ]
    lines.append("")
    return lines

"""Phase 6C: one folder with what it takes to diagnose the app. Only reads.

The folder holds ``diagnostics.json`` and ``diagnostics.md``: the full health
report with the slower checks run at once, versions, table sizes, every early
check and review, the error budget of every champion, feature refreshes and
training jobs. It holds no pairing secrets and no result rows.
"""

from __future__ import annotations

import platform
import sqlite3
import sys
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from . import __version__
from .database import HistoryRepository
from .feature_store import FeatureStore
from .feedback_verification import audit
from .feedback_verification import summary as review_summary
from .learning_report import dashboard
from .monitoring import render_health
from .pattern_report import _markdown_table, new_export_folder
from .research import _atomic_text, _json_text
from .self_learning import SelfLearning
from .training_jobs import TrainingFile

PACKAGES = (
    "PySide6",
    "numpy",
    "scipy",
    "pandas",
    "scikit-learn",
    "xgboost",
    "lightgbm",
    "catboost",
    "optuna",
)


def _package(name: str) -> str | None:
    try:
        return version(name)
    except PackageNotFoundError:
        return None


def _tables(path: Path) -> dict[str, int]:
    """Row counts of every table: sizes only, never contents."""
    if not path.is_file():
        return {}
    connection = sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True, timeout=10)
    try:
        names = [
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
                "ORDER BY name"
            )
        ]
        return {
            name: connection.execute(
                'SELECT COUNT(*) FROM "{}"'.format(name.replace('"', '""'))
            ).fetchone()[0]
            for name in names
        }
    finally:
        connection.close()


def diagnostics(repository: HistoryRepository) -> dict:
    """Everything the export writes, as one dictionary."""
    report = dashboard(repository, deep=True)
    learning = SelfLearning(repository)
    store = learning.store
    feature_store = FeatureStore(repository)
    training = TrainingFile(repository.path)
    checks = [
        {"created_at": event["created_at"], "model_id": event["model_id"], **event["details"]}
        for event in store.events()
        if event["kind"] == "check"
    ]
    status = repository.status()
    return {
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "application": {
            "version": __version__,
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "frozen": bool(getattr(sys, "frozen", False)),
        },
        "packages": {name: _package(name) for name in PACKAGES},
        "database": {
            "path": str(repository.path),
            "schema_version": status.schema_version,
            "records": status.records,
            "first_period": status.first_period,
            "last_period": status.last_period,
            "missing_periods": status.missing_periods,
            "tables": _tables(repository.path),
            "feature_tables": _tables(feature_store.path),
            "training_tables": _tables(training.path),
        },
        "health": report["health"],
        "champion": report["champion"],
        "training": {
            key: report["training"][key]
            for key in (
                "status",
                "message",
                "automatic",
                "job_state",
                "last_trained_at",
                "finished_cycles",
                "retrain_every",
            )
        },
        "verification": audit(store, features=True),
        "budget_history": learning.budget_history(),
        "early_checks": checks,
        "reviews": [review_summary(item) for item in store.reviews()],
        "feature_refreshes": feature_store.log(20) if feature_store.path.is_file() else [],
        "training_jobs": training.jobs(-1, read_only=True) if training.path.is_file() else [],
        "collection": repository.integration_status(),
    }


def render_diagnostics(result: dict) -> str:
    application, database = result["application"], result["database"]
    lines = [
        "# WinGo AI Research diagnostics",
        "",
        f"Created {result['created_at']} UTC by version {application['version']} on "
        f"{application['platform']} with Python {application['python']}.",
        "",
        "Offline research and simulation only. This file holds no pairing secrets and no "
        "result rows.",
        "",
        *render_health(result["health"]),
        "## Installed packages",
        "",
        *_markdown_table(
            ["Package", "Version"],
            ([name, value or "not installed"] for name, value in result["packages"].items()),
        ),
        "",
        "## Database",
        "",
        f"{database['path']}: schema {database['schema_version']}, "
        f"{database['records']:,} records from period {database['first_period']} to "
        f"{database['last_period']}, {database['missing_periods']:,} missing periods.",
        "",
        *_markdown_table(
            ["Table", "Rows"],
            (
                [name, f"{count:,}"]
                for tables in ("tables", "feature_tables", "training_tables")
                for name, count in database[tables].items()
            ),
        ),
        "",
        "## Error budget of every champion",
        "",
        *_markdown_table(
            [
                "Champion",
                "Since",
                "After period",
                "Until",
                "Reviews",
                "Early checks",
                "Spent",
                "At most",
            ],
            (
                [
                    item["champion"],
                    item["since"][:19],
                    item["since_period"],
                    (item["until"] or "current")[:19],
                    str(item["parts"][0]["checks"]),
                    str(max(item["parts"][1]["checks"], item["parts"][2]["checks"])),
                    f"{item['spent']:.3%} of {item['budget']:.0%}",
                    f"{item['bound']:.3%}",
                ]
                for item in result["budget_history"]
            ),
        ),
        "",
        "## Early checks",
        "",
    ]
    tests = [
        [
            check["created_at"][:19],
            check["model_id"],
            test["name"],
            str(test["checkpoint"]),
            f"{test['rounds']:,}",
            f"{test['level']:.5f}",
            f"{test['p_value']:.4f}",
            "yes" if test["found"] else "no",
        ]
        for check in result["early_checks"]
        for test in check["tests"]
    ]
    lines += (
        _markdown_table(
            ["Time", "Champion", "Check", "Number", "Rounds", "Level", "p", "Found"], tests
        )
        if tests
        else ["None yet."]
    )
    lines += ["", "## Training jobs", ""]
    lines += (
        _markdown_table(
            ["Started", "State", "Manual", "Stage", "Message"],
            (
                [
                    job["created_at"][:19],
                    job["state"],
                    "yes" if job["manual"] else "no",
                    job["stage"],
                    (job.get("result") or {}).get("message") or "",
                ]
                for job in result["training_jobs"]
            ),
        )
        if result["training_jobs"]
        else ["None yet."]
    )
    lines.append("")
    return "\n".join(lines)


def export_diagnostics(repository: HistoryRepository, output_directory: str | Path) -> dict:
    """Publish a complete new diagnostics folder, or nothing."""
    result = diagnostics(repository)
    with new_export_folder(output_directory, "diagnostics") as (directory, staging):
        result["artifacts"] = {
            "directory": str(directory),
            "diagnostics_json": str(directory / "diagnostics.json"),
            "diagnostics_md": str(directory / "diagnostics.md"),
        }
        _atomic_text(staging / "diagnostics.json", _json_text(result))
        _atomic_text(staging / "diagnostics.md", render_diagnostics(result))
    return result

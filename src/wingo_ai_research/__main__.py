"""Desktop launcher and scriptable local data-management commands."""

import argparse
import json
import sqlite3
import sys
from dataclasses import asdict
from pathlib import Path

from .backup import BackupError
from .csv_import import CSVImportError, CSVValidationReport
from .database import DatabaseError, HistoryRepository
from .paths import default_database_path
from .service import ImportService, ValidationFailed


def validation_summary(report: CSVValidationReport) -> dict:
    return {
        "total_rows": report.total_rows,
        "valid_rows": report.valid_rows,
        "invalid_rows": report.invalid_rows,
        "naive_timestamp_rows": report.naive_timestamp_rows,
        "issues_truncated": report.issues_truncated,
        "issues": [asdict(issue) for issue in report.issues],
    }


def _emit(payload: dict) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=True, default=str))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="WinGo AI Research: local historical-data tools")
    commands = parser.add_subparsers(dest="command")
    for name in (
        "gui",
        "init-db",
        "status",
        "gaps",
        "import-csv",
        "import-data",
        "export-csv",
        "backup",
    ):
        command = commands.add_parser(name)
        command.add_argument("--db", type=Path)
        if name == "gui":
            command.add_argument("--start-simulator", action="store_true")
        if name == "gaps":
            command.add_argument("--limit", type=int, default=100, help="Maximum ranges to print")
        if name in {"import-csv", "import-data"}:
            command.add_argument("csv", type=Path)
            command.add_argument("--timezone", default="UTC", help="Zone for naive timestamps")
            command.add_argument("--allow-partial", action="store_true")
        if name == "export-csv":
            command.add_argument("output", type=Path)
    authorized = commands.add_parser(
        "import-authorized", help="Import a reviewed historical CSV with a provenance manifest"
    )
    authorized.add_argument("csv", type=Path)
    authorized.add_argument("--provenance", type=Path, required=True)
    authorized.add_argument("--db", type=Path, required=True)
    validate = commands.add_parser("validate-csv")
    validate.add_argument("csv", type=Path)
    validate.add_argument("--timezone", default="UTC")
    validate_data = commands.add_parser("validate-data")
    validate_data.add_argument("path", type=Path)
    validate_data.add_argument("--timezone", default="UTC")
    research = commands.add_parser(
        "research-csv", help="Preserve, validate, merge and analyze a CSV"
    )
    research.add_argument("csv", type=Path)
    research.add_argument("--db", type=Path)
    research.add_argument("--output-dir", type=Path, required=True)
    research.add_argument(
        "--order",
        choices=("event", "period"),
        default="event",
        help="period explicitly uses numeric IDs as unverified chronology",
    )
    research.add_argument("--seed", type=int, default=1729)
    research.add_argument("--timezone", default="UTC")
    analyze = commands.add_parser(
        "analyze-db", help="Analyze stored history and save random references"
    )
    analyze.add_argument("--db", type=Path)
    analyze.add_argument("--output-dir", type=Path, required=True)
    analyze.add_argument("--order", choices=("event", "period"), default="event")
    analyze.add_argument("--seed", type=int, default=1729)
    patterns = commands.add_parser(
        "pattern-analysis",
        help="Phase 3: analyze stored patterns and export CSV files; never changes the database",
    )
    patterns.add_argument("--db", type=Path)
    patterns.add_argument("--output-dir", type=Path, required=True)
    patterns.add_argument(
        "--order",
        choices=("event", "period"),
        default="period",
        help="period uses numeric IDs as unverified chronology",
    )
    patterns.add_argument("--seed", type=int, default=1729)
    patterns.add_argument(
        "--permutations", type=int, help="Random reorderings used to judge each pattern"
    )
    patterns.add_argument(
        "--dragon-length", type=int, default=5, help="Shortest streak listed as a dragon"
    )
    refresh = commands.add_parser(
        "update-features", help="Phase 3B: bring generated features in line with stored history"
    )
    refresh.add_argument("--db", type=Path)
    log = commands.add_parser("feature-log", help="Phase 3B: list recent feature updates")
    log.add_argument("--db", type=Path)
    log.add_argument("--limit", type=int, default=20)
    features = commands.add_parser(
        "feature-research",
        help="Phase 3B: refresh features, check them against chance, export training sets",
    )
    features.add_argument("--db", type=Path)
    features.add_argument("--output-dir", type=Path, required=True)
    features.add_argument(
        "--past-results",
        type=int,
        choices=(5, 10, 20, 50, 100, 500),
        default=10,
        help="Training set to check: rows with at least this many earlier results",
    )
    features.add_argument(
        "--reorderings", type=int, help="Random reorderings used to judge the features"
    )
    features.add_argument("--seed", type=int, default=1729)
    learn = commands.add_parser(
        "self-learning",
        help="Run, schedule or configure offline self-learning",
    )
    learn.add_argument("--db", type=Path)
    mode = learn.add_mutually_exclusive_group()
    mode.add_argument(
        "--retrain-every",
        type=int,
        metavar="ROUNDS",
        help="Schedule after 50–1000 new evaluable rounds, or use 0 for the adaptive interval",
    )
    mode.add_argument("--scheduled", action="store_true", help="Run due or recoverable work")
    mode.add_argument("--pause", action="store_true", help="Pause the active training job")
    mode.add_argument("--resume", action="store_true", help="Resume paused training")
    mode.add_argument("--stop", action="store_true", help="Stop automatic continuation of this job")
    mode.add_argument(
        "--rollback", action="store_true", help="Restore the previous verified champion"
    )
    mode.add_argument(
        "--automatic",
        choices=("on", "off"),
        help="Only change whether the desktop app trains by itself when training is due",
    )
    learn.add_argument(
        "--resources",
        choices=("light", "balanced", "advanced", "custom", "full"),
        help="How much of this computer this run may use (default: the choice saved in the app)",
    )
    learn.add_argument("--cpu-threads", type=int, help="Custom CPU thread limit")
    learn.add_argument("--trial-limit", type=int, help="Custom trials per model")
    learn.add_argument("--time-limit", type=int, help="Custom search seconds per model")
    learn.add_argument("--ram-mib", type=int, help="Custom RAM guard in MiB (0 disables it)")
    learn.add_argument(
        "--gpu", action="store_true", help="Use an NVIDIA graphics card where a model supports it"
    )
    registry = commands.add_parser(
        "model-registry",
        help="Phase 3D: list model types, their data requirements and recent training jobs",
    )
    registry.add_argument("--db", type=Path)
    worker = commands.add_parser(
        "training-worker", help="Internal: started by the app to run one training job"
    )
    worker.add_argument("--db", type=Path, required=True)
    worker.add_argument("--job", type=int, required=True)
    verify = commands.add_parser(
        "verify-feedback",
        help="Phase 6A/6B: check every stored offline evaluation, rebuild all 618 inputs of "
        "each prediction, and list the error reviews",
    )
    verify.add_argument("--db", type=Path)
    learning_status = commands.add_parser(
        "learning-status", help="Phase 3C: show accuracy, champion and recommendations"
    )
    learning_status.add_argument("--db", type=Path)
    errors = commands.add_parser(
        "error-analysis", help="Phase 3C: export every stored prediction and the error analysis"
    )
    errors.add_argument("--db", type=Path)
    errors.add_argument("--output-dir", type=Path, required=True)
    health = commands.add_parser(
        "health",
        help="Phase 6C: check database integrity, backups, resources, models, features and "
        "the shared error budget; exit 1 when a problem is found",
    )
    health.add_argument("--db", type=Path)
    diagnostics = commands.add_parser(
        "diagnostics", help="Phase 6C: export a complete diagnostic report to a new folder"
    )
    diagnostics.add_argument("--db", type=Path)
    diagnostics.add_argument("--output-dir", type=Path, required=True)
    return parser


def _train(repository: HistoryRepository, args: argparse.Namespace):
    from .learning_store import LearningStore
    from .training_controller import TrainingController
    from .training_jobs import Resources

    chosen = LearningStore(repository).resources()
    if args.resources:
        chosen["profile"] = args.resources
    limits = {
        key: getattr(args, key)
        for key in ("cpu_threads", "trial_limit", "time_limit", "ram_mib")
        if getattr(args, key) is not None
    }
    if limits:
        if args.resources and args.resources != "custom":
            raise ValueError("Manual limits require the Custom mode.")
        chosen.update(profile="custom", **limits)
    if args.gpu:
        chosen["gpu"] = True
    shown = ""

    def stage(text: str) -> None:
        nonlocal shown
        step = text.partition(":")[0]
        if step != shown and sys.stderr is not None:
            print(step, file=sys.stderr, flush=True)
        shown = step

    return TrainingController(repository).run(
        manual=not args.scheduled, resume=args.resume, stage=stage, resources=Resources(**chosen)
    )


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None or args.command == "gui":
        try:
            from .ui.main_window import launch

            return launch(
                getattr(args, "db", None) or default_database_path(),
                start_simulator=getattr(args, "start_simulator", False),
            )
        except (ImportError, OSError, sqlite3.Error, DatabaseError, BackupError, ValueError) as exc:
            # Windowed PyInstaller launches have no stderr. Show startup errors visibly.
            if sys.stderr is not None:
                print(f"Could not start WinGo AI Research: {exc}", file=sys.stderr)
            try:
                from PySide6.QtWidgets import QApplication, QMessageBox

                app = QApplication.instance() or QApplication([])
                QMessageBox.critical(None, "Startup error", str(exc))
                del app
            except ImportError:
                pass
            return 2
    if args.command == "training-worker":
        from .training_worker import work

        work(args.db, args.job)  # the job file records failures, with details on stderr
        return 0
    try:
        if args.command == "validate-csv":
            from .csv_import import parse_csv

            report = parse_csv(args.csv, naive_timezone=args.timezone)
            _emit(validation_summary(report))
            return 0 if report.is_valid else 2
        if args.command == "validate-data":
            from .importers import parse_data

            report = parse_data(args.path, naive_timezone=args.timezone)
            _emit(validation_summary(report))
            return 0 if report.is_valid else 2
        args.db = args.db or default_database_path()
        repository = HistoryRepository(args.db)
        if args.command == "research-csv":
            from .research import research_csv

            _emit(
                research_csv(
                    args.csv,
                    repository,
                    output_directory=args.output_dir,
                    order=args.order,
                    seed=args.seed,
                    naive_timezone=args.timezone,
                )
            )
            return 0
        if args.command == "analyze-db":
            from .research import analyze_database

            _emit(
                analyze_database(
                    repository, output_directory=args.output_dir, order=args.order, seed=args.seed
                )
            )
            return 0
        if args.command == "pattern-analysis":
            from .pattern_report import run_pattern_analysis, summary

            _emit(
                summary(
                    run_pattern_analysis(
                        repository,
                        output_directory=args.output_dir,
                        order=args.order,
                        seed=args.seed,
                        permutations=args.permutations,
                        dragon_length=args.dragon_length,
                    )
                )
            )
            return 0
        if args.command in {"update-features", "feature-log", "feature-research"}:
            from .feature_report import export_features, research_repository, summary
            from .feature_store import FeatureStore

            if not repository.path.is_file():
                raise DatabaseError(f"Database not found: {repository.path}")
            if args.command == "update-features":
                update = FeatureStore(repository).update(trigger="command")
                _emit(asdict(update))
                return 0 if update.status != "failed" else 2
            if args.command == "feature-log":
                _emit({"updates": FeatureStore(repository).log(args.limit)})
                return 0
            report = research_repository(
                repository, level=args.past_results, reorderings=args.reorderings, seed=args.seed
            )
            _emit(summary(export_features(report, repository, args.output_dir)))
            return 0
        if args.command == "verify-feedback":
            from .feedback_verification import audit, verify_features
            from .feedback_verification import summary as review_summary
            from .learning_report import DISCLAIMER
            from .learning_store import LearningStore

            if not repository.path.is_file():
                raise DatabaseError(f"Database not found: {repository.path}")
            store = LearningStore(repository)
            verification = verify_features(store, audit(store, features=True))
            _emit(
                {
                    "database": str(repository.path),
                    "verification": verification,
                    "reviews": [review_summary(item) for item in store.reviews()],
                    "disclaimer": DISCLAIMER,
                }
            )
            return 0 if verification["verified"] else 1
        if args.command in {"health", "diagnostics"}:
            if not repository.path.is_file():
                raise DatabaseError(f"Database not found: {repository.path}")
            if args.command == "health":
                from .learning_report import dashboard

                result = dashboard(repository, deep=True)["health"]
            else:
                from .diagnostics import export_diagnostics

                saved = export_diagnostics(repository, args.output_dir)
                result = {**saved["health"], "artifacts": saved["artifacts"]}
            _emit(result)
            return 1 if result["status"] == "Problem" else 0
        if args.command in {"self-learning", "learning-status", "error-analysis", "model-registry"}:
            from .learning_metrics import chance_baselines
            from .learning_report import dashboard, export_learning, registry
            from .learning_report import summary as learning_summary
            from .learning_store import LearningStore

            if not repository.path.is_file():
                raise DatabaseError(f"Database not found: {repository.path}")
            if args.command == "self-learning":
                if args.automatic:
                    LearningStore(repository).set_automatic(args.automatic == "on")
                    _emit({"automatic_training": args.automatic})
                elif args.retrain_every is not None:
                    LearningStore(repository).set_retrain_every(args.retrain_every)
                    _emit({"retrain_every": args.retrain_every})
                elif args.pause or args.stop or args.rollback:
                    from .training_controller import TrainingController

                    controller = TrainingController(repository)
                    if args.rollback:
                        _emit({"champion": controller.rollback()})
                    else:
                        action = "pause" if args.pause else "stop"
                        _emit({"action": action, "job": controller.control(action)})
                else:
                    _emit(asdict(_train(repository, args)))
            elif args.command == "model-registry":
                _emit({**registry(repository), "chance_baselines": chance_baselines()})
            elif args.command == "learning-status":
                _emit(learning_summary(dashboard(repository)))
            else:
                _emit(learning_summary(export_learning(repository, args.output_dir)))
            return 0
        if args.command in {"import-csv", "import-data", "import-authorized"}:
            provenance = {}
            if args.command == "import-authorized":
                from .authorized_csv import import_authorized_csv

                outcome = import_authorized_csv(repository, args.csv, args.provenance)
                status = repository.status()
                provenance = {
                    "file_digest_verified": True,
                    "provenance_review": "operator supplied",
                    "replayed": outcome.replayed,
                    "records": status.records,
                    "latest_completed_period": status.latest_completed_period,
                    "potential_missing_periods": status.missing_periods,
                }
            else:
                service = ImportService(repository)
                import_file = (
                    service.import_csv if args.command == "import-csv" else service.import_data
                )
                outcome = import_file(
                    args.csv, naive_timezone=args.timezone, allow_partial=args.allow_partial
                )
            training, training_warning = None, None
            if outcome.training_due:
                from .training_controller import TrainingController

                try:
                    training = TrainingController(repository).tick()
                except (DatabaseError, OSError, sqlite3.Error, ValueError) as exc:
                    training_warning = f"Import saved, but scheduled training failed: {exc}"
            _emit(
                {
                    "validation": validation_summary(outcome.validation),
                    "import": asdict(outcome.insertion),
                    "database": str(args.db.resolve()),
                    "backup_path": outcome.backup_path,
                    "backup_warning": outcome.backup_warning,
                    "feature_update": asdict(outcome.feature_update)
                    if outcome.feature_update
                    else None,
                    "feature_warning": outcome.feature_warning,
                    "learning_update": asdict(outcome.learning_update)
                    if outcome.learning_update
                    else None,
                    "learning_warning": outcome.learning_warning,
                    "scheduled_training": asdict(training) if training else None,
                    "training_warning": training_warning,
                    **provenance,
                }
            )
            return 0
        if args.command == "gaps" and args.limit < 1:
            raise ValueError("--limit must be positive")
        repository.initialize()
        if args.command == "init-db":
            _emit({"database": str(args.db.resolve()), "initialized": True})
        elif args.command == "status":
            current = repository.status()
            status = asdict(current)
            status["latest_completed_period"] = current.latest_completed_period
            status["collection_metrics"] = asdict(repository.metrics())
            status["historical_sync"] = repository.integration_status(
                current.latest_completed_period
            )
            status["latest_recorded_result"] = (
                asdict(repository.latest_record(current.latest_completed_period))
                if current.latest_completed_period
                else None
            )
            _emit(status)
        elif args.command == "export-csv":
            from .export import export_csv

            _emit(asdict(export_csv(repository, args.output)))
        elif args.command == "backup":
            from .backup import BackupManager

            _emit({"backup": str(BackupManager(repository).create_backup())})
        elif args.command == "gaps":
            report = repository.detect_missing_periods()
            _emit(
                {
                    "total_missing": report.total_missing,
                    "ranges": [
                        {"start": str(gap.start), "end": str(gap.end), "count": gap.count}
                        for gap in report.ranges[: args.limit]
                    ],
                    "ranges_truncated": len(report.ranges) > args.limit,
                    "ambiguous_numeric_ids": report.ambiguous_numeric_ids,
                    "assumption": "One consecutive numeric period sequence, step 1; review resets.",
                }
            )
        return 0
    except ValidationFailed as exc:
        _emit({"error": str(exc), "validation": validation_summary(exc.report)})
        return 2
    except (CSVImportError, OSError, sqlite3.Error, DatabaseError, BackupError, ValueError) as exc:
        _emit({"error": str(exc)})
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

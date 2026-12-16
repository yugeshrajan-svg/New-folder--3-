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
        if name == "gaps":
            command.add_argument("--limit", type=int, default=100, help="Maximum ranges to print")
        if name in {"import-csv", "import-data"}:
            command.add_argument("csv", type=Path)
            command.add_argument("--timezone", default="UTC", help="Zone for naive timestamps")
            command.add_argument("--allow-partial", action="store_true")
        if name == "export-csv":
            command.add_argument("output", type=Path)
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
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None or args.command == "gui":
        try:
            from .ui.main_window import launch

            return launch(getattr(args, "db", None) or default_database_path())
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
        if args.command in {"import-csv", "import-data"}:
            service = ImportService(repository)
            import_file = (
                service.import_csv if args.command == "import-csv" else service.import_data
            )
            outcome = import_file(
                args.csv, naive_timezone=args.timezone, allow_partial=args.allow_partial
            )
            _emit(
                {
                    "validation": validation_summary(outcome.validation),
                    "import": asdict(outcome.insertion),
                    "database": str(args.db.resolve()),
                    "backup_path": outcome.backup_path,
                    "backup_warning": outcome.backup_warning,
                }
            )
            return 0
        if args.command == "gaps" and args.limit < 1:
            raise ValueError("--limit must be positive")
        repository.initialize()
        if args.command == "init-db":
            _emit({"database": str(args.db.resolve()), "initialized": True})
        elif args.command == "status":
            status = asdict(repository.status())
            status["latest_completed_period"] = repository.status().latest_completed_period
            status["collection_metrics"] = asdict(repository.metrics())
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

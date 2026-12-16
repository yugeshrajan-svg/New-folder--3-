"""Application operations shared by the CLI and desktop interface."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from .backup import BackupError
from .csv_import import CSVValidationReport, parse_csv
from .database import HistoryRepository, InsertReport


class ValidationFailed(ValueError):
    """No records were written because a CSV contains invalid rows."""

    def __init__(self, report: CSVValidationReport):
        self.report = report
        super().__init__(f"CSV contains {report.invalid_rows} invalid row(s); no records written.")


@dataclass(frozen=True)
class ImportOutcome:
    validation: CSVValidationReport
    insertion: InsertReport
    backup_path: Path | None = None
    backup_warning: str | None = None


class ImportService:
    def __init__(self, repository: HistoryRepository):
        self.repository = repository
        from .backup import BackupManager

        self.backups = BackupManager(repository)

    def preview(self, path: str | Path, *, naive_timezone: str = "UTC") -> CSVValidationReport:
        return parse_csv(path, naive_timezone=naive_timezone)

    def commit(
        self,
        report: CSVValidationReport,
        *,
        source_name: str = "",
        allow_partial: bool = False,
    ) -> ImportOutcome:
        if report.invalid_rows and not allow_partial:
            raise ValidationFailed(report)
        self.repository.initialize()
        if report.records and self.repository.count_records():
            self.backups.ensure_backup(reason="pre-import", max_age=timedelta(0))
        insertion = self.repository.import_records(report.records, source_name=source_name)
        backup_path = None
        backup_warning = None
        if insertion.inserted:
            try:
                backup_path = self.backups.ensure_backup(reason="post-import", max_age=timedelta(0))
            except (BackupError, OSError) as exc:
                # Report the durable import accurately even if its backup fails.
                backup_warning = f"Import saved, but the new backup failed: {exc}"
        return ImportOutcome(
            validation=report,
            insertion=insertion,
            backup_path=backup_path,
            backup_warning=backup_warning,
        )

    def import_csv(
        self,
        path: str | Path,
        *,
        naive_timezone: str = "UTC",
        allow_partial: bool = False,
    ) -> ImportOutcome:
        report = self.preview(path, naive_timezone=naive_timezone)
        return self.commit(report, source_name=Path(path).name, allow_partial=allow_partial)

    def preview_data(self, path: str | Path, *, naive_timezone: str = "UTC") -> CSVValidationReport:
        from .importers import parse_data

        return parse_data(path, naive_timezone=naive_timezone)

    def import_data(
        self, path: str | Path, *, naive_timezone: str = "UTC", allow_partial: bool = False
    ) -> ImportOutcome:
        report = self.preview_data(path, naive_timezone=naive_timezone)
        return self.commit(report, source_name=Path(path).name, allow_partial=allow_partial)

    def collect_rows(
        self,
        rows: Iterable[Mapping],
        *,
        source_name: str,
        collection_timestamp,
        naive_timezone: str = "UTC",
    ) -> ImportOutcome:
        from .importers import parse_rows

        report = parse_rows(
            rows,
            source_name=source_name,
            collection_timestamp=collection_timestamp,
            naive_timezone=naive_timezone,
        )
        return self.commit(report, source_name=source_name)

    def ensure_daily_backup(self):
        return self.backups.ensure_backup(reason="daily")

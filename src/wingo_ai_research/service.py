"""Application operations shared by the CLI and desktop interface."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from .backup import BackupError
from .csv_import import CSVValidationReport, parse_csv
from .database import HistoryRepository, InsertReport
from .domain import HistoricalBatch

if TYPE_CHECKING:
    from .feature_store import FeatureUpdate
    from .self_learning import LearningUpdate


# A live session saves a batch every few seconds. Backing up each one would push every
# older snapshot out of the retained set within minutes.
LIVE_BACKUP_AGE = timedelta(minutes=15)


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
    feature_update: FeatureUpdate | None = None
    feature_warning: str | None = None
    learning_update: LearningUpdate | None = None
    learning_warning: str | None = None
    training_due: bool = False
    replayed: bool = False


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
        historical_batch: HistoricalBatch | None = None,
        after_save: Callable[[], None] | None = None,
    ) -> ImportOutcome:
        """``after_save`` runs once new rows are stored, before the slower derived work.
        It must handle its own errors: the import is already durable."""
        if report.invalid_rows and not allow_partial:
            raise ValidationFailed(report)
        self.repository.initialize()
        backup_age = LIVE_BACKUP_AGE if historical_batch else timedelta(0)
        insertion = self.repository.receipt(historical_batch) if historical_batch else None
        replayed = insertion is not None
        if insertion is None:
            if report.records and self.repository.count_records():
                self.backups.ensure_backup(reason="pre-import", max_age=backup_age)
            if historical_batch:
                insertion, replayed = self.repository.receive_records(
                    report.records, source_name, historical_batch
                )
            else:
                insertion = self.repository.import_records(report.records, source_name=source_name)
        backup_path = None
        backup_warning = None
        if after_save is not None and insertion.inserted and not replayed:
            after_save()
        if insertion.inserted and not replayed:
            try:
                backup_path = self.backups.ensure_backup(reason="post-import", max_age=backup_age)
            except (BackupError, OSError) as exc:
                # Report the durable import accurately even if its backup fails.
                backup_warning = f"Import saved, but the new backup failed: {exc}"
        feature_update = None
        feature_warning = None
        learning_update = None
        learning_warning = None
        training_due = False
        if insertion.inserted or historical_batch:
            from .training_controller import TrainingController

            try:
                state = TrainingController(self.repository).refresh(
                    trigger="receiver replay" if replayed else "import",
                    duplicates=0 if replayed else insertion.duplicates,
                    conflicts=0 if replayed else insertion.conflicts,
                )
            except Exception as exc:
                # The transaction and any receipt are durable at this point.
                feature_warning = f"Import saved, but derived history could not be refreshed: {exc}"
            else:
                feature_update = state.features
                if feature_update.status == "failed":
                    feature_warning = (
                        f"Import saved, but features were not refreshed: {feature_update.message}"
                    )
                learning_update = state.learning
                training_due = state.scheduled
                if learning_update.status == "failed":
                    learning_warning = (
                        f"Import saved, but new rounds were not scored: {learning_update.message}"
                    )
        return ImportOutcome(
            validation=report,
            insertion=insertion,
            backup_path=backup_path,
            backup_warning=backup_warning,
            feature_update=feature_update,
            feature_warning=feature_warning,
            learning_update=learning_update,
            learning_warning=learning_warning,
            training_due=training_due,
            replayed=replayed,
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
        game_id: str | None = None,
        source_id: str | None = None,
        batch_id: str | None = None,
    ) -> ImportOutcome:
        """Accept rows from a trusted local caller that has verified source authorization."""
        from .integration import (
            HistoryBatch,
            HistoryReceiver,
            SourceAuthorization,
            source_identifier,
        )

        if not isinstance(source_name, str):
            raise ValueError("source_name must be text")
        receiver = HistoryReceiver(
            self.repository,
            SourceAuthorization(
                source_id or source_identifier("local", source_name), source_name, True, game_id
            ),
        )
        return receiver.receive(
            HistoryBatch(rows, collection_timestamp, game_id, source_id, batch_id),
            naive_timezone=naive_timezone,
            desktop_schedules=True,
        )

    def ensure_daily_backup(self):
        return self.backups.ensure_backup(reason="daily")

    def backup_changes(self, reason: str = "periodic") -> Path | None:
        """Back up saved results and evaluations that the newest backup does not contain."""
        return self.backups.create_backup(reason=reason) if self.backups.outdated() else None

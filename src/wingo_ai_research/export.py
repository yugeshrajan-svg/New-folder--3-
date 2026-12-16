"""Atomic UTF-8 history export from one consistent repository snapshot."""

from __future__ import annotations

import csv
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .database import HistoryRepository

CSV_COLUMNS = (
    "period_id",
    "number",
    "colour",
    "size",
    "timestamp",
    "collection_timestamp",
    "data_source",
    "timestamp_kind",
)


@dataclass(frozen=True)
class ExportReport:
    path: Path
    records: int


def _safe_source(value: str) -> str:
    """Neutralize spreadsheet formulas in user-supplied provenance text."""
    if value.lstrip(" \t\r\n")[:1] in {"=", "+", "-", "@"} or value[:1] in {"\t", "\r"}:
        return "'" + value
    return value


def export_csv(repository: HistoryRepository, path: str | Path) -> ExportReport:
    """Write all persisted results without exposing a half-written export.

    The period ID stays text in CSV. Spreadsheet applications may nevertheless
    coerce digit strings unless their import column type is explicitly Text.
    Formula-like data_source values receive an apostrophe for spreadsheet safety.
    """
    destination = Path(path).expanduser().resolve()
    if destination == repository.path or (
        destination.exists() and destination.samefile(repository.path)
    ):
        raise ValueError("CSV export must not overwrite the SQLite database.")
    if destination.is_file():
        with destination.open("rb") as existing:
            if existing.read(16) == b"SQLite format 3\x00":
                raise ValueError(
                    "CSV export must not overwrite an existing SQLite database or backup."
                )
    records = repository.fetch_records()
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="",
            dir=destination.parent,
            prefix=".wingo-export-",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
            writer = csv.writer(handle)
            writer.writerow(CSV_COLUMNS)
            for record in records:
                writer.writerow(
                    (
                        record.period_id,
                        record.number,
                        record.colour,
                        record.size,
                        record.timestamp.isoformat(timespec="microseconds"),
                        record.collection_timestamp.isoformat(timespec="microseconds")
                        if record.collection_timestamp is not None
                        else "",
                        _safe_source(record.data_source),
                        record.timestamp_kind,
                    )
                )
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, destination)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return ExportReport(destination, len(records))

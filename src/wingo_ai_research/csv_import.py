"""Bounded local CSV parsing. Parsing never writes to the database."""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from datetime import tzinfo
from pathlib import Path

from .domain import ResultRecord
from .validation import RowValidationError, resolve_timezone, validate_record

REQUIRED_COLUMNS = ("period_id", "number", "colour", "size", "timestamp")
_HEADER_ALIASES = {
    "period_id": "period_id",
    "periodid": "period_id",
    "period": "period_id",
    "number": "number",
    "colour": "colour",
    "color": "colour",
    "size": "size",
    "timestamp": "timestamp",
    "datetime": "timestamp",
    "date_time": "timestamp",
    "time": "timestamp",
}


class CSVImportError(ValueError):
    """The file cannot be safely interpreted as a complete supported CSV."""


@dataclass(frozen=True)
class CSVValidationIssue:
    row_number: int | None
    field: str
    message: str


@dataclass(frozen=True)
class CSVValidationReport:
    records: list[ResultRecord]
    issues: list[CSVValidationIssue]
    total_rows: int
    invalid_rows: int
    naive_timestamp_rows: int
    issues_truncated: bool = False

    @property
    def is_valid(self) -> bool:
        return self.invalid_rows == 0

    @property
    def valid_rows(self) -> int:
        return len(self.records)


def _canonical_header(value: str) -> str:
    normalized = value.strip().casefold().replace(" ", "_").replace("-", "_")
    return _HEADER_ALIASES.get(normalized, normalized)


def _choose_delimiter(header_line: str) -> str:
    """Use the schema-bearing header, avoiding Sniffer guesses based on data."""
    best_delimiter, best_score = ",", (-1, -1)
    for delimiter in (",", ";", "\t"):
        try:
            columns = next(csv.reader([header_line], delimiter=delimiter, strict=True))
        except (csv.Error, StopIteration):
            continue
        canonical = {_canonical_header(column) for column in columns}
        score = (len(canonical.intersection(REQUIRED_COLUMNS)), len(columns))
        if score > best_score:
            best_delimiter, best_score = delimiter, score
    return best_delimiter


def parse_csv(
    path: str | Path,
    *,
    naive_timezone: str | tzinfo = "UTC",
    max_rows: int = 250_000,
    max_issues: int = 1_000,
    max_bytes: int = 64 * 1024 * 1024,
) -> CSVValidationReport:
    """Parse a UTF-8 CSV with comma, semicolon, or tab separators.

    Field aliases, case, whitespace, and a UTF-8 BOM are accepted. Extra named
    columns are ignored. Duplicate canonical headers, malformed CSV syntax, file
    errors, and resource limits raise CSVImportError. Invalid data rows are kept
    out of records and represented by issues. The caller must use is_valid before
    committing an all-or-nothing import; an issue display cap never hides failure.

    row_number is the physical line at which the CSV record ends, as supplied by
    csv.DictReader.line_num. Fully blank records do not count toward total_rows.
    """
    for name, value in (
        ("max_rows", max_rows),
        ("max_issues", max_issues),
        ("max_bytes", max_bytes),
    ):
        if type(value) is not int or value < 1:
            raise ValueError(f"{name} must be a positive integer")
    selected_timezone = resolve_timezone(naive_timezone)
    source = Path(path)
    try:
        # Reading at most limit + 1 also catches files that grow after stat().
        if source.stat().st_size > max_bytes:
            raise CSVImportError(f"CSV exceeds the {max_bytes:,}-byte size limit")
        with source.open("rb") as handle:
            data = handle.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise CSVImportError(f"CSV exceeds the {max_bytes:,}-byte size limit")
        decoded = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise CSVImportError("CSV must use UTF-8 encoding; save or export it as UTF-8 CSV") from exc
    except OSError as exc:
        raise CSVImportError(f"Cannot read CSV: {exc}") from exc
    if "\x00" in decoded:
        raise CSVImportError("CSV contains NUL bytes; export a plain UTF-8 CSV")
    if not decoded.strip():
        raise CSVImportError("CSV is empty")
    # Permit empty lines before the header while retaining physical line numbers.
    lines = decoded.splitlines(keepends=True)
    header_index = next((i for i, line in enumerate(lines) if line.strip()), 0)
    header_line = lines[header_index]
    reader = csv.DictReader(
        io.StringIO("".join(lines[header_index:]), newline=""),
        delimiter=_choose_delimiter(header_line),
        strict=True,
    )
    try:
        raw_headers = reader.fieldnames
    except csv.Error as exc:
        raise CSVImportError(f"Invalid CSV header: {exc}") from exc
    if not raw_headers:
        raise CSVImportError("CSV has no header")
    headers = [_canonical_header(column) for column in raw_headers]
    if any(not column for column in headers):
        raise CSVImportError("CSV header contains an empty column name")
    if len(headers) != len(set(headers)):
        raise CSVImportError("CSV header has duplicate columns or aliases for the same field")
    missing = [column for column in REQUIRED_COLUMNS if column not in headers]
    if missing:
        raise CSVImportError("CSV is missing required columns: " + ", ".join(missing))
    reader.fieldnames = headers
    records: list[ResultRecord] = []
    issues: list[CSVValidationIssue] = []
    total_rows = invalid_rows = naive_rows = 0
    issues_truncated = False

    def add_issue(row_number: int, field: str, message: str) -> None:
        nonlocal issues_truncated
        if len(issues) < max_issues:
            issues.append(CSVValidationIssue(row_number, field, message))
        else:
            issues_truncated = True

    try:
        for row in reader:
            line_number = reader.line_num + header_index
            if None not in row and all(
                value is None or not value.strip() for value in row.values()
            ):
                continue
            total_rows += 1
            if total_rows > max_rows:
                raise CSVImportError(f"CSV exceeds the {max_rows:,}-row limit")
            if None in row or any(value is None for value in row.values()):
                invalid_rows += 1
                add_issue(line_number, "row", "cell count does not match the CSV header")
                continue
            try:
                result = validate_record(row, naive_timezone=selected_timezone)
            except RowValidationError as exc:
                invalid_rows += 1
                for problem in exc.problems:
                    add_issue(line_number, problem.field, problem.message)
                continue
            records.append(result.record)
            naive_rows += int(result.timestamp_was_naive)
    except csv.Error as exc:
        raise CSVImportError(
            f"Invalid CSV near line {reader.line_num + header_index}: {exc}"
        ) from exc
    return CSVValidationReport(
        records, issues, total_rows, invalid_rows, naive_rows, issues_truncated
    )

"""Local CSV, JSON and saved HTML adapters sharing the Phase 1 validators.

These adapters never fetch a URL or write to SQLite. Missing event timestamps
are explicitly marked as collection times; result labels are never inferred.
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, tzinfo
from hashlib import sha256
from hmac import compare_digest
from html.parser import HTMLParser
from pathlib import Path

from .csv_import import CSVImportError, CSVValidationIssue, CSVValidationReport
from .domain import ResultRecord
from .validation import RowValidationError, ValidationProblem, resolve_timezone, validate_record

CORE_COLUMNS = ("period_id", "number", "colour", "size")
MAX_BYTES = 64 * 1024 * 1024
MAX_ROWS = 250_000
MAX_ISSUES = 1_000
HEADER_ALIASES = {
    "period_id": "period_id",
    "periodid": "period_id",
    "period": "period_id",
    "issue": "period_id",
    "issue_number": "period_id",
    "issue_no": "period_id",
    "number": "number",
    "result_number": "number",
    "result": "number",
    "colour": "colour",
    "color": "colour",
    "size": "size",
    "big_small": "size",
    "bigsmall": "size",
    "big/small": "size",
    "timestamp": "timestamp",
    "datetime": "timestamp",
    "date_time": "timestamp",
    "time": "timestamp",
    "event_timestamp": "timestamp",
    "collection_timestamp": "collection_timestamp",
    "collected_at": "collection_timestamp",
    "collection_time": "collection_timestamp",
    "data_source": "data_source",
    "source": "data_source",
    "source_name": "data_source",
    "timestamp_kind": "timestamp_kind",
    "completed": "completed",
    "is_completed": "completed",
    "status": "completed",
}


def canonical_header(value: str) -> str:
    """Canonicalize only known labels; a value never becomes executable code."""
    normalized = "_".join(value.strip().casefold().replace("-", "_").split())
    return HEADER_ALIASES.get(normalized, normalized)


def _check_limits(**limits: int) -> None:
    for name, value in limits.items():
        if type(value) is not int or value < 1:
            raise ValueError(f"{name} must be a positive integer")


def _read_text(path: Path, max_bytes: int, *, expected_sha256: str | None = None) -> str:
    try:
        if path.stat().st_size > max_bytes:
            raise CSVImportError(f"Import exceeds the {max_bytes:,}-byte limit")
        with path.open("rb") as handle:
            raw = handle.read(max_bytes + 1)
        if len(raw) > max_bytes:
            raise CSVImportError(f"Import exceeds the {max_bytes:,}-byte limit")
        if expected_sha256 is not None and not compare_digest(
            sha256(raw).hexdigest(), expected_sha256
        ):
            raise CSVImportError("The file SHA-256 does not match the provenance manifest")
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise CSVImportError("Import must use UTF-8 encoding") from exc
    except OSError as exc:
        raise CSVImportError(f"Cannot read import: {exc}") from exc
    if "\x00" in text:
        raise CSVImportError("Import contains NUL bytes")
    if not text.strip():
        raise CSVImportError("Import is empty")
    return text


def _collection_time(value: datetime | None) -> datetime:
    value = value if value is not None else datetime.now(UTC)
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("collection_timestamp must be a timezone-aware datetime")
    try:
        return value.astimezone(UTC)
    except (ValueError, OverflowError) as exc:
        raise ValueError("collection_timestamp cannot be normalized to UTC") from exc


def _normalize_mapping(raw: object) -> dict:
    if not isinstance(raw, Mapping):
        raise ValueError("Each result must be an object with named fields")
    values = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not key.strip():
            raise ValueError("Field names must be nonempty text")
        canonical = canonical_header(key)
        if canonical in values:
            raise ValueError(f"Duplicate fields or aliases for {canonical}")
        values[canonical] = value
    return values


def _is_blank(value: object) -> bool:
    return value is None or isinstance(value, str) and not value.strip()


def _validate_phase2_row(
    raw: object,
    *,
    source_name: str,
    selected_timezone: tzinfo,
    collected_at: datetime,
) -> tuple[ResultRecord, bool]:
    values = _normalize_mapping(raw)
    completed = values.get("completed")
    if "completed" in values:
        complete = completed is True or (
            isinstance(completed, str)
            and completed.strip().casefold()
            in {"true", "yes", "1", "completed", "complete", "finished", "settled"}
        )
        if not complete:
            raise ValueError(
                "Result is not explicitly completed; pending results cannot be imported"
            )
    clean = {key: values.get(key) for key in CORE_COLUMNS}
    for key in ("period_id", "number"):
        if type(clean[key]) is int:
            clean[key] = str(clean[key])
    event_timestamp = values.get("timestamp")
    missing_event_time = _is_blank(event_timestamp)
    clean["timestamp"] = collected_at.isoformat() if missing_event_time else event_timestamp
    validated = validate_record(clean, naive_timezone=selected_timezone)
    collection_value = values.get("collection_timestamp")
    collection_was_naive = False
    if _is_blank(collection_value):
        collection_time = collected_at
    else:
        try:
            metadata_time = validate_record(
                {**clean, "timestamp": collection_value}, naive_timezone=selected_timezone
            )
        except RowValidationError as exc:
            raise RowValidationError(
                [
                    ValidationProblem("collection_timestamp", problem.message)
                    for problem in exc.problems
                ]
            ) from exc
        collection_time = metadata_time.record.timestamp
        collection_was_naive = metadata_time.timestamp_was_naive
    kind = values.get("timestamp_kind")
    kind = "collection" if missing_event_time and _is_blank(kind) else kind
    kind = "event" if _is_blank(kind) else kind
    if not isinstance(kind, str) or kind.strip().casefold() not in {"event", "collection"}:
        raise ValueError("timestamp_kind must be event or collection")
    kind = kind.strip().casefold()
    if missing_event_time and kind == "event":
        raise ValueError("An event timestamp is required when timestamp_kind is event")
    data_source = values.get("data_source")
    if _is_blank(data_source):
        data_source = source_name
    if not isinstance(data_source, str):
        raise ValueError("data_source must be text")
    base = validated.record
    return ResultRecord(
        base.period_id,
        base.number,
        base.colour,
        base.size,
        collection_time if missing_event_time else base.timestamp,
        collection_timestamp=collection_time,
        data_source=data_source.strip(),
        timestamp_kind=kind,
    ), validated.timestamp_was_naive or collection_was_naive


def _report_from_rows(
    rows: Iterable[tuple[int, object, str | None]],
    *,
    source_name: str,
    naive_timezone: str | tzinfo,
    collection_timestamp: datetime | None,
    max_rows: int,
    max_issues: int,
) -> CSVValidationReport:
    _check_limits(max_rows=max_rows, max_issues=max_issues)
    if not isinstance(source_name, str) or not source_name.strip() or len(source_name) > 4096:
        raise ValueError("source_name must contain 1 to 4096 characters")
    selected_timezone = resolve_timezone(naive_timezone)
    collected_at = _collection_time(collection_timestamp)
    records, issues = [], []
    total_rows = invalid_rows = naive_rows = 0
    issues_truncated = False

    def add_issue(line: int, field: str, message: str):
        nonlocal issues_truncated
        if len(issues) < max_issues:
            issues.append(CSVValidationIssue(line, field, message))
        else:
            issues_truncated = True

    for line, raw, row_error in rows:
        total_rows += 1
        if total_rows > max_rows:
            raise CSVImportError(f"Import exceeds the {max_rows:,}-row limit")
        if row_error:
            invalid_rows += 1
            add_issue(line, "row", row_error)
            continue
        try:
            record, naive = _validate_phase2_row(
                raw,
                source_name=source_name,
                selected_timezone=selected_timezone,
                collected_at=collected_at,
            )
        except RowValidationError as exc:
            invalid_rows += 1
            for problem in exc.problems:
                add_issue(line, problem.field, problem.message)
            continue
        except (ValueError, TypeError) as exc:
            invalid_rows += 1
            add_issue(line, "row", str(exc))
            continue
        records.append(record)
        naive_rows += int(naive)
    return CSVValidationReport(
        records, issues, total_rows, invalid_rows, naive_rows, issues_truncated
    )


def parse_rows(
    rows: Iterable[Mapping],
    *,
    source_name: str,
    naive_timezone: str | tzinfo = "UTC",
    collection_timestamp: datetime | None = None,
    max_rows: int = MAX_ROWS,
    max_issues: int = MAX_ISSUES,
) -> CSVValidationReport:
    """Validate already-extracted historical rows, for example from Chrome.

    A missing event timestamp uses collection time with ``timestamp_kind`` set
    to ``collection``. Missing colour/size values remain validation errors.
    ``completed``/``status`` fields, when present, must explicitly indicate a
    completed result. The caller is responsible for selecting a history source.
    """
    return _report_from_rows(
        ((index, row, None) for index, row in enumerate(rows, start=1)),
        source_name=source_name,
        naive_timezone=naive_timezone,
        collection_timestamp=collection_timestamp,
        max_rows=max_rows,
        max_issues=max_issues,
    )


def _csv_rows(text: str) -> Iterable[tuple[int, dict, str | None]]:
    lines = text.splitlines(keepends=True)
    header_index = next((index for index, line in enumerate(lines) if line.strip()), 0)
    header_line = lines[header_index] if lines else ""
    best = (None, (-1, -1))
    for delimiter in (",", ";", "\t"):
        try:
            headers = next(csv.reader([header_line], delimiter=delimiter, strict=True))
        except (csv.Error, StopIteration):
            continue
        score = (len(set(map(canonical_header, headers)).intersection(CORE_COLUMNS)), len(headers))
        if score > best[1]:
            best = (delimiter, score)
    reader = csv.DictReader(
        io.StringIO("".join(lines[header_index:]), newline=""),
        delimiter=best[0] or ",",
        strict=True,
    )
    try:
        raw_headers = reader.fieldnames
        if not raw_headers:
            raise CSVImportError("Import has no CSV header")
        headers = [canonical_header(column) for column in raw_headers]
        if any(not header for header in headers) or len(headers) != len(set(headers)):
            raise CSVImportError("CSV header contains empty or duplicate columns/aliases")
        missing = set(CORE_COLUMNS).difference(headers)
        if missing:
            raise CSVImportError("CSV is missing required columns: " + ", ".join(sorted(missing)))
        reader.fieldnames = headers
        for row in reader:
            if None not in row and all(_is_blank(value) for value in row.values()):
                continue
            error = (
                "Cell count does not match CSV header"
                if (None in row or any(value is None for value in row.values()))
                else None
            )
            yield reader.line_num + header_index, row, error
    except csv.Error as exc:
        raise CSVImportError(
            f"Invalid CSV near line {reader.line_num + header_index}: {exc}"
        ) from exc


def parse_authorized_csv(
    path: Path,
    *,
    expected_sha256: str,
    source_url: str,
    source_name: str,
    game_id: str,
    collected_at: datetime,
    naive_timezone: str,
) -> CSVValidationReport:
    """Validate the same bytes whose file digest was recorded by the operator."""
    text = _read_text(path, MAX_BYTES, expected_sha256=expected_sha256)

    def rows():
        for line, row, error in _csv_rows(text):
            if error is None:
                if row.get("game_id", "").strip() not in {"", game_id}:
                    error = "Row game ID does not match the provenance manifest"
                elif row.get("data_source", "").strip() not in {"", source_url, source_name}:
                    error = "Row data source does not match the provenance manifest"
                row["data_source"] = source_name
            yield line, row, error

    return _report_from_rows(
        rows(),
        source_name=source_name,
        naive_timezone=naive_timezone,
        collection_timestamp=collected_at,
        max_rows=MAX_ROWS,
        max_issues=MAX_ISSUES,
    )


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise CSVImportError(f"JSON contains a duplicate key: {key}")
        result[key] = value
    return result


def _reject_json_constant(value: str):
    raise CSVImportError(f"JSON contains non-finite value: {value}")


def _json_rows(text: str) -> Iterable[tuple[int, object, None]]:
    try:
        data = json.loads(
            text,
            object_pairs_hook=_unique_json_object,
            parse_constant=_reject_json_constant,
        )
    except (json.JSONDecodeError, RecursionError, ValueError) as exc:
        raise CSVImportError(f"Invalid JSON: {exc}") from exc
    if isinstance(data, dict):
        if "results" not in data:
            raise CSVImportError("JSON object must contain a results array")
        data = data["results"]
    if not isinstance(data, list):
        raise CSVImportError("JSON must be a result array or an object containing a results array")
    return ((index, row, None) for index, row in enumerate(data, start=1))


class _HistoryTableParser(HTMLParser):
    """Read literal table cells only; scripts/styles are never interpreted."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables: list[list[list[str]]] = []
        self.table_depth = 0
        self.table = None
        self.row = None
        self.cell = None
        self.skip_depth = 0
        self.malformed = False

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.skip_depth += 1
        if self.skip_depth:
            return
        if tag == "table":
            self.table_depth += 1
            if self.table_depth == 1:
                self.table = []
        elif self.table_depth == 1 and tag == "tr":
            if self.row is not None:
                self.malformed = True
            self.row = []
        elif self.table_depth == 1 and tag in {"td", "th"} and self.row is not None:
            if self.cell is not None:
                self.malformed = True
            self.cell = []
        elif tag == "br" and self.cell is not None:
            self.cell.append(" ")

    def handle_endtag(self, tag):
        if tag in {"script", "style"} and self.skip_depth:
            self.skip_depth -= 1
            return
        if self.skip_depth:
            return
        if self.table_depth == 1 and tag in {"td", "th"} and self.cell is not None:
            self.row.append("".join(self.cell).strip())
            self.cell = None
        elif self.table_depth == 1 and tag == "tr" and self.row is not None:
            if self.cell is not None:
                self.malformed = True
            if self.row:
                self.table.append(self.row)
            self.row = None
        elif tag == "table" and self.table_depth:
            if self.table_depth == 1 and self.table is not None:
                if self.row is not None or self.cell is not None:
                    self.malformed = True
                self.tables.append(self.table)
                self.table = None
            self.table_depth -= 1

    def handle_data(self, data):
        if not self.skip_depth and self.table_depth == 1 and self.cell is not None:
            self.cell.append(data)


def _html_rows(text: str) -> Iterable[tuple[int, dict, str | None]]:
    parser = _HistoryTableParser()
    try:
        parser.feed(text)
        parser.close()
    except (ValueError, RecursionError) as exc:
        raise CSVImportError(f"Cannot parse HTML tables: {exc}") from exc
    if parser.malformed or parser.table_depth:
        raise CSVImportError(
            "HTML has incomplete or malformed table rows; export well-formed HTML, CSV or JSON"
        )
    matched = False
    ordinal = 0
    for table in parser.tables:
        for header_index, raw_header in enumerate(table):
            headers = [canonical_header(value) for value in raw_header]
            if not set(CORE_COLUMNS).issubset(headers):
                continue
            if len(headers) != len(set(headers)) or any(not value for value in headers):
                raise CSVImportError(
                    "HTML history table contains empty or duplicate headers/aliases"
                )
            matched = True
            for cells in table[header_index + 1 :]:
                if [canonical_header(value) for value in cells] == headers:
                    continue  # Repeated print/export table header.
                ordinal += 1
                error = (
                    None if len(cells) == len(headers) else "Cell count differs from HTML header"
                )
                yield ordinal, dict(zip(headers, cells, strict=False)), error
            break
    if not matched:
        raise CSVImportError(
            "No static HTML table has period, number, colour and size headers. "
            "Export CSV/JSON or review a screenshot instead."
        )


def parse_data(
    path: str | Path,
    *,
    naive_timezone: str | tzinfo = "UTC",
    collection_timestamp: datetime | None = None,
    max_rows: int = MAX_ROWS,
    max_issues: int = MAX_ISSUES,
    max_bytes: int = MAX_BYTES,
) -> CSVValidationReport:
    """Parse a local history export while preserving provenance and validation.

    Supported suffixes are .csv/.tsv, .json and .html/.htm. JSON takes a list
    or an object containing ``results``. Saved HTML must contain literal table
    rows; JavaScript-generated/network data is deliberately not executed.
    """
    _check_limits(max_bytes=max_bytes, max_rows=max_rows, max_issues=max_issues)
    source = Path(path)
    kind = source.suffix.casefold()
    if kind not in {".csv", ".tsv", ".json", ".html", ".htm"}:
        raise CSVImportError("Supported history exports are CSV, TSV, JSON, HTML and HTM")
    text = _read_text(source, max_bytes)
    if kind in {".csv", ".tsv"}:
        rows = _csv_rows(text)
    elif kind == ".json":
        rows = _json_rows(text)
    else:
        rows = _html_rows(text)
    return _report_from_rows(
        rows,
        source_name=source.name,
        naive_timezone=naive_timezone,
        collection_timestamp=collection_timestamp,
        max_rows=max_rows,
        max_issues=max_issues,
    )

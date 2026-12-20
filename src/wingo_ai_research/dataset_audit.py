"""Byte-preserving source snapshots and explicitly declared label checks."""

from __future__ import annotations

import csv
import hashlib
import io
import os
import re
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path

from .csv_import import CSVValidationIssue, CSVValidationReport
from .domain import ResultRecord
from .importers import canonical_header, parse_data
from .periods import period_distance

PROFILE_NAME = "standard-0-9"
PROFILE_REFERENCE = "https://dmplay.kalam.trade/wingo-rules/"


@dataclass(frozen=True)
class SourceSnapshot:
    original_path: Path
    backup_path: Path
    sha256: str
    bytes: int


def preserve_source(path: str | Path, directory: str | Path) -> SourceSnapshot:
    """Save the exact bytes under a content-addressed filename; never edit the source."""
    source = Path(path).expanduser().resolve()
    with source.open("rb") as handle:
        content = handle.read(64 * 1024 * 1024 + 1)
    if len(content) > 64 * 1024 * 1024:
        raise ValueError("Source exceeds the 64 MiB snapshot limit.")
    digest = hashlib.sha256(content).hexdigest()
    folder = Path(directory).expanduser().resolve()
    stem = re.sub(r"[^A-Za-z0-9_-]", "_", source.stem)[:60] or "history"
    target = folder / f"{stem}_{digest}{source.suffix.lower()}"
    if target == source:
        raise ValueError("Source backup must have a different path from the original.")
    folder.mkdir(parents=True, exist_ok=True)
    if target.exists():
        if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
            raise ValueError(
                "Existing source snapshot failed its checksum; it was not overwritten."
            )
        return SourceSnapshot(source, target, digest, len(content))
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=folder, prefix=".source-", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        if hashlib.sha256(temporary.read_bytes()).hexdigest() != digest:
            raise OSError("Source snapshot checksum failed.")
        os.replace(temporary, target)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return SourceSnapshot(source, target, digest, len(content))


def parse_snapshot(snapshot: SourceSnapshot, *, naive_timezone: str = "UTC"):
    if hashlib.sha256(snapshot.backup_path.read_bytes()).hexdigest() != snapshot.sha256:
        raise ValueError("Source snapshot changed after it was preserved.")
    report = parse_data(snapshot.backup_path, naive_timezone=naive_timezone)
    records = [
        replace(record, data_source=snapshot.original_path.name)
        if record.data_source == snapshot.backup_path.name
        else record
        for record in report.records
    ]
    return replace(report, records=records)


def describe_csv_columns(snapshot: SourceSnapshot) -> dict:
    content = snapshot.backup_path.read_text(encoding="utf-8-sig")
    first_line = next((line for line in content.splitlines() if line.strip()), "")
    candidates = []
    for delimiter in (",", ";", "\t"):
        columns = next(csv.reader(io.StringIO(first_line), delimiter=delimiter), [])
        canonical = [canonical_header(column) for column in columns]
        score = len(set(canonical) & {"period_id", "number", "colour", "size"})
        candidates.append((score, delimiter, columns, canonical))
    _, delimiter, columns, canonical = max(candidates, key=lambda item: item[0])
    return {
        "encoding": "UTF-8 (optional BOM)",
        "delimiter": delimiter,
        "raw_columns": columns,
        "canonical_columns": canonical,
        "event_timestamp_present": "timestamp" in canonical,
    }


def expected_labels(number: int) -> tuple[str, str]:
    if type(number) is not int or number not in range(10):
        raise ValueError("Number must be an integer from 0 to 9.")
    colour = (
        "red+violet"
        if number == 0
        else "green+violet"
        if number == 5
        else "red"
        if number % 2 == 0
        else "green"
    )
    return colour, "small" if number < 5 else "big"


def classification_issues(records: list[ResultRecord]) -> list[dict]:
    issues = []
    for record in records:
        colour, size = expected_labels(record.number)
        if record.colour != colour or record.size != size:
            issues.append(
                {
                    "period_id": record.period_id,
                    "number": record.number,
                    "actual_colour": record.colour,
                    "expected_colour": colour,
                    "actual_size": record.size,
                    "expected_size": size,
                }
            )
    return issues


def check_classifications(report: CSVValidationReport) -> tuple[CSVValidationReport, dict]:
    """Opt-in ruleset audit; ordinary Phase 1/2 imports remain rule-independent."""
    mismatches = classification_issues(report.records)
    invalid_period_rows = {
        (item["period_id"], item["number"], item["actual_colour"], item["actual_size"])
        for item in mismatches
    }
    valid = [
        r
        for r in report.records
        if (r.period_id, r.number, r.colour, r.size) not in invalid_period_rows
    ]
    new_issues = [
        CSVValidationIssue(
            None,
            "classification",
            f"Period {item['period_id']}: number {item['number']} expects "
            f"{item['expected_colour']}/{item['expected_size']} under {PROFILE_NAME}; "
            f"found {item['actual_colour']}/{item['actual_size']}.",
        )
        for item in mismatches
    ]
    issues = report.issues + new_issues
    checked = replace(
        report,
        records=valid,
        issues=issues[:1000],
        invalid_rows=report.invalid_rows + len(mismatches),
        issues_truncated=report.issues_truncated or len(issues) > 1000,
    )
    return checked, {
        "profile": PROFILE_NAME,
        "profile_is_assumed_not_verified_for_source_website": True,
        "reference": PROFILE_REFERENCE,
        "mapping": {
            str(n): dict(zip(("colour", "size"), expected_labels(n), strict=True))
            for n in range(10)
        },
        "checked_rows": report.valid_rows,
        "mismatched_rows": len(mismatches),
        "issues": mismatches,
    }


def same_result(left: ResultRecord, right: ResultRecord) -> bool:
    return (left.number, left.colour, left.size) == (right.number, right.colour, right.size) and (
        left.timestamp_kind == "collection"
        or right.timestamp_kind == "collection"
        or left.timestamp == right.timestamp
    )


def audit_periods(records: list[ResultRecord]) -> dict:
    seen = {}
    duplicates = 0
    conflicts = []
    for record in records:
        if record.period_id in seen:
            if same_result(seen[record.period_id], record):
                duplicates += 1
            else:
                conflicts.append(record.period_id)
        else:
            seen[record.period_id] = record
    originals = {int(period): period for period in seen}
    numeric = sorted(originals)
    distances = [
        (left, right, period_distance(originals[left], originals[right]))
        for left, right in zip(numeric, numeric[1:], strict=False)
    ]
    gaps = [
        {"start": str(left + 1), "end": str(right - 1), "count": distance - 1}
        for left, right, distance in distances
        if distance is not None and distance > 1
    ]
    aliases = {}
    for period in seen:
        aliases.setdefault(int(period), []).append(period)
    return {
        "unique_period_ids": len(seen),
        "duplicate_rows_within_file": duplicates,
        "conflicting_rows_within_file": len(conflicts),
        "conflicting_period_ids": conflicts,
        "numeric_aliases": [ids for ids in aliases.values() if len(ids) > 1],
        "missing_periods": sum(g["count"] for g in gaps),
        "missing_ranges": gaps,
        "unquantified_boundaries": sum(distance is None for _, _, distance in distances),
        "gap_assumption": (
            "Consecutive counters within a date and series; date/series boundaries are unknown."
        ),
    }

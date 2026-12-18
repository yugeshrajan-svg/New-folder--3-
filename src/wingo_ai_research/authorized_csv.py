"""Manual intake for history whose origin and permission the operator has reviewed."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path

from .collection import normalized_page_url, sanitize_source_url
from .database import HistoryRepository
from .domain import HistoricalBatch, history_identifier
from .importers import _read_text, _unique_json_object, parse_authorized_csv
from .integration import source_identifier
from .service import ImportOutcome, ImportService, ValidationFailed
from .simulation import GAME as SIMULATION_GAME


def _manifest_timestamp(value: object) -> datetime:
    try:
        stamp = datetime.fromisoformat(value) if isinstance(value, str) else None
        if stamp is None or stamp.utcoffset() is None:
            raise ValueError
        return stamp.astimezone(UTC)
    except (ValueError, OverflowError) as exc:
        raise ValueError("Manifest collected_at must include an ISO 8601 timezone offset.") from exc


def import_authorized_csv(
    repository: HistoryRepository, csv_path: Path, manifest_path: Path
) -> ImportOutcome:
    """Import only a reviewed file and associate its byte digest with the receipt."""
    if csv_path.suffix.casefold() != ".csv":
        raise ValueError("The authorized import takes a local CSV file.")
    if repository.path.name.casefold().endswith(".simulation.sqlite3"):
        raise ValueError("Choose a separate history database for authorized CSV imports.")
    if repository.path.is_file() and repository.count_records():
        if repository.integration_status()["game_id"] in {None, SIMULATION_GAME}:
            raise ValueError("Choose an empty database or one paired to this authorized game.")

    manifest = json.loads(_read_text(manifest_path, 65_536), object_pairs_hook=_unique_json_object)
    if not isinstance(manifest, dict):
        raise ValueError("The provenance manifest must be a JSON object.")
    url = normalized_page_url(manifest.get("source_url"))
    source = sanitize_source_url(url)
    game = history_identifier(manifest.get("game_id"), "Game ID")
    if game.casefold() == SIMULATION_GAME.casefold():
        raise ValueError("The local simulator is not an authorized historical export source.")
    permission = manifest.get("authorization_reference")
    if (
        not isinstance(permission, str)
        or not permission.strip()
        or len(permission) > 1_000
        or "\x00" in permission
    ):
        raise ValueError(
            "Record the source's permission or export evidence in authorization_reference."
        )
    digest = manifest.get("sha256")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
        raise ValueError("Manifest sha256 must be the 64-digit SHA-256 of the CSV file.")
    digest = digest.lower()
    collected_at = _manifest_timestamp(manifest.get("collected_at"))
    timezone = manifest.get("timezone")
    if timezone is not None and (not isinstance(timezone, str) or not timezone.strip()):
        raise ValueError("Manifest timezone must be an IANA timezone name when provided.")
    report = parse_authorized_csv(
        csv_path,
        expected_sha256=digest,
        source_url=url,
        source_name=source,
        game_id=game,
        collected_at=collected_at,
        naive_timezone=timezone or "UTC",
    )
    if report.invalid_rows:
        raise ValidationFailed(report)
    if not report.records:
        raise ValueError("The authorized CSV contains no completed records.")
    if report.naive_timestamp_rows and not timezone:
        raise ValueError("Record the source timezone for timestamps that omit a UTC offset.")
    if any(record.timestamp_kind != "event" for record in report.records):
        raise ValueError("The authorized CSV needs the actual event timestamp for every row.")
    if any(record.timestamp > collected_at for record in report.records):
        raise ValueError("Event timestamps must be no later than the manifest collection time.")
    if repository.path.is_file():
        saved_game = repository.integration_status()["game_id"]
        if saved_game is not None and saved_game != game:
            raise ValueError("This database is paired with a different game ID.")

    return ImportService(repository).commit(
        report,
        source_name=f"{source} · {game} · {csv_path.name} · {permission.strip()}",
        historical_batch=HistoricalBatch(
            source_id=source_identifier("manual-csv", f"{game}\n{url}"),
            collected_at=collected_at,
            game_id=game,
            batch_id=f"csv-{digest}",
            payload_sha256=digest,
        ),
    )

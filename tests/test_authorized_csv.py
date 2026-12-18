import json
import sqlite3
from datetime import UTC, datetime
from hashlib import sha256

import pytest

from wingo_ai_research.authorized_csv import import_authorized_csv
from wingo_ai_research.database import HistoryRepository
from wingo_ai_research.simulation import simulation_database

FIRST = "0018446744073709551614"
LAST = "0018446744073709551616"
HEADER = "period_id,number,colour,size,timestamp,status\n"
ROWS = (
    f"{FIRST},0,Red+Violet,Small,2026-12-16T18:00:00+05:30,Completed\n"
    f"{LAST},9,Green,Big,2026-12-16T18:01:00+05:30,Completed\n"
)


def export(folder, name, rows):
    history = folder / f"{name}.csv"
    history.write_text(HEADER + rows, encoding="utf-8")
    manifest = folder / f"{name}.json"
    manifest.write_text(
        json.dumps(
            {
                "source_url": "https://example.test/export",
                "game_id": "WinGo_30S",
                "collected_at": "2026-12-16T18:10:00+05:30",
                "sha256": sha256(history.read_bytes()).hexdigest(),
                "authorization_reference": "Operator test fixture",
            }
        ),
        encoding="utf-8",
    )
    return history, manifest


def test_authorized_import_preserves_full_periods_source_and_receipts(tmp_path):
    repo = HistoryRepository(tmp_path / "recorded.sqlite3")
    file, manifest = export(tmp_path, "first", ROWS)
    outcome = import_authorized_csv(repo, file, manifest)
    assert outcome.insertion.inserted == 2
    assert import_authorized_csv(repo, file, manifest).replayed

    duplicate, proof = export(tmp_path, "repeat", ROWS.splitlines(keepends=True)[0])
    assert import_authorized_csv(repo, duplicate, proof).insertion.duplicates == 1
    assert repo.status().missing_periods == 1
    stored = repo.fetch_records()
    assert [row.period_id for row in stored] == [FIRST, LAST]
    assert (stored[0].number, stored[0].colour, stored[0].size) == (0, "red+violet", "small")
    assert stored[0].timestamp == datetime(2026, 12, 16, 12, 30, tzinfo=UTC)
    assert stored[0].collection_timestamp == datetime(2026, 12, 16, 12, 40, tzinfo=UTC)
    assert stored[0].data_source == "https://example.test/export"
    assert repo.integration_status(FIRST)["latest_origin"]["game_id"] == "WinGo_30S"
    with sqlite3.connect(repo.path) as db:
        assert db.execute(
            "SELECT payload_sha256 FROM history_receipts ORDER BY import_run_id LIMIT 1"
        ).fetchone() == (sha256(file.read_bytes()).hexdigest(),)


def test_authorized_import_rejects_tampering_and_simulator_destination(tmp_path):
    repo = HistoryRepository(tmp_path / "recorded.sqlite3")
    file, manifest = export(tmp_path, "first", ROWS)
    simulator = HistoryRepository(simulation_database(repo.path))
    with pytest.raises(ValueError, match="separate history database"):
        import_authorized_csv(simulator, file, manifest)
    assert not simulator.path.exists()

    file.write_text(HEADER + ROWS.replace(",9,", ",7,"), encoding="utf-8")
    with pytest.raises(ValueError, match="SHA-256"):
        import_authorized_csv(repo, file, manifest)
    assert not repo.path.exists()

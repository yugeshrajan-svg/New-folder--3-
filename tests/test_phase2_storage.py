import csv
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest

from wingo_ai_research.backup import BackupError, BackupManager
from wingo_ai_research.database import SCHEMA_VERSION, HistoryRepository
from wingo_ai_research.domain import ResultRecord
from wingo_ai_research.export import export_csv


def result(period="001", number=2, **metadata):
    return ResultRecord(
        period, number, "red", "small", datetime(2026, 1, 1, tzinfo=UTC), **metadata
    )


@pytest.fixture
def repository(tmp_path):
    repo = HistoryRepository(tmp_path / "history.sqlite3")
    repo.initialize()
    return repo


def create_phase1(path):
    connection = sqlite3.connect(path)
    try:
        with connection:
            connection.execute(
                "CREATE TABLE results (period_id TEXT PRIMARY KEY, number INTEGER, colour TEXT, "
                "size TEXT, timestamp TEXT, imported_at TEXT, source_name TEXT)"
            )
            connection.execute(
                "INSERT INTO results VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    "0001",
                    2,
                    "red",
                    "small",
                    "2026-01-01T00:00:00.000000+00:00",
                    "2026-01-02T00:00:00.000000+00:00",
                    "original.csv",
                ),
            )
            connection.execute("PRAGMA user_version = 1")
    finally:
        connection.close()


def test_phase1_migration_keeps_data_and_creates_restorable_protected_backup(tmp_path):
    path = tmp_path / "existing.sqlite3"
    create_phase1(path)
    repository = HistoryRepository(path)
    repository.initialize()
    assert repository.status().schema_version == SCHEMA_VERSION
    stored = repository.fetch_records()[0]
    assert stored.period_id == "0001"
    assert stored.data_source == "original.csv"
    assert stored.collection_timestamp == datetime(2026, 1, 2, tzinfo=UTC)
    assert stored.timestamp_kind == "event"
    backups = list((tmp_path / "backups").glob("*pre-migration*.sqlite3"))
    assert len(backups) == 1
    connection = sqlite3.connect(backups[0])
    try:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 1
        assert connection.execute("SELECT period_id FROM results").fetchall() == [("0001",)]
    finally:
        connection.close()
    repository.initialize()
    assert list((tmp_path / "backups").glob("*pre-migration*.sqlite3")) == backups


def test_failed_pre_migration_backup_leaves_version1_unchanged(tmp_path, monkeypatch):
    path = tmp_path / "existing.sqlite3"
    create_phase1(path)

    def failure(*_args, **_kwargs):
        raise BackupError("injected backup failure")

    monkeypatch.setattr(BackupManager, "create_backup", failure)
    with pytest.raises(BackupError, match="injected"):
        HistoryRepository(path).initialize()
    connection = sqlite3.connect(path)
    try:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM results").fetchone()[0] == 1
        assert (
            connection.execute("SELECT name FROM sqlite_master WHERE name='import_runs'").fetchone()
            is None
        )
    finally:
        connection.close()


def test_collection_metadata_survives_restart_and_does_not_change_equality(repository):
    collected = datetime(2026, 3, 1, 5, 30, tzinfo=UTC)
    repository.import_records([result(collection_timestamp=collected, data_source="source.json")])
    stored = HistoryRepository(repository.path).fetch_records()[0]
    assert stored == result()
    assert stored.collection_timestamp == collected
    assert stored.data_source == "source.json"
    assert stored.timestamp_kind == "event"


def test_batch_source_and_collection_timestamp_default_are_persisted(repository):
    before = datetime.now(UTC)
    repository.import_records([result()], source_name="history.csv")
    stored = repository.fetch_records()[0]
    assert before <= stored.collection_timestamp <= datetime.now(UTC)
    assert stored.data_source == "history.csv"


def test_repeated_collection_timestamps_are_duplicates_but_conflicting_payload_is_audited(
    repository,
):
    first = result(timestamp_kind="collection", data_source="chrome:authorized.example")
    later = ResultRecord(
        "001",
        2,
        "red",
        "small",
        first.timestamp + timedelta(hours=1),
        timestamp_kind="collection",
        data_source="capture.png",
    )
    report = repository.import_records([first, later, result(number=7)])
    assert (report.inserted, report.duplicates, report.conflicts) == (1, 1, 1)
    assert repository.fetch_records()[0].number == 2
    connection = sqlite3.connect(repository.path)
    try:
        existing, incoming = connection.execute(
            "SELECT existing_record, incoming_record FROM conflict_records"
        ).fetchone()
    finally:
        connection.close()
    assert json.loads(existing)["number"] == 2
    assert json.loads(incoming)["number"] == 7
    assert json.loads(incoming)["collection_timestamp"] is not None
    metrics = repository.metrics()
    assert (
        metrics.import_runs,
        metrics.new_records,
        metrics.duplicates_rejected,
        metrics.conflicting_records,
    ) == (1, 1, 1, 1)


def test_known_event_timestamp_disagreements_remain_conflicts(repository):
    changed_time = ResultRecord("001", 2, "red", "small", datetime(2026, 1, 2, tzinfo=UTC))
    report = repository.import_records([result(), changed_time])
    assert report.conflicts == 1
    assert report.duplicates == 0


def test_conflict_review_returns_recent_persisted_details_with_validated_limit(repository):
    repository.import_records([result(), result(number=7)], source_name="first.json")
    repository.import_records([result(number=8)], source_name="second.json")
    conflicts = HistoryRepository(repository.path).fetch_conflicts(limit=1)
    assert len(conflicts) == 1
    assert conflicts[0]["period_id"] == "001"
    assert conflicts[0]["source_name"] == "second.json"
    assert datetime.fromisoformat(conflicts[0]["detected_at"]).utcoffset() == timedelta(0)
    assert json.loads(conflicts[0]["incoming_json"])["number"] == 8
    assert json.loads(conflicts[0]["existing_json"])["number"] == 2
    assert len(repository.fetch_conflicts()) == 2
    assert repository.fetch_conflicts(0) == []
    for invalid_limit in (-1, True, "10", 10_001):
        with pytest.raises(ValueError, match="Conflict limit"):
            repository.fetch_conflicts(invalid_limit)


def test_import_failure_rolls_back_results_provenance_and_audit(repository):
    connection = sqlite3.connect(repository.path)
    try:
        with connection:
            connection.execute(
                "CREATE TRIGGER fail_second BEFORE INSERT ON results WHEN NEW.period_id='002' "
                "BEGIN SELECT RAISE(ABORT, 'injected error'); END"
            )
    finally:
        connection.close()
    with pytest.raises(sqlite3.IntegrityError, match="injected"):
        repository.import_records([result(), result("002")])
    assert repository.count_records() == 0
    assert repository.metrics().import_runs == 0
    connection = sqlite3.connect(repository.path)
    try:
        assert connection.execute("SELECT COUNT(*) FROM result_provenance").fetchone()[0] == 0
    finally:
        connection.close()


def test_status_latest_completed_period_preserves_numeric_order(repository):
    repository.import_records([result("9"), result("00010"), result("2")])
    assert repository.status().latest_completed_period == "00010"


def test_backup_is_valid_restorable_and_includes_uncheckpointed_wal(repository):
    connection = sqlite3.connect(repository.path)
    try:
        assert connection.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        repository.import_records([result(), result("002")])
        backup = BackupManager(repository).create_backup()
        restored = HistoryRepository(backup)
        assert restored.count_records() == 2
        assert restored.fetch_records()[0].period_id == "001"
        assert restored.metrics().new_records == 2
    finally:
        connection.close()


def test_backup_daily_policy_retention_and_migration_protection(repository):
    manager = BackupManager(repository, keep=2)
    migration = manager.create_backup(reason="pre-migration")
    unrelated = manager.directory / "unrelated.sqlite3"
    unrelated.write_bytes(b"keep me")
    assert manager.ensure_backup() is None
    paths = [manager.create_backup(reason="pre-import") for _ in range(4)]
    assert migration.is_file()
    assert not paths[0].exists()
    assert paths[-1].exists() and paths[-2].exists()
    assert unrelated.read_bytes() == b"keep me"
    assert len(list(manager.directory.glob(f"{manager.prefix}*.sqlite3"))) == 3


def test_concurrent_backups_publish_unique_valid_files(repository):
    repository.import_records([result()])
    manager = BackupManager(repository, keep=10)
    with ThreadPoolExecutor(max_workers=4) as executor:
        paths = list(executor.map(lambda _: manager.create_backup(), range(4)))
    assert len(set(paths)) == 4
    assert all(HistoryRepository(path).count_records() == 1 for path in paths)


def test_backup_failure_does_not_publish_partial_file_or_damage_previous(repository, monkeypatch):
    manager = BackupManager(repository)
    previous = manager.create_backup()

    def fail_replace(*_args):
        raise OSError("injected rename failure")

    monkeypatch.setattr("wingo_ai_research.backup.os.replace", fail_replace)
    with pytest.raises(BackupError, match="rename failure"):
        manager.create_backup()
    assert manager.latest_backup() == previous
    assert not list(manager.directory.glob("*.tmp"))
    assert repository.count_records() == 0


def test_absent_database_does_not_create_empty_backups(tmp_path):
    manager = BackupManager(HistoryRepository(tmp_path / "absent.sqlite3"))
    assert manager.ensure_backup() is None
    assert not manager.directory.exists()
    with pytest.raises(BackupError, match="does not exist"):
        manager.create_backup()


def test_csv_export_preserves_metadata_and_text_ids(repository, tmp_path):
    collected = datetime(2026, 3, 1, tzinfo=UTC)
    repository.import_records(
        [
            result(
                "000000000000000000000123",
                collection_timestamp=collected,
                data_source="authorized.json",
                timestamp_kind="collection",
            ),
        ]
    )
    output = tmp_path / "export.csv"
    report = export_csv(repository, output)
    assert report.path == output
    assert report.records == 1
    with output.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert rows[0]["period_id"] == "000000000000000000000123"
    assert rows[0]["collection_timestamp"] == collected.isoformat(timespec="microseconds")
    assert rows[0]["data_source"] == "authorized.json"
    assert rows[0]["timestamp_kind"] == "collection"


@pytest.mark.parametrize("source", ["=2+2", "+formula", "-formula", "@formula", " \t=2+2"])
def test_csv_export_neutralizes_formula_like_provenance(repository, tmp_path, source):
    repository.import_records([result(data_source=source)])
    output = tmp_path / "safe.csv"
    export_csv(repository, output)
    with output.open(encoding="utf-8", newline="") as handle:
        assert next(csv.DictReader(handle))["data_source"] == "'" + source


def test_failed_export_preserves_existing_destination(repository, tmp_path, monkeypatch):
    destination = tmp_path / "existing.csv"
    destination.write_text("keep this complete export", encoding="utf-8")

    def fail_replace(*_args):
        raise OSError("injected export rename failure")

    monkeypatch.setattr("wingo_ai_research.export.os.replace", fail_replace)
    with pytest.raises(OSError, match="rename failure"):
        export_csv(repository, destination)
    assert destination.read_text(encoding="utf-8") == "keep this complete export"
    assert not list(tmp_path.glob(".wingo-export-*"))


def test_export_refuses_to_replace_live_database(repository):
    with pytest.raises(ValueError, match="overwrite"):
        export_csv(repository, repository.path)
    assert repository.count_records() == 0


def test_export_refuses_to_replace_database_backup_with_any_extension(repository, tmp_path):
    backup = BackupManager(repository).create_backup()
    misleading_name = tmp_path / "looks-like-csv.csv"
    misleading_name.write_bytes(backup.read_bytes())
    original = misleading_name.read_bytes()
    with pytest.raises(ValueError, match="backup"):
        export_csv(repository, misleading_name)
    assert misleading_name.read_bytes() == original


@pytest.mark.parametrize(
    "metadata",
    [
        {"collection_timestamp": datetime(2026, 1, 1)},
        {"collection_timestamp": "yesterday"},
        {"data_source": None},
        {"data_source": "a" * 4097},
        {"data_source": "nul\x00source"},
        {"timestamp_kind": "unknown"},
        {"timestamp_kind": []},
    ],
)
def test_invalid_provenance_rejected_at_domain_boundary(metadata):
    with pytest.raises(ValueError):
        result(**metadata)

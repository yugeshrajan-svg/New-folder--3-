"""End-to-end local collection/import, provenance, and backup integration."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from wingo_ai_research.backup import BackupError
from wingo_ai_research.csv_import import CSVImportError
from wingo_ai_research.database import HistoryRepository
from wingo_ai_research.export import export_csv
from wingo_ai_research.service import ImportService, ValidationFailed


def make_service(tmp_path, name="research.sqlite3"):
    return ImportService(HistoryRepository(tmp_path / name))


def write_json(tmp_path, name, rows):
    path = tmp_path / name
    path.write_text(json.dumps({"results": rows}), encoding="utf-8")
    return path


def historical_row(period="0001", **overrides):
    return {"period": period, "number": 2, "color": "red", "big_small": "small", **overrides}


def test_four_column_history_dataset_imports_permanently_and_reimport_is_idempotent(tmp_path):
    dataset = tmp_path / "wingo_history.csv"
    dataset.write_text(
        "Period,Number,Colour,Big/Small\n"
        "0001,2,red,small\n0002,5,green+violet,big\n0004,1,green,small\n"
        "0004,1,green,small\n",
        encoding="utf-8",
    )
    service = make_service(tmp_path)
    first = service.import_data(dataset)
    assert (first.insertion.inserted, first.insertion.duplicates, first.insertion.conflicts) == (
        3,
        1,
        0,
    )
    restarted = HistoryRepository(service.repository.path)
    assert restarted.count_records() == 3
    assert restarted.status().missing_periods == 1
    assert restarted.status().latest_completed_period == "0004"
    assert all(record.timestamp_kind == "collection" for record in restarted.fetch_records())
    assert all(record.data_source == "wingo_history.csv" for record in restarted.fetch_records())
    second = make_service(tmp_path).import_data(dataset)
    assert (second.insertion.inserted, second.insertion.duplicates, second.insertion.conflicts) == (
        0,
        4,
        0,
    )
    assert restarted.count_records() == 3


def test_json_export_reimport_preserves_collection_metadata_and_period_identity(tmp_path):
    dataset = write_json(
        tmp_path,
        "authorized.json",
        [
            historical_row(
                "00012345678901234567890123456789",
                collection_timestamp="2026-12-16T08:00:00+05:30",
                data_source="https://example.test/history",
            )
        ],
    )
    source_service = make_service(tmp_path, "source.sqlite3")
    assert source_service.import_data(dataset).insertion.inserted == 1
    original = source_service.repository.fetch_records()[0]
    exported = tmp_path / "historical_export.csv"
    assert export_csv(source_service.repository, exported).records == 1
    imported_service = make_service(tmp_path, "roundtrip.sqlite3")
    assert imported_service.import_data(exported).insertion.inserted == 1
    roundtrip = imported_service.repository.fetch_records()[0]
    assert roundtrip.period_id == original.period_id
    assert roundtrip.timestamp == original.timestamp
    assert roundtrip.collection_timestamp == original.collection_timestamp
    assert roundtrip.data_source == original.data_source
    assert roundtrip.timestamp_kind == original.timestamp_kind == "collection"
    repeated = imported_service.import_data(exported)
    assert repeated.insertion.duplicates == 1
    assert repeated.insertion.inserted == repeated.insertion.conflicts == 0


def test_invalid_generic_rows_and_structural_errors_do_not_create_database(tmp_path):
    service = make_service(tmp_path)
    bad_data = write_json(tmp_path, "invalid.json", [historical_row(number=99)])
    with pytest.raises(ValidationFailed) as caught:
        service.import_data(bad_data)
    assert caught.value.report.invalid_rows == 1
    assert not service.repository.path.exists()
    malformed = tmp_path / "malformed.csv"
    malformed.write_text("period,number,size\n001,2,small\n", encoding="utf-8")
    with pytest.raises(CSVImportError, match="required columns"):
        service.import_data(malformed)
    assert not service.repository.path.exists()
    assert not (tmp_path / "backups").exists()


def test_generic_partial_import_is_explicit_and_only_valid_rows_are_persisted(tmp_path):
    service = make_service(tmp_path)
    path = write_json(
        tmp_path, "mixed.json", [historical_row("0001"), historical_row("0002", number=99)]
    )
    with pytest.raises(ValidationFailed):
        service.import_data(path)
    assert not service.repository.path.exists()
    outcome = service.import_data(path, allow_partial=True)
    assert outcome.insertion.inserted == 1
    assert outcome.validation.invalid_rows == 1
    assert [record.period_id for record in service.repository.fetch_records()] == ["0001"]


def test_backup_failure_prevents_new_write_and_preserves_existing_history(tmp_path, monkeypatch):
    service = make_service(tmp_path)
    first_path = write_json(tmp_path, "first.json", [historical_row("0001")])
    assert service.import_data(first_path).insertion.inserted == 1
    prior_record = service.repository.fetch_records()[0]
    prior_metrics = service.repository.metrics()
    second_path = write_json(tmp_path, "second.json", [historical_row("0002")])

    def failed_backup(**_kwargs):
        raise BackupError("injected backup disk failure")

    monkeypatch.setattr(service.backups, "ensure_backup", failed_backup)
    with pytest.raises(BackupError, match="backup disk failure"):
        service.import_data(second_path)
    persisted = HistoryRepository(service.repository.path)
    assert persisted.count_records() == 1
    assert persisted.fetch_records()[0] == prior_record
    assert persisted.metrics() == prior_metrics


def test_preimport_backup_contains_prior_committed_state(tmp_path):
    service = make_service(tmp_path)
    first_path = write_json(tmp_path, "first.json", [historical_row("0001")])
    second_path = write_json(tmp_path, "second.json", [historical_row("0002")])
    service.import_data(first_path)
    service.import_data(second_path)
    preimport_backups = list(service.backups.directory.glob("*__pre-import__*.sqlite3"))
    assert len(preimport_backups) == 1
    snapshot = HistoryRepository(preimport_backups[0])
    assert [record.period_id for record in snapshot.fetch_records()] == ["0001"]
    assert service.repository.count_records() == 2
    assert service.repository.metrics().import_runs == 2
    latest = service.backups.latest_backup()
    assert latest is not None
    assert HistoryRepository(latest).count_records() == 2


def test_postimport_backup_failure_is_reported_after_durable_success(tmp_path, monkeypatch):
    service = make_service(tmp_path)
    path = write_json(tmp_path, "first.json", [historical_row("0001")])

    def failed_postimport_backup(**kwargs):
        assert kwargs["reason"] == "post-import"
        raise BackupError("injected post-import backup failure")

    monkeypatch.setattr(service.backups, "ensure_backup", failed_postimport_backup)
    outcome = service.import_data(path)
    assert outcome.insertion.inserted == 1
    assert outcome.backup_path is None
    assert "Import saved" in outcome.backup_warning
    assert "post-import backup failure" in outcome.backup_warning
    assert HistoryRepository(service.repository.path).count_records() == 1


def test_repeated_displayed_rows_are_duplicates_even_when_collection_time_changes(tmp_path):
    service = make_service(tmp_path)
    first_time = datetime(2026, 12, 16, 8, tzinfo=UTC)
    first = service.collect_rows(
        [historical_row("0001", completed=True)],
        source_name="https://example.test/history",
        collection_timestamp=first_time,
    )
    repeated = service.collect_rows(
        [historical_row("0001", completed=True)],
        source_name="https://example.test/history",
        collection_timestamp=first_time + timedelta(minutes=1),
    )
    assert first.insertion.inserted == 1
    assert repeated.insertion.duplicates == 1
    assert repeated.insertion.conflicts == 0
    stored = HistoryRepository(service.repository.path).fetch_records()[0]
    assert stored.collection_timestamp == first_time
    assert stored.data_source == "https://example.test/history"
    assert stored.timestamp_kind == "collection"

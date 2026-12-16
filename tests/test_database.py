from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from threading import Barrier

import pytest

from wingo_ai_research.database import (
    SCHEMA_VERSION,
    DatabaseError,
    HistoryRepository,
    MissingPeriodRange,
)
from wingo_ai_research.domain import ResultRecord


def record(period: str = "100", number: int = 2, **kwargs) -> ResultRecord:
    values = {
        "period_id": period,
        "number": number,
        "colour": "red",
        "size": "small",
        "timestamp": datetime(2026, 1, 1, tzinfo=UTC),
    }
    values.update(kwargs)
    return ResultRecord(**values)


@pytest.fixture
def repository(tmp_path):
    repository = HistoryRepository(tmp_path / "nested" / "history.sqlite3")
    repository.initialize()
    return repository


def test_constructor_has_no_filesystem_side_effect(tmp_path):
    path = tmp_path / "nested" / "history.sqlite3"
    repository = HistoryRepository(path)
    assert not path.parent.exists()
    with pytest.raises(DatabaseError, match="initialize"):
        repository.count_records()
    assert not path.exists()


def test_initialize_is_idempotent_and_persistent(repository):
    repository.import_records([record()], "history.csv")
    repository.initialize()
    reopened = HistoryRepository(repository.path)
    reopened.initialize()
    assert reopened.count_records() == 1
    assert reopened.fetch_records() == [record()]
    status = reopened.status()
    assert status.records == 1
    assert status.schema_version == SCHEMA_VERSION
    assert status.first_period == status.last_period == "100"
    assert status.missing_periods == 0


def test_simultaneous_initializers_share_one_schema(tmp_path):
    path = tmp_path / "shared.sqlite3"
    barrier = Barrier(6)

    def initialize(_):
        barrier.wait(timeout=10)
        repository = HistoryRepository(path)
        repository.initialize()
        return repository.count_records()

    with ThreadPoolExecutor(max_workers=6) as executor:
        assert list(executor.map(initialize, range(6))) == [0] * 6
    repository = HistoryRepository(path)
    assert repository.import_records([record()]).inserted == 1


def test_database_removed_during_open_is_not_recreated(repository, monkeypatch):
    repository.path.unlink()
    # Simulate removal immediately after the file-existence check.
    original = Path.is_file
    monkeypatch.setattr(Path, "is_file", lambda path: path == repository.path or original(path))
    with pytest.raises(DatabaseError, match="Cannot open"):
        repository.count_records()
    assert not repository.path.exists()


def test_spaces_and_hash_in_database_path_are_escaped(tmp_path):
    repository = HistoryRepository(tmp_path / "My data #1" / "history #2.sqlite3")
    repository.initialize()
    repository.import_records([record()])
    assert repository.fetch_records() == [record()]


def test_exact_duplicates_conflicts_and_metadata(repository):
    result = repository.import_records(
        [record(), record(), record(number=7), record("101")], "my export.csv"
    )
    assert (result.inserted, result.duplicates, result.conflicts) == (2, 1, 1)
    assert result.processed == 4
    repeated = repository.import_records([record()], "renamed.csv")
    assert repeated.duplicates == 1
    assert repository.fetch_records()[0].number == 2
    with sqlite3.connect(repository.path) as connection:
        source, imported = connection.execute(
            "SELECT source_name, imported_at FROM results WHERE period_id='100'"
        ).fetchone()
    assert source == "my export.csv"
    assert datetime.fromisoformat(imported).utcoffset() == timedelta(0)


def test_numeric_order_does_not_overflow_sqlite_integer(repository):
    periods = ["10", "2", "0002", "9", "20261216000000000002", "20261216000000000001"]
    repository.import_records(record(period) for period in periods)
    assert [value.period_id for value in repository.fetch_records()] == [
        "2",
        "0002",
        "9",
        "10",
        "20261216000000000001",
        "20261216000000000002",
    ]
    assert len(repository.fetch_records(limit=2)) == 2
    assert repository.fetch_records(limit=0) == []


@pytest.mark.parametrize("limit", [-1, 1.2, True, "2"])
def test_invalid_limits_are_rejected(repository, limit):
    with pytest.raises(ValueError, match="Limit"):
        repository.fetch_records(limit=limit)


def test_missing_periods_are_compact_and_report_aliases(repository):
    periods = ["001", "1", "3", "100000000000000000000"]
    repository.import_records(record(period) for period in periods)
    missing = repository.detect_missing_periods()
    assert missing.ranges == (
        MissingPeriodRange(2, 2),
        MissingPeriodRange(4, 99999999999999999999),
    )
    assert missing.total_missing == 99999999999999999997
    assert missing.ranges[0].count == 1
    assert missing.ambiguous_numeric_ids == (("1", "001"),)
    assert repository.status().ambiguous_numeric_ids == (("1", "001"),)


def test_empty_and_contiguous_histories_have_no_gaps(repository):
    assert repository.detect_missing_periods().ranges == ()
    assert repository.status().first_period is None
    repository.import_records(record(period) for period in ["0", "000", "1", "2"])
    assert repository.detect_missing_periods().total_missing == 0


def test_equal_instants_with_different_timezones_are_duplicates(repository):
    india = timezone(timedelta(hours=5, minutes=30))
    local = record(timestamp=datetime(2026, 1, 1, 5, 30, tzinfo=india))
    result = repository.import_records([record(), local])
    assert result.inserted == 1
    assert result.duplicates == 1
    assert repository.fetch_records()[0].timestamp.tzinfo == UTC


def test_entire_batch_is_validated_before_inserting(repository):
    invalid = record("102")
    object.__setattr__(invalid, "number", 42)
    with pytest.raises(ValueError, match="Number"):
        repository.import_records([record("101"), invalid])
    assert repository.count_records() == 0


def test_iterable_exception_does_not_insert_partial_batch(repository):
    def broken_rows():
        yield record()
        raise RuntimeError("CSV reader failed")

    with pytest.raises(RuntimeError, match="CSV reader failed"):
        repository.import_records(broken_rows())
    assert repository.count_records() == 0


def test_records_and_source_name_types_are_validated(repository):
    with pytest.raises(ValueError, match="ResultRecord"):
        repository.import_records([{"period_id": "100"}])
    with pytest.raises(ValueError, match="Source name"):
        repository.import_records([], source_name=None)


def test_unknown_schema_is_not_downgraded(tmp_path):
    path = tmp_path / "future.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute("PRAGMA user_version=99")
    with pytest.raises(DatabaseError, match="99"):
        HistoryRepository(path).initialize()
    with sqlite3.connect(path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 99


def test_unknown_unversioned_results_table_is_not_adopted(tmp_path):
    path = tmp_path / "unknown.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE results (unexpected TEXT)")
    with pytest.raises(DatabaseError, match="Unversioned"):
        HistoryRepository(path).initialize()
    with sqlite3.connect(path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 0


def test_unrelated_database_is_preserved(tmp_path):
    path = tmp_path / "unrelated.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE notes (body TEXT)")
        connection.execute("INSERT INTO notes VALUES ('keep me')")
    with pytest.raises(DatabaseError, match="existing tables"):
        HistoryRepository(path).initialize()
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT body FROM notes").fetchall() == [("keep me",)]
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 0


def test_non_sqlite_file_has_friendly_error_and_is_preserved(tmp_path):
    path = tmp_path / "not-a-database.sqlite3"
    contents = b"This is not a SQLite database. " * 10
    path.write_bytes(contents)
    with pytest.raises(DatabaseError, match="SQLite"):
        HistoryRepository(path).initialize()
    assert path.read_bytes() == contents


def test_malformed_schema_has_friendly_error(repository):
    with sqlite3.connect(repository.path) as connection:
        connection.execute("DROP TABLE results")
    with pytest.raises(DatabaseError, match="results table"):
        repository.initialize()
    with pytest.raises(DatabaseError, match="results table"):
        repository.count_records()


def test_schema_constraints_defend_raw_sql(repository):
    with sqlite3.connect(repository.path) as connection:
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO results VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("x", 2, "red", "small", "bad", "bad", "source"),
            )
    assert repository.count_records() == 0


@pytest.mark.parametrize(
    "overrides",
    [
        {"period_id": ""},
        {"period_id": "12x"},
        {"period_id": "\u0661\u0662"},
        {"period_id": "1" * 65},
        {"period_id": 100},
        {"number": True},
        {"number": 2.0},
        {"number": -1},
        {"number": 10},
        {"colour": "purple"},
        {"colour": "red+green"},
        {"size": "large"},
        {"timestamp": datetime(2026, 1, 1)},
        {"timestamp": "2026-01-01T00:00:00Z"},
    ],
)
def test_domain_rejects_noncanonical_invalid_fields(overrides):
    with pytest.raises(ValueError):
        record(**overrides)


def test_domain_preserves_period_identity_and_does_not_assume_label_rules():
    value = record(" 0000123 ", 9, colour="red+violet", size="small")
    assert value.period_id == "0000123"
    assert value.number == 9
    assert value.size == "small"
    assert len(record("1" * 64).period_id) == 64

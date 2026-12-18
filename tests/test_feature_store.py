import sqlite3
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pytest
from pattern_helpers import history

from wingo_ai_research.database import DatabaseError, HistoryRepository
from wingo_ai_research.domain import ResultRecord
from wingo_ai_research.export import export_csv
from wingo_ai_research.feature_engine import CATALOGUE, CONTEXT_LEVELS, compute_features
from wingo_ai_research.feature_store import FeatureStore, FeatureStoreError, store_path
from wingo_ai_research.features import walk_forward_folds
from wingo_ai_research.research_sequence import build_sequence
from wingo_ai_research.service import ImportService

NUMBERS = np.random.default_rng(8).integers(0, 10, 60).tolist()


@pytest.fixture
def repository(tmp_path):
    repository = HistoryRepository(tmp_path / "history.sqlite3")
    repository.initialize()
    return repository


def add(repository, numbers, periods=None, source="history.csv"):
    return repository.import_records(
        history(numbers, periods=periods, source=source), source_name=source
    )


def assert_matches_full_calculation(repository):
    """Stored rows must equal a calculation from nothing, segment by segment."""
    store = FeatureStore(repository)
    sequence = build_sequence(repository.fetch_records(), order="period")
    stored = store.rows()
    assert len(stored) == len(sequence.records)
    for segment in sequence.segments:
        expected = compute_features(segment)
        for row, values in zip(segment, expected, strict=True):
            np.testing.assert_array_equal(stored[row.period_id], values)


def test_new_records_add_only_new_rows(repository):
    add(repository, NUMBERS[:30])
    first = FeatureStore(repository).update()
    assert (first.status, first.new_rows, first.recalculated_rows) == ("updated", 30, 0)
    assert first.feature_count == len(CATALOGUE) == 618

    add(repository, NUMBERS)  # the first 30 are already stored
    second = FeatureStore(repository).update()
    assert (second.new_rows, second.recalculated_rows, second.unchanged_rows) == (30, 0, 30)
    assert_matches_full_calculation(repository)


def test_nothing_new_changes_nothing(repository):
    add(repository, NUMBERS)
    store = FeatureStore(repository)
    store.update()
    before = store.path.read_bytes()
    result = store.update(log_unchanged=False)
    assert (result.status, result.new_rows, result.unchanged_rows) == ("unchanged", 0, 60)
    assert store.path.read_bytes() == before
    assert len(store.log()) == 1
    assert store.update().status == "unchanged"
    assert [entry["status"] for entry in store.log()] == ["unchanged", "updated"]


def test_missing_periods_restart_the_history(repository):
    periods = [*range(1, 21), *range(25, 45)]
    add(repository, NUMBERS[:40], periods)
    result = FeatureStore(repository).update()
    # Two runs of 20: each gives 15, 10 and 0 rows with 5, 10 and 20 past results.
    assert result.training_rows == {5: 30, 10: 20, 20: 0, 50: 0, 100: 0, 500: 0}
    assert np.isnan(FeatureStore(repository).rows()["25"]).all()


def test_late_record_that_fills_a_gap_recalculates_what_follows(repository):
    periods = [*range(1, 21), *range(22, 42)]
    add(repository, NUMBERS[:40], periods)
    store = FeatureStore(repository)
    store.update()
    before = store.rows()
    add(repository, [7], [21])
    result = store.update()
    assert (result.new_rows, result.recalculated_rows, result.unchanged_rows) == (1, 20, 20)
    assert_matches_full_calculation(repository)
    after = store.rows()
    np.testing.assert_array_equal(before["20"], after["20"])
    assert result.training_rows[20] == 21


def test_source_change_is_a_boundary(repository):
    add(repository, NUMBERS[:20], range(1, 21), "a.csv")
    add(repository, NUMBERS[20:40], range(21, 41), "b.csv")
    assert FeatureStore(repository).update().training_rows[20] == 0
    assert_matches_full_calculation(repository)


def test_outcome_of_a_round_is_not_in_its_own_row(tmp_path):
    rows = []
    for name, last in (("a", 1), ("b", 8)):
        repository = HistoryRepository(tmp_path / name / "history.sqlite3")
        repository.initialize()
        add(repository, [*NUMBERS[:20], last])
        store = FeatureStore(repository)
        store.update()
        rows.append(store.rows()["21"])
    np.testing.assert_array_equal(*rows)


def test_rows_for_records_no_longer_stored_are_removed(repository):
    add(repository, NUMBERS)
    store = FeatureStore(repository)
    store.update()
    with sqlite3.connect(repository.path) as connection:
        connection.execute("DELETE FROM result_provenance WHERE CAST(period_id AS INTEGER) > 50")
        connection.execute("DELETE FROM results WHERE CAST(period_id AS INTEGER) > 50")
    connection.close()
    result = store.update()
    assert (result.removed_rows, result.unchanged_rows) == (10, 50)
    assert_matches_full_calculation(repository)


def test_new_feature_list_rebuilds_every_row(repository, monkeypatch):
    add(repository, NUMBERS)
    store = FeatureStore(repository)
    store.update()
    monkeypatch.setattr("wingo_ai_research.feature_store.CATALOGUE_VERSION", "next")
    with pytest.raises(FeatureStoreError, match="Refresh"):
        store.training_set(5)
    result = store.update()
    assert (result.recalculated_rows, result.unchanged_rows) == (60, 0)
    assert "feature list changed" in result.message.lower()


def test_distributions_follow_the_history(repository):
    add(repository, [0, 5, 2, 2])
    store = FeatureStore(repository)
    store.update()
    counts = store.log()[0]["distributions"]
    assert counts["records"] == 4
    assert counts["number"]["2"] == 2
    assert counts["exact_colour"] == {
        "red": 2,
        "green": 0,
        "violet": 0,
        "red+violet": 1,
        "green+violet": 1,
    }
    # 0 counts as red and violet; 5 counts as green and violet.
    assert counts["colour_membership"] == {"red": 3, "green": 1, "violet": 2}
    assert counts["size"] == {"small": 3, "big": 1}
    add(repository, [0, 5, 2, 2, 9])
    store.update()
    assert store.log()[0]["distributions"]["number"]["9"] == 1


def test_training_set_has_no_blanks_and_matches_outcomes(repository):
    periods = [*range(1, 31), *range(40, 70)]
    add(repository, NUMBERS, periods)
    store = FeatureStore(repository)
    store.update()
    stored = {row.period_id: row for row in repository.fetch_records()}
    for level, rows, features in ((5, 50, 123), (10, 40, 229), (20, 20, 305)):
        prepared = store.training_set(level)
        assert prepared.values.shape == (rows, features)
        assert not np.isnan(prepared.values).any()
        assert all(feature.context <= level for feature in prepared.features)
        for record, values in zip(prepared.records, prepared.values, strict=True):
            assert record == stored[record.period_id]
            previous = stored[str(int(record.period_id) - 1)]
            assert values[0] == previous.number
    assert store.training_set(50).values.shape == (0, 381)
    with pytest.raises(ValueError, match="context level"):
        store.training_set(7)


def test_training_set_works_with_phase2_folds(repository):
    add(repository, NUMBERS)
    store = FeatureStore(repository)
    store.update()
    dataset = store.training_set(10).as_dataset()
    assert len(dataset.rows) == 50
    assert dataset.excluded_warmup_rows == 10
    assert dataset.rows[0].features["lag_1_exact_colour"] in {
        "red",
        "green",
        "red+violet",
        "green+violet",
    }
    assert not any("target" in name for name in dataset.feature_names)
    for fold in walk_forward_folds(dataset, min_train_size=20, test_size=5):
        train = [int(dataset.rows[i].target_period_id) for i in fold.train_indices]
        test = [int(dataset.rows[i].target_period_id) for i in fold.test_indices]
        assert max(train) < min(test)


def test_training_set_refuses_out_of_date_features(repository):
    store = FeatureStore(repository)
    add(repository, NUMBERS[:20])
    with pytest.raises(FeatureStoreError, match="Refresh"):
        store.training_set(5)
    store.update()
    add(repository, NUMBERS)
    with pytest.raises(FeatureStoreError, match="Refresh"):
        store.training_set(5)


def test_empty_history_is_not_an_error(repository):
    result = FeatureStore(repository).update()
    assert (result.status, result.records) == ("unchanged", 0)
    assert result.training_rows == dict.fromkeys(CONTEXT_LEVELS, 0)


def test_missing_database_creates_nothing(tmp_path):
    repository = HistoryRepository(tmp_path / "absent.sqlite3")
    assert FeatureStore(repository).update().status == "failed"
    assert list(tmp_path.iterdir()) == []


def test_main_database_is_not_changed(repository):
    add(repository, NUMBERS)
    before = repository.path.read_bytes()
    FeatureStore(repository).update()
    FeatureStore(repository).training_set(5)
    assert repository.path.read_bytes() == before


def test_unrelated_file_is_never_overwritten(repository):
    add(repository, NUMBERS)
    path = store_path(repository.path)
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE notes (text TEXT)")
        connection.execute("INSERT INTO notes VALUES ('keep me')")
    connection.close()
    result = FeatureStore(repository).update()
    assert result.status == "failed"
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT text FROM notes").fetchone() == ("keep me",)
    connection.close()


def test_feature_file_cannot_be_opened_as_a_history(repository):
    add(repository, NUMBERS)
    store = FeatureStore(repository)
    store.update()
    with pytest.raises(DatabaseError):
        HistoryRepository(store.path).initialize()


def test_different_histories_in_one_folder_use_different_files(tmp_path):
    paths = {store_path(tmp_path / name) for name in ("a.sqlite3", "b.sqlite3", "a.db")}
    assert len(paths) == 3


# Automatic updates through the import service


def imported(tmp_path, numbers, periods=None, name="history.csv"):
    """Write records to a CSV the importer accepts, then import it."""
    source = HistoryRepository(tmp_path / f"source-{name}" / "s.sqlite3")
    source.initialize()
    source.import_records(history(numbers, periods=periods, source="history.csv"))
    path = tmp_path / name
    export_csv(source, path)
    return path


def test_import_refreshes_features_automatically(tmp_path, repository):
    service = ImportService(repository)
    outcome = service.import_csv(imported(tmp_path, NUMBERS[:30]))
    assert outcome.feature_warning is None
    assert (outcome.feature_update.status, outcome.feature_update.new_rows) == ("updated", 30)

    outcome = service.import_csv(imported(tmp_path, NUMBERS))
    assert outcome.insertion.inserted == 30
    assert outcome.insertion.duplicates == 30
    assert (outcome.feature_update.new_rows, outcome.feature_update.duplicates_rejected) == (30, 30)
    entry = FeatureStore(repository).log()[0]
    assert (entry["trigger"], entry["new_rows"], entry["duplicates"]) == ("import", 30, 30)
    assert_matches_full_calculation(repository)


def test_duplicate_only_import_changes_no_features(tmp_path, repository):
    service = ImportService(repository)
    path = imported(tmp_path, NUMBERS)
    service.import_csv(path)
    store = FeatureStore(repository)
    before = store.path.read_bytes()
    outcome = service.import_csv(path)
    assert (outcome.insertion.inserted, outcome.insertion.duplicates) == (0, 60)
    assert outcome.feature_update is None
    assert store.path.read_bytes() == before


def test_conflicting_record_never_changes_features(repository):
    add(repository, NUMBERS)
    store = FeatureStore(repository)
    store.update()
    before = store.rows()
    conflict = history([(NUMBERS[9] + 1) % 10], periods=[10])
    assert repository.import_records(conflict).conflicts == 1
    assert store.update().status == "unchanged"
    for period, values in store.rows().items():
        np.testing.assert_array_equal(values, before[period])


def test_failed_refresh_never_undoes_the_import(tmp_path, repository, monkeypatch):
    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("wingo_ai_research.feature_store.compute_features", broken)
    outcome = ImportService(repository).import_csv(imported(tmp_path, NUMBERS))
    assert outcome.insertion.inserted == 60
    assert repository.count_records() == 60
    assert "Import saved" in outcome.feature_warning
    assert "disk full" in outcome.feature_warning
    store = FeatureStore(repository)
    assert store.log()[0]["status"] == "failed"
    assert store.rows() == {}

    monkeypatch.undo()
    assert store.update().new_rows == 60
    assert_matches_full_calculation(repository)


def test_ambiguous_periods_are_reported_not_guessed(repository):
    records = history([1, 2], periods=["7", "8"])
    alias = ResultRecord(
        "007",
        1,
        records[0].colour,
        records[0].size,
        records[0].timestamp,
        data_source="history.csv",
    )
    repository.import_records([*records, alias])
    result = FeatureStore(repository).update()
    assert result.status == "failed"
    assert "alias" in result.message


def test_long_history_is_calculated_in_parts(repository, monkeypatch):
    monkeypatch.setattr("wingo_ai_research.feature_store.CHUNK", 250)
    add(repository, np.random.default_rng(2).integers(0, 10, 1300).tolist())
    result = FeatureStore(repository).update()
    assert result.training_rows[500] == 800
    assert_matches_full_calculation(repository)


def test_simultaneous_imports_leave_consistent_features(repository):
    records = history(np.random.default_rng(3).integers(0, 10, 240).tolist())

    def work(part):
        for start in range(part, 240, 40):
            repository.import_records(records[start : start + 10], source_name="history.csv")
            result = FeatureStore(repository).update(trigger="import")
            assert result.status in {"updated", "unchanged"}, result.message

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(work, (0, 10, 20, 30)))
    assert repository.count_records() == 240
    assert FeatureStore(repository).is_current()
    assert_matches_full_calculation(repository)

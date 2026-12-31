import json
from datetime import UTC, datetime

import numpy as np
import pytest
from pattern_helpers import history

from wingo_ai_research import dataset_governance as dg
from wingo_ai_research.database import DatabaseError, HistoryRepository
from wingo_ai_research.domain import ResultRecord
from wingo_ai_research.feature_engine import CATALOGUE_VERSION

NUMBERS = np.random.default_rng(11).integers(0, 10, 40).tolist()


@pytest.fixture
def repository(tmp_path):
    repository = HistoryRepository(tmp_path / "history.sqlite3")
    repository.initialize()
    return repository


@pytest.fixture
def store(repository):
    store = dg.GovernanceStore(repository)
    store.initialize()
    return store


def add(repository, numbers, periods=None, source="history.csv"):
    return repository.import_records(
        history(numbers, periods=periods, source=source), source_name=source
    )


def test_store_not_ready_before_initialize(repository):
    store = dg.GovernanceStore(repository)
    assert not store.exists()
    with pytest.raises(DatabaseError):
        with store.reader():
            pass


def test_initialize_is_idempotent(store):
    store.initialize()
    store.initialize()
    assert store.exists()


# ---------------------------------------------------------------------------
# Quarantine: conflict detection, duplicate tolerance, reversible cleaning
# ---------------------------------------------------------------------------


def _conflicting_pair():
    base = history([5], periods=["1"])[0]
    other = ResultRecord(
        "1",
        6,
        "green",
        "big",
        datetime(2026, 1, 1, 0, 5, tzinfo=UTC),
        data_source=base.data_source,
        timestamp_kind="collection",
    )
    return [base, other]


def test_duplicate_rows_are_not_quarantined():
    records = history(NUMBERS)
    decisions = dg.compute_quarantine_decisions(records + records[:3])
    assert len(decisions) == len(records)
    assert all(decision["included"] for decision in decisions)


def test_conflicting_period_is_quarantined_but_legitimate_ones_are_not():
    records = history(NUMBERS) + _conflicting_pair()
    decisions = dg.compute_quarantine_decisions(records)
    by_period = {d["period_id"]: d for d in decisions}
    assert by_period["1"]["included"] is False
    assert "conflicting" in by_period["1"]["reason"]
    assert all(by_period[r.period_id]["included"] for r in records[1 : len(NUMBERS)])


def test_quarantine_is_reversible_and_versioned(store):
    records = history(NUMBERS) + _conflicting_pair()
    decisions = dg.compute_quarantine_decisions(records)
    dg.apply_quarantine(store, "v1", decisions)
    v1_quarantined = dg.quarantined_periods(store, "v1")
    assert v1_quarantined == {"1"}

    # A new ruleset that quarantines nothing adds a fresh, independent set of
    # rows; the v1 rows are never touched.
    lenient = [{**d, "included": True, "reason": None} for d in decisions]
    dg.apply_quarantine(store, "v2", lenient)
    assert dg.quarantined_periods(store, "v1") == {"1"}
    assert dg.quarantined_periods(store, "v2") == set()


def test_rerunning_the_same_ruleset_does_not_duplicate_rows(store):
    records = history(NUMBERS) + _conflicting_pair()
    decisions = dg.compute_quarantine_decisions(records)
    dg.apply_quarantine(store, "v1", decisions)
    dg.apply_quarantine(store, "v1", decisions)
    with store.reader() as connection:
        count = connection.execute("SELECT COUNT(*) FROM dataset_quarantine").fetchone()[0]
    assert count == len(decisions)


def test_quarantine_decisions_are_reproducible():
    records = history(NUMBERS) + _conflicting_pair()
    first = dg.compute_quarantine_decisions(records)
    second = dg.compute_quarantine_decisions(records)
    assert first == second


def test_append_only_tables_reject_update_and_delete(store):
    dg.apply_quarantine(
        store, "v1", [{"period_id": "1", "included": True, "reason": None}]
    )
    with store.writer() as connection, pytest.raises(Exception):
        connection.execute("UPDATE dataset_quarantine SET included=0")
    # Confirm the row is unchanged afterwards (the trigger aborted the write).
    with store.reader() as connection:
        row = connection.execute(
            "SELECT included FROM dataset_quarantine WHERE period_id='1'"
        ).fetchone()
    assert row["included"] == 1


# ---------------------------------------------------------------------------
# audit_database
# ---------------------------------------------------------------------------


def test_audit_database_on_clean_history_has_no_confirmed_defects(repository):
    add(repository, NUMBERS)
    report = dg.audit_database(repository)
    assert report["confirmed_defects"]["conflicting_period_ids"] == []
    assert report["confirmed_defects"]["integrity_check"] == ["ok"]
    assert report["confirmed_defects"]["foreign_key_violations"] == 0
    assert report["total_records"] == len(NUMBERS)


def test_audit_database_flags_missing_periods(repository):
    add(repository, NUMBERS[:10], periods=[str(i) for i in range(1, 11)])
    add(repository, NUMBERS[10:20], periods=[str(i) for i in range(20, 30)])
    report = dg.audit_database(repository)
    assert report["flags"]["missing_periods"] > 0


# ---------------------------------------------------------------------------
# Feature-quality / prediction exclusions
# ---------------------------------------------------------------------------


def _row_log_entry(**overrides):
    base = {
        "evidence": "Historical simulation",
        "prediction_id": 1,
        "period_id": "5",
        "model_id": "frequency-v3",
        "source_id": "history.csv",
        "game_id": "",
        "training_cutoff": False,
        "timing": False,
        "issued_before_checkpoint": False,
        "feature_outcome": "differs",
        "feature_diagnosis": "value_mismatch",
        "feature_difference_kind": "context_retraction",
        "reasons": ("archived inputs differs",),
        "comparable": False,
    }
    base.update(overrides)
    return base


def test_feature_quality_exclusions_skip_reproduced_rows(store):
    rows = [
        _row_log_entry(prediction_id=1, feature_outcome="differs"),
        _row_log_entry(prediction_id=2, feature_outcome="reproduced", reasons=()),
    ]
    written = dg.record_feature_quality_exclusions(store, "v1", rows)
    assert written == 1
    with store.reader() as connection:
        count = connection.execute("SELECT COUNT(*) FROM feature_quality_exclusions").fetchone()[0]
    assert count == 1


def test_feature_quality_exclusions_rerun_is_idempotent(store):
    rows = [_row_log_entry(prediction_id=1)]
    dg.record_feature_quality_exclusions(store, "v1", rows)
    dg.record_feature_quality_exclusions(store, "v1", rows)
    with store.reader() as connection:
        count = connection.execute("SELECT COUNT(*) FROM feature_quality_exclusions").fetchone()[0]
    assert count == 1


def test_prediction_exclusions_record_comparable_and_excluded_rows(store):
    rows = [
        _row_log_entry(prediction_id=1, comparable=False, reasons=("historical timing",)),
        _row_log_entry(prediction_id=2, comparable=True, reasons=(), feature_outcome="reproduced"),
    ]
    written = dg.record_prediction_exclusions(store, "v1", rows)
    assert written == 2
    with store.reader() as connection:
        comparable_flags = {
            row["prediction_id"]: row["comparable"]
            for row in connection.execute("SELECT prediction_id, comparable FROM prediction_exclusions")
        }
    assert comparable_flags == {1: 0, 2: 1}
    with store.reader() as connection:
        reasons = connection.execute(
            "SELECT reasons_json FROM prediction_exclusions WHERE prediction_id=1"
        ).fetchone()[0]
    assert json.loads(reasons) == ["historical timing"]


# ---------------------------------------------------------------------------
# Partitions and the prospective-holdout guard
# ---------------------------------------------------------------------------


def test_persist_and_read_partition_round_trips_exact_membership(repository, store):
    add(repository, NUMBERS)
    records = repository.fetch_records()
    period_ids = [r.period_id for r in records[:20]]
    dg.persist_partition(
        store,
        dataset_version="dv1",
        split="train",
        period_ids=period_ids,
        records=records[:20],
        feature_catalogue_version=CATALOGUE_VERSION,
    )
    partition = dg.read_partition(store, "dv1", "train")
    assert partition["member_count"] == 20
    assert sorted(partition["members"], key=int) == sorted(period_ids, key=int)
    assert partition["feature_catalogue_version"] == CATALOGUE_VERSION


def test_partition_persistence_is_reproducible(repository, store):
    add(repository, NUMBERS)
    records = repository.fetch_records()
    period_ids = [r.period_id for r in records[:20]]
    dg.persist_partition(
        store, dataset_version="dv1", split="train", period_ids=period_ids,
        records=records[:20], feature_catalogue_version=CATALOGUE_VERSION,
    )
    # Re-persisting under the same (dataset_version, split) is a no-op.
    dg.persist_partition(
        store, dataset_version="dv1", split="train", period_ids=period_ids,
        records=records[:20], feature_catalogue_version=CATALOGUE_VERSION,
    )
    with store.reader() as connection:
        count = connection.execute("SELECT COUNT(*) FROM dataset_partitions").fetchone()[0]
    assert count == 1


def test_reserve_prospective_holdout_and_guard_detects_overlap(repository, store):
    add(repository, NUMBERS)
    records = repository.fetch_records()
    period_ids = sorted((r.period_id for r in records), key=int)
    cutoff = period_ids[-10]
    held_count = dg.reserve_prospective_holdout(
        store,
        repository,
        dataset_version="dv1",
        cutoff_period=cutoff,
        feature_catalogue_version=CATALOGUE_VERSION,
    )
    assert held_count == 10

    train_periods = [p for p in period_ids if int(p) < int(cutoff)]
    violations = dg.assert_not_used_for_tuning(store, "dv1", train_periods)
    assert violations == []

    violations = dg.assert_not_used_for_tuning(store, "dv1", [period_ids[-1]])
    assert len(violations) == 1
    assert violations[0].period_id == period_ids[-1]


def test_guard_is_empty_when_no_holdout_reserved_yet(store):
    assert dg.assert_not_used_for_tuning(store, "unknown-version", ["1", "2"]) == []

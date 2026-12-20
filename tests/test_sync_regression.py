"""v0.7 synchronization regression: conservative gaps and independent liveness."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from wingo_ai_research.database import HistoryRepository, _missing_report
from wingo_ai_research.dataset_audit import audit_periods
from wingo_ai_research.domain import ResultRecord
from wingo_ai_research.pattern_windows import window_view
from wingo_ai_research.periods import period_distance
from wingo_ai_research.research_sequence import build_sequence


@pytest.mark.parametrize(
    "left,right",
    [
        ("20261218100052880", "20261219100050001"),
        ("20261231100052880", "20270101100050001"),
        ("20260228100052880", "20260301100050001"),
        ("20280229100052880", "20280301100050001"),
        ("20261219100050001", "20261219100060001"),
    ],
)
def test_date_and_series_changes_are_unquantified_boundaries(left, right):
    assert period_distance(left, right) is None
    report = _missing_report([left, right])
    assert report.total_missing == 0
    assert report.ranges == ()
    assert report.unquantified_boundaries == 1
    rows = [ResultRecord(p, 2, "red", "small", datetime.now(UTC)) for p in (left, right)]
    sequence = build_sequence(rows, order="period")
    assert sequence.missing_periods == 0
    assert sequence.segment_count == 2  # Unknown transitions never enter model features.
    assert audit_periods(rows)["missing_periods"] == 0
    window = window_view(sequence, None)
    assert window.status["missing_periods"] == 0
    assert window.status["unquantified_boundaries"] == 1
    assert "UNQUANTIFIED" in window.status["label"]


def test_only_observed_intraday_gaps_are_counted_and_ids_are_preserved(tmp_path):
    periods = ["20261218100052878", "20261218100052880", "20261219100050001", "20261219100050004"]
    repository = HistoryRepository(tmp_path / "history.sqlite3")
    repository.initialize()
    repository.import_records(
        ResultRecord(p, 2, "red", "small", datetime.now(UTC)) for p in periods
    )
    report = repository.detect_missing_periods()
    assert report.total_missing == repository.status().missing_periods == 3
    assert report.unquantified_boundaries == 1
    assert [row.period_id for row in repository.fetch_records()] == periods


def test_huge_generic_counter_gaps_stay_compact_and_exact():
    report = _missing_report(["1", "3", str(10**63)])
    assert report.total_missing == 10**63 - 3
    assert len(report.ranges) == 2
    assert report.unquantified_boundaries == 0


def test_recorded_incident_gap_endpoints_reproduce_and_correct_the_report():
    fixture = json.loads((Path(__file__).parent / "fixtures/sync-period-gaps.json").read_text())
    assert sum(case["numeric_gap"] for case in fixture["gaps"]) == fixture["raw_missing"]
    reports = [_missing_report([case["left"], case["right"]]) for case in fixture["gaps"]]
    assert sum(report.total_missing for report in reports) == fixture["within_scope_missing"]
    assert sum(report.unquantified_boundaries for report in reports) == 1

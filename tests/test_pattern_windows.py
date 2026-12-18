import pytest
from pattern_helpers import history, sequence

from wingo_ai_research.domain import ResultRecord
from wingo_ai_research.pattern_windows import (
    WINDOW_SIZES,
    colour_space,
    reference_distribution,
    rolling_rows,
    summarize_window,
    window_view,
)
from wingo_ai_research.research_sequence import build_sequence


def test_window_sizes_are_the_requested_ones():
    assert WINDOW_SIZES == (5, 10, 20, 50, 100, 500)


def test_complete_contiguous_window_uses_only_the_latest_records():
    view = window_view(sequence([9, 9, 9, 1, 2, 3, 4, 5]), 5)
    assert [row.number for row in view.records] == [1, 2, 3, 4, 5]
    assert view.status["complete"]
    assert not view.status["spans_missing_periods"]
    assert view.status["label"] == "Complete · 5 of 5 records · no missing periods"


def test_incomplete_window_is_labelled_and_never_claims_the_requested_size():
    view = window_view(sequence([1, 2, 3]), 500)
    assert not view.status["complete"]
    assert view.status["records"] == 3
    assert view.status["label"].startswith("INCOMPLETE · 3 of 500 records")
    summary = summarize_window(view)
    assert sum(item["count"] for item in summary["frequencies"]["number"].values()) == 3


def test_window_spanning_missing_periods_is_labelled_and_stays_segmented():
    view = window_view(sequence([1, 2, 3, 4, 5, 6], periods=[1, 2, 3, 10, 11, 20]), 5)
    assert view.status["complete"]
    assert view.status["spans_missing_periods"]
    assert view.status["missing_periods"] == 6 + 8
    assert view.status["breaks"] == 2
    assert "SPANS 14 MISSING PERIODS in 2 breaks" in view.status["label"]
    assert [[row.number for row in part] for part in view.segments] == [[2, 3], [4, 5], [6]]


def test_gap_before_the_window_does_not_count_against_it():
    view = window_view(sequence([1, 2, 3, 4, 5, 6], periods=[1, 10, 11, 12, 13, 14]), 5)
    assert not view.status["spans_missing_periods"]
    assert view.status["breaks"] == 0


def test_source_change_is_reported_separately_from_missing_periods():
    rows = history([1, 2, 3]) + history([4, 5], periods=[4, 5], source="other.csv")
    view = window_view(build_sequence(rows, order="period"), 5)
    assert not view.status["spans_missing_periods"]
    assert view.status["source_changes"] == 1
    assert "SPANS 1 SOURCE CHANGE" in view.status["label"]
    assert len(view.segments) == 2


def test_huge_period_gaps_do_not_overflow():
    view = window_view(sequence([1, 2], periods=["1", "9" * 64]), None)
    assert view.status["missing_periods"] == int("9" * 64) - 2
    assert view.status["requested"] is None


def test_hot_and_cold_keep_every_tie():
    summary = summarize_window(window_view(sequence([1, 1, 2, 2, 3]), None))
    assert summary["hot_cold"]["hot_numbers"] == [1, 2]
    assert summary["hot_cold"]["cold_numbers"] == [0, 4, 5, 6, 7, 8, 9]
    assert summary["hot_cold"]["hot_count"] == 2


def test_empty_history_has_null_proportions():
    summary = summarize_window(window_view(sequence([]), 5))
    assert summary["status"]["label"].startswith("INCOMPLETE · 0 of 5 records")
    assert summary["hot_cold"]["hot_numbers"] == []
    assert summary["frequencies"]["size"]["big"] == {"count": 0, "proportion": None}


def test_rolling_rows_match_direct_summaries_at_every_position():
    numbers = [3, 1, 4, 1, 5, 9, 2, 6, 5, 3, 5, 8]
    periods = [1, 2, 3, 4, 8, 9, 10, 11, 12, 20, 21, 22]
    rows = history(numbers, periods=periods)
    rolled = list(rolling_rows(build_sequence(rows, order="period"), (5, 10)))
    assert len(rolled) == 24
    for row in rolled:
        stop = periods.index(int(row["end_period"])) + 1
        view = window_view(build_sequence(rows[:stop], order="period"), row["window"])
        expected = summarize_window(view)
        assert row["records"] == expected["status"]["records"]
        assert row["complete"] == expected["status"]["complete"]
        assert row["missing_periods"] == expected["status"]["missing_periods"]
        assert row["breaks"] == expected["status"]["breaks"]
        assert row["label"] == expected["status"]["label"]
        assert row["hot_numbers"] == expected["hot_cold"]["hot_numbers"]
        assert row["cold_numbers"] == expected["hot_cold"]["cold_numbers"]
        for number in range(10):
            assert (
                row[f"number_{number}"] == expected["frequencies"]["number"][str(number)]["count"]
            )
        assert row["size_big"] == expected["frequencies"]["size"]["big"]["count"]
        assert row["colour_red"] == expected["frequencies"]["colour"]["red"]["count"]


def test_reference_distribution_follows_the_declared_profile():
    rows = history([0, 1, 2, 5])
    assert reference_distribution("number", rows)["7"] == pytest.approx(0.1)
    assert reference_distribution("size", rows) == {"small": 0.5, "big": 0.5}
    assert reference_distribution("colour", rows) == pytest.approx(
        {"red": 0.4, "green": 0.4, "red+violet": 0.1, "green+violet": 0.1}
    )
    assert colour_space(rows) == ("red", "green", "red+violet", "green+violet")


def test_no_colour_or_size_reference_when_labels_break_the_profile():
    rows = history([1, 2])
    odd = ResultRecord("3", 4, "violet", "big", rows[0].timestamp, timestamp_kind="collection")
    rows.append(odd)
    assert reference_distribution("colour", rows) is None
    assert reference_distribution("size", rows) is None
    assert reference_distribution("number", rows) is not None
    assert "violet" in colour_space(rows)


@pytest.mark.parametrize("size", [0, -5, True, 2.5])
def test_invalid_window_sizes_are_refused(size):
    with pytest.raises(ValueError):
        window_view(sequence([1, 2]), size)

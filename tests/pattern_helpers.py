"""Small builders shared by the Phase 3 pattern tests."""

from datetime import UTC, datetime, timedelta

from wingo_ai_research.dataset_audit import expected_labels
from wingo_ai_research.domain import ResultRecord
from wingo_ai_research.research_sequence import build_sequence


def history(numbers, *, periods=None, source="history.csv"):
    """Standard-profile records; periods default to 1, 2, 3, ..."""
    periods = periods or range(1, len(numbers) + 1)
    rows = []
    for index, (period, number) in enumerate(zip(periods, numbers, strict=True)):
        colour, size = expected_labels(number)
        rows.append(
            ResultRecord(
                str(period),
                number,
                colour,
                size,
                datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=index),
                data_source=source,
                timestamp_kind="collection",
            )
        )
    return rows


def sequence(numbers, **kwargs):
    return build_sequence(history(numbers, **kwargs), order="period")

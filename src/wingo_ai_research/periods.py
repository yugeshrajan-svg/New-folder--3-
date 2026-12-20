"""Conservative distances for numeric counters and date/series/round identifiers."""

from datetime import date


def period_scope(value: str) -> str | None:
    """Recognize YYYYMMDD + five-digit series + four-digit daily round.

    No round frequency or end-of-day counter is inferred. Different dates or
    series are boundaries whose missing count cannot be established from IDs.
    """
    if len(value) != 17 or not value.isascii() or not value.isdigit():
        return None
    try:
        date(int(value[:4]), int(value[4:6]), int(value[6:8]))
    except ValueError:
        return None
    return value[:13]


def period_distance(left: str, right: str) -> int | None:
    first, second = period_scope(left), period_scope(right)
    if first is not None or second is not None:
        if first != second:
            return None
    return int(right) - int(left)

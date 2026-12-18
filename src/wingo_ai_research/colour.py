"""Exact colour categories and overlapping colour membership, kept explicitly apart.

Exact colour: "red" and "red+violet" are different labels.
Membership: a "red+violet" result belongs to red and to violet. Under the
declared standard-0-9 profile that is number 0, and number 5 is green+violet.
Membership is read from the stored label, so it never rewrites a record.
"""

from __future__ import annotations

from collections.abc import Iterable

from .domain import COLOURS, ResultRecord
from .pattern_sequences import DEFAULT_DRAGON_LENGTH, label_runs

MEMBERSHIPS = ("red", "green", "violet")


def memberships(colour: str) -> frozenset[str]:
    if colour not in COLOURS:
        raise ValueError(f"Unknown colour label {colour!r}.")
    return frozenset(colour.split("+"))


def membership_counts(records: Iterable[ResultRecord]) -> dict[str, int]:
    """Counts overlap, so they can add up to more than the number of records."""
    counts = dict.fromkeys(MEMBERSHIPS, 0)
    for record in records:
        for member in memberships(record.colour):
            counts[member] += 1
    return counts


def colour_streaks(segments: tuple, *, min_length: int = DEFAULT_DRAGON_LENGTH) -> dict:
    """Streaks under both definitions, side by side."""
    exact = label_runs(segments, lambda row: row.colour)
    membership = {}
    for member in MEMBERSHIPS:
        runs = label_runs(segments, lambda row, member=member: member in memberships(row.colour))
        held = [run for run in runs if run["value"]]
        membership[member] = {
            "longest": max((run["length"] for run in held), default=0),
            "current": runs[-1]["length"] if runs and runs[-1]["value"] else 0,
            "streaks": [{**run, "value": member} for run in held if run["length"] >= min_length],
        }
    return {
        "min_length": min_length,
        "exact": {
            "longest": max((run["length"] for run in exact), default=0),
            "current": {key: exact[-1][key] for key in ("value", "length")} if exact else None,
            "streaks": [run for run in exact if run["length"] >= min_length],
        },
        "membership": membership,
        "definition": (
            "Exact-colour streaks need the identical label, so red+violet ends a red streak. "
            "Membership streaks need the colour to be part of each result, so red+violet "
            "continues both a red and a violet streak."
        ),
    }

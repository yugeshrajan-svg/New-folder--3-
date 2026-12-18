import pytest
from pattern_helpers import sequence

from wingo_ai_research.colour import MEMBERSHIPS, colour_streaks, membership_counts, memberships
from wingo_ai_research.dataset_audit import expected_labels


def test_number_zero_and_five_belong_to_two_colours():
    assert memberships(expected_labels(0)[0]) == {"red", "violet"}
    assert memberships(expected_labels(5)[0]) == {"green", "violet"}
    for number in (2, 4, 6, 8):
        assert memberships(expected_labels(number)[0]) == {"red"}
    for number in (1, 3, 7, 9):
        assert memberships(expected_labels(number)[0]) == {"green"}
    assert memberships("violet") == {"violet"}
    with pytest.raises(ValueError):
        memberships("blue")


def test_membership_counts_overlap():
    rows = sequence([0, 5, 2, 1]).records
    assert membership_counts(rows) == {"red": 2, "green": 2, "violet": 2}
    assert sum(membership_counts(rows).values()) > len(rows)


def test_zero_ends_an_exact_red_streak_but_continues_red_membership():
    result = colour_streaks(sequence([2, 4, 0, 6, 8]).segments, min_length=3)
    assert result["exact"]["longest"] == 2
    assert result["exact"]["streaks"] == []
    assert result["membership"]["red"]["longest"] == 5
    assert result["membership"]["red"]["current"] == 5
    assert [run["length"] for run in result["membership"]["red"]["streaks"]] == [5]
    assert result["membership"]["violet"]["longest"] == 1
    assert result["membership"]["green"] == {"longest": 0, "current": 0, "streaks": []}


def test_violet_membership_streak_joins_two_exact_colours():
    result = colour_streaks(sequence([0, 5, 0]).segments, min_length=3)
    assert result["exact"]["longest"] == 1
    assert result["membership"]["violet"]["longest"] == 3


def test_streaks_stop_at_missing_periods():
    result = colour_streaks(sequence([2, 0, 4], periods=[1, 2, 4]).segments, min_length=2)
    assert result["membership"]["red"]["longest"] == 2
    assert result["membership"]["red"]["current"] == 1


def test_empty_history():
    result = colour_streaks((), min_length=5)
    assert result["exact"]["current"] is None
    assert set(result["membership"]) == set(MEMBERSHIPS)

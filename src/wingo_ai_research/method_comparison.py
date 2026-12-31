"""Four ways to pick colour and size, scored side by side on the same new rounds.

The rules, the start and the length were fixed on 2026-12-22, before any round counted.
The start is the first self-learning forecast; the verdict uses the first ``ROUNDS``
rounds only and does not change afterwards.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from math import sqrt

from . import live_bayesian
from .learning_metrics import LABELS, REFERENCE
from .periods import period_distance

ROUNDS = 1000
MIN_VOTERS = 7
# The top quarter of the self-learning model's highest share in a replay of older rounds.
CONFIDENT = {"colour": 0.41702, "size": 0.51706}
# Four methods in two categories make eight looks: 5% shared between them, one-sided.
CLEAR = 2.5
METHODS = (
    ("live", "Bayesian, learns every round"),
    ("fixed", "Bayesian, as last trained"),
    ("vote", "Majority of all models"),
    ("confident", "Self-learning, surest rounds only"),
)
_CACHE: dict[tuple, dict] = {}


def _vote(labels: list[str], order) -> str:
    counts = Counter(labels)
    return max(order, key=lambda label: counts[label])  # A tie goes to the first label.


# The surest-only method sits rounds out, so its runs join across them.
def _longest_loss(outcomes, skips: bool) -> int:
    longest = current = 0
    previous = None
    for period, correct in outcomes:
        if not skips and previous is not None and period_distance(previous, period) != 1:
            current = 0  # An unobserved gap does not join two runs.
        current = 0 if correct else current + 1
        longest, previous = max(longest, current), period
    return longest


def _score(outcomes: list[tuple[str, bool]], chance: float, done: bool, skips: bool) -> dict:
    n, right = len(outcomes), sum(correct for _, correct in outcomes)
    clear = n > 0 and (right / n - chance) / sqrt(chance * (1 - chance) / n) >= CLEAR
    return dict(
        rounds=n,
        accuracy=right / n if n else None,
        chance=chance,
        longest_loss=_longest_loss(outcomes, skips),
        verdict=("Better than guessing" if clear else "Not better than guessing")
        if done
        else "Still counting",
    )


def compare(connection, path: str, source_id: str, game_id: str, latest: str) -> dict:
    """Read-only; the caller has already checked that the preview tables exist."""
    key = (path, source_id, game_id)
    cached = _CACHE.get(key)
    if cached and cached["latest"] == latest:
        return cached
    live = {
        row["period_id"]: row
        for row in live_bayesian.rows(connection, source_id, game_id)
        if row["actual_number"] is not None
    }
    others: dict[str, dict[str, tuple]] = defaultdict(dict)
    if live:
        for period, name, colour, size in connection.execute(
            "SELECT p.period_id, m.model_name, p.predicted_colour, p.predicted_size "
            "FROM preview_forecasts p JOIN learning_models m USING(model_id) "
            "WHERE p.source_id=? AND p.game_id=? AND p.id>=("
            " SELECT MIN(id) FROM preview_forecasts WHERE source_id=? AND game_id=? "
            " AND period_id=?) ORDER BY p.id",
            (source_id, game_id, source_id, game_id, min(live, key=int)),
        ):
            others[period].setdefault(name, (colour, size))
    counted = [
        period
        for period in sorted(live, key=int)
        if "bayesian" in others[period]
        and len(others[period].keys() - {"equal_chances"}) >= MIN_VOTERS
    ][:ROUNDS]
    done, targets = len(counted) >= ROUNDS, {}
    for index, target in enumerate(("colour", "size")):
        outcomes = {name: [] for name, _ in METHODS}
        for period in counted:
            row, models = live[period], others[period]
            votes = [pick[index] for name, pick in models.items() if name != "equal_chances"]
            picks = {
                "live": row[f"predicted_{target}"],
                "fixed": models["bayesian"][index],
                "vote": _vote(votes, LABELS[target]),
            }
            if max(json.loads(row[f"{target}_probabilities"])) >= CONFIDENT[target]:
                picks["confident"] = picks["live"]
            for name, pick in picks.items():
                outcomes[name].append((period, pick == row[f"actual_{target}"]))
        chance = float(max(REFERENCE[target]))
        targets[target] = {
            name: _score(outcomes[name], chance, done, skips=name == "confident")
            for name, _ in METHODS
        }
    _CACHE[key] = dict(latest=latest, counted=len(counted), needed=ROUNDS, targets=targets)
    return _CACHE[key]

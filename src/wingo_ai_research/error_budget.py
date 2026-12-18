"""One shared statistical error budget for every automatic alarm about a champion.

While a model is champion, four kinds of automatic check watch it. Each can
raise an alarm by chance even when nothing has changed. Together they may do
so at most 5% of the time per champion:

=============  =====  ========================================================
Check          Share  How the share is spent
=============  =====  ========================================================
review         2%     review ``k`` tests at 0.02 / (k (k + 1))
drift          1%     early check ``j`` of number shares at 0.01 / (j (j + 1))
degradation    1%     early check ``j`` of the champion's losses, likewise
rollback       1%     the fallback must fit later rounds 100 times better
                      per alternative (Ville's inequality bounds this at 1%)
=============  =====  ========================================================

``1 / (k (k + 1))`` adds up to 1 over all ``k``, so no number of checks can
exceed a share, however long a model stays champion. Each early check is
stored when it runs, so it spends its level once, also across restarts.
Promotions are controlled separately: every cycle's challenger must beat the
champion at ``0.05 / (c (c + 1))`` for cycle ``c``.
"""

from __future__ import annotations

BUDGET = 0.05
SHARES = {"review": 0.02, "drift": 0.01, "degradation": 0.01, "rollback": 0.01}
TITLES = {
    "review": "Checkpoint error reviews",
    "drift": "Early checks of number shares",
    "degradation": "Early checks of champion losses",
    "rollback": "Automatic rollback",
}
assert abs(sum(SHARES.values()) - BUDGET) < 1e-12


def level(kind: str, index: int) -> float:
    """Significance level of the ``index``-th check of one kind for one champion."""
    if index < 1:
        raise ValueError("Checks are counted from 1.")
    return SHARES[kind] / (index * (index + 1))


def rollback_ratio() -> float:
    """How many times better a fallback must fit later rounds, per alternative."""
    return 1 / SHARES["rollback"]


def budget_status(
    reviewed: int,
    checks: list[dict],
    rollback: dict | None = None,
    *,
    review_levels: list[float] | None = None,
) -> dict:
    """How much of one champion's budget its checks have used so far.

    ``reviewed`` is the last review checkpoint; ``review_levels`` the levels
    its stored reviews were tested at, which before Phase 6C were the higher
    0.05 / (k (k + 1)). ``checks`` are the stored early checks, each with its
    ``tests``; ``rollback`` is the current evidence for a fallback. Rollback
    keeps its share reserved, because it watches every round. ``bound`` is the
    most all checks of this champion can ever spend, however many follow.
    """
    if review_levels is None:
        review_levels = [level("review", index) for index in range(1, reviewed + 1)]
    spent = {
        "review": float(sum(review_levels)),
        "drift": 0.0,
        "degradation": 0.0,
        "rollback": SHARES["rollback"],
    }
    counts = {"review": reviewed, "drift": 0, "degradation": 0, "rollback": None}
    for check in checks:
        for test in check["tests"]:
            spent[test["kind"]] += test["level"]
            counts[test["kind"]] += 1
    parts = [
        {
            "kind": kind,
            "title": TITLES[kind],
            "share": SHARES[kind],
            "spent": spent[kind],
            "checks": counts[kind],
            "next_level": level(kind, counts[kind] + 1) if kind != "rollback" else None,
        }
        for kind in SHARES
    ]
    total = sum(spent.values())
    # Checks still to come at level share / (j (j + 1)) add at most share / (n + 1).
    bound = total + sum(SHARES[kind] / (counts[kind] + 1) for kind in SHARES if kind != "rollback")
    if bound <= BUDGET + 1e-12:
        summary = (
            f"{total:.2%} of the shared {BUDGET:.0%} spent; no number of further checks can "
            f"raise a false alarm about this champion more than {BUDGET:.0%} of the time."
        )
    else:
        summary = (
            f"{total:.2%} spent. Reviews made before Phase 6C used the former higher levels, so "
            f"all checks of this champion together raise a false alarm at most {bound:.2%} of "
            f"the time; the next champion starts with the shared {BUDGET:.0%}."
        )
    return {
        "budget": BUDGET,
        "spent": total,
        "remaining": BUDGET - total,
        "bound": bound,
        "parts": parts,
        "rollback": rollback,
        "summary": summary,
    }

"""Resolve model_streaks.py's aggregate exclusion-reason counts into per-row findings.

``model_streaks.py`` already classifies every historical-simulation and live-
preview prediction into "comparable" or "excluded for reason X", but only ever
reports *reason occurrences* (a Counter): one row with two problems inflates
two different totals, so those totals cannot be read as counts of distinct
predictions. This module reruns the same, unmodified classification with its
additive ``row_log`` hook (see ``model_streaks._streams``) to report, per
evidence stream:

- how many *distinct* predictions each flag actually touches,
- how often two flags land on the same row (so a reader does not assume
  5,121 + 4,176 are 9,297 different predictions when they may overlap),
- a root-cause breakdown of "archived inputs differs", via the additive
  ``feedback_verification.diagnose()`` hook, and
- a cross-check against the independent, SQL-only ``feedback_verification.audit()``
  path, so two separately written detectors must agree before a finding here
  is reported as confirmed rather than merely flagged.

This module only reads; it never writes to ``results``, ``learning_*`` or any
other existing table, and it classifies predictions and their archived feature
snapshots only — a historical result in ``results`` is never judged here.
"""

from __future__ import annotations

from collections import Counter
from itertools import combinations

from .feedback_verification import audit as sql_audit
from .feedback_verification import verify_features
from .model_streaks import SIMULATION, _streams


def _reason_keys(row: dict) -> list[str]:
    keys = []
    if row["training_cutoff"]:
        keys.append("training_cutoff")
    if row["timing"]:
        keys.append("timing")
    if row["issued_before_checkpoint"]:
        keys.append("issued_before_checkpoint")
    if row["feature_outcome"] and row["feature_outcome"] != "reproduced":
        keys.append(f"archived_inputs_{row['feature_outcome']}")
    return keys


def _reconcile_rows(rows: list[dict]) -> dict:
    total = len(rows)
    flagged = [row for row in rows if row["reasons"]]
    unique_counts: Counter[str] = Counter()
    co_occurrence: Counter[tuple[str, str]] = Counter()
    for row in flagged:
        keys = sorted(set(_reason_keys(row)))
        unique_counts.update(keys)
        co_occurrence.update(combinations(keys, 2))
    diagnosis_breakdown = Counter(
        row["feature_diagnosis"] for row in rows if row["feature_outcome"] == "differs"
    )
    kind_breakdown = Counter(
        row["feature_difference_kind"] for row in rows if row["feature_outcome"] == "differs"
    )
    return {
        "total_rows": total,
        "flagged_rows": len(flagged),
        "comparable_rows": total - len(flagged),
        "unique_flag_counts": dict(unique_counts),
        "flag_co_occurrence": {f"{a} & {b}": count for (a, b), count in co_occurrence.items()},
        "archived_inputs_differs_breakdown": dict(diagnosis_breakdown),
        # Root cause of every "differs": legitimate backfill-driven context growth
        # (warmup_extension/context_retraction) versus an actual changed value
        # (value_revision/mixed) — requirement: separate backfill from real errors.
        "differs_root_cause": dict(kind_breakdown),
    }


def reconcile(connection) -> dict[str, dict]:
    """Per-evidence-stream reconciliation of every row model_streaks.py classifies."""
    row_log: list[dict] = []
    _streams(connection, row_log=row_log)
    streams = sorted({row["evidence"] for row in row_log})
    return {
        evidence: _reconcile_rows([row for row in row_log if row["evidence"] == evidence])
        for evidence in streams
    }


def cross_check(store) -> dict:
    """Compare two independently written detectors of the same feature mismatches.

    ``feedback_verification.verify_features`` (SQL-grouped, weighted by
    prediction count) and ``model_streaks._streams`` (per-row) both ultimately
    call the same ``feature_checks`` over the same ``learning_predictions``
    rows, through different code paths. Their ``differs``/``unverifiable``/
    ``reproduced`` totals must match; if they do not, that disagreement is a
    real finding worth reporting, not something to silently average away.
    """
    base = sql_audit(store, features=False)
    verified = verify_features(store, base)
    sql_side = verified["features"]
    row_log: list[dict] = []
    with store.reader() as connection:
        _streams(connection, row_log=row_log)
    per_row = Counter(
        row["feature_outcome"] for row in row_log if row["evidence"] == SIMULATION
    )
    row_side = {
        outcome: per_row.get(outcome, 0) for outcome in ("reproduced", "unverifiable", "differs")
    }
    return {
        "sql_grouped": sql_side,
        "per_row": row_side,
        "agrees": sql_side == row_side,
    }

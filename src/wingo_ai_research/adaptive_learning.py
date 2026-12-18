"""Decide what the next tuning may learn from earlier errors, and record why.

An incorrect prediction is not evidence of a learnable cause: a fair game
produces many of them by chance. Tuning changes only for a systematic error that
passed a statistical test on verified evaluations that ended before the new test
block. Two sources count:

* the newest checkpoint review of a champion (Phase 6A), whose levels together
  keep the chance of any false alarm for one champion below 5%;
* the error analysis of the latest test block, where a finding must pass
  ``0.05 / models`` so that checking every model at once still keeps the
  chance of a false alarm below 5%. Models whose test rows fail any
  verification check are left out.

Untested model properties, such as too few training records or a colour that
was never predicted, never change tuning. When nothing systematic is found,
tuning runs its usual search and the equal-chance baseline still has to be
beaten before any model is promoted.
"""

from __future__ import annotations

from .learning_errors import CAUSES
from .learning_metrics import SIGNIFICANCE
from .learning_models import EQUAL_CHANCES
from .model_registry import ADVANCED

ALL_MODELS = "all models"
# What the search changes for each learnable cause, for statistical and advanced model
# types (see SelfLearning._learn, tune_statistical and tune_advanced).
ADJUSTMENTS = {
    "distribution_change": ("shorter training window", "shorter training window"),
    "pattern_assumption": ("stronger smoothing also tried", None),
    "overfitting": ("stronger smoothing also tried", "fewer selected features tried first"),
    "calibration": (
        "recalibration chosen on tuning rounds, as in every cycle",
        "temperature recalibration tried first",
    ),
}
# Causes about the rounds themselves rather than one model.
_SHARED = {"distribution_change"}
# Systematic, but nothing tuning can change.
NOT_LEARNABLE = {
    "missing_periods": "missing periods split the history",
    "worse_than_chance": "more misses than equal chances",
}


def family(model_id: str) -> str:
    return model_id.rpartition("-v")[0]


def _title(cause: str) -> str:
    return NOT_LEARNABLE.get(cause) or CAUSES.get(cause, cause).lower()


def _changes(name: str, cause: str) -> str | None:
    if name == EQUAL_CHANCES or cause not in ADJUSTMENTS:
        return None
    statistical, advanced = ADJUSTMENTS[cause]
    return advanced if name in ADVANCED else statistical if name != ALL_MODELS else advanced


def review_causes(review: dict) -> list[str]:
    """Causes behind the systematic tests of one checkpoint review."""
    causes = []
    for test in review["tests"]:
        if not test["systematic"]:
            continue
        name = test["name"]
        target, _, kind = name.partition("_")
        if kind == "calibration":
            causes.append("calibration")
        elif kind == "chance":
            if review["targets"][target]["accuracy"] < review["targets"][target]["chance_rate"]:
                causes.append("worse_than_chance")
        else:
            causes.append(name)
    return sorted(set(causes))


def block_causes(analyses: dict[str, dict]) -> tuple[float, dict[str, list[str]]]:
    """Tested findings of one test block that stay significant across all its models."""
    level = SIGNIFICANCE / max(len(analyses), 1)
    found = {}
    for model_id, analysis in analyses.items():
        causes = sorted(
            {
                finding["cause"]
                for finding in analysis["findings"]
                if finding.get("adjusted_p_value") is not None
                and finding["adjusted_p_value"] <= level
            }
        )
        if causes:
            found[model_id] = causes
    return level, found


def learn_from_errors(evidence: list[dict]) -> dict:
    """Turn verified evidence into tuning causes per model family, with the reasons."""
    causes: dict[str, set[str]] = {}
    unchanged: dict[str, set[str]] = {}
    for item in evidence:
        found = item["causes"] if item["source"] == "review" else item["systematic"]
        for model_id, names in found.items():
            for cause in names:
                if cause in _SHARED:
                    causes.setdefault(ALL_MODELS, set()).add(cause)
                elif _changes(family(model_id), cause):
                    causes.setdefault(family(model_id), set()).add(cause)
                else:
                    unchanged.setdefault(family(model_id), set()).add(cause)
    causes_by_family = {key: sorted(value) for key, value in sorted(causes.items())}
    adjustments = {
        key: sorted({_changes(key, cause) for cause in value})
        for key, value in causes_by_family.items()
    }
    if not evidence:
        conclusion = (
            "No verified evaluation ends before this test block yet, so tuning runs its usual "
            "search."
        )
    elif adjustments:
        parts = "; ".join(f"{key}: {', '.join(value)}" for key, value in adjustments.items())
        conclusion = f"Systematic errors in verified evaluations changed the search. {parts}."
    elif unchanged:
        found = sorted({_title(cause) for names in unchanged.values() for cause in names})
        conclusion = (
            f"Systematic errors were found ({', '.join(found)}), but none points to a setting "
            "that tuning can change, so tuning runs its usual search."
        )
    else:
        conclusion = (
            "Verified errors stayed within random variation, so tuning runs its usual search. "
            "Incorrect predictions alone are not treated as a learnable cause."
        )
    return {
        "evidence": evidence,
        "causes": causes_by_family,
        "adjustments": adjustments,
        "not_learnable": {key: sorted(value) for key, value in sorted(unchanged.items())},
        "conclusion": conclusion,
    }


def adaptation(run: dict, models: dict[str, dict], decision: dict | None = None) -> dict:
    """What one cycle adapted, from its stored record: the Phase 6B overview."""
    details = run["details"]
    drift = details.get("drift") or {}
    changes = details.get("model_changes") or {}
    trained = [models[model_id] for model_id in details.get("models", []) if model_id in models]
    window = (
        f"the {drift['rounds_since_change']:,} rounds since the number shares changed"
        if drift.get("changed")
        else "every training round; no change in number shares was found"
    )
    calibration: dict[str, int] = {}
    for row in trained:
        method = (row["settings"] or {}).get("calibration")
        if method:
            calibration[method] = calibration.get(method, 0) + 1
    return {
        "cycle": run["cycle"],
        "cause": run["cause"],
        "error_learning": details.get("error_learning"),
        "early_checks": details.get("early_checks"),
        "training_window": window,
        "feature_changes": {
            model_id: {
                "added": len(change["features_added"]),
                "removed": len(change["features_removed"]),
            }
            for model_id, change in changes.items()
            if change.get("features_added") or change.get("features_removed")
        },
        "calibration": dict(sorted(calibration.items())),
        "incremental": sorted(
            model_id for model_id, change in changes.items() if change.get("incremental_from")
        ),
        "ensembles": {
            row["model_id"]: row["training_scores"]["members"]
            for row in trained
            if row["training_scores"].get("members")
        },
        "decision": decision
        and {
            key: decision.get(key) for key in ("beats_champion", "beats_equal_chances", "improved")
        },
    }

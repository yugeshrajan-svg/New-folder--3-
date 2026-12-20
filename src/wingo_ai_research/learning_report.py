"""Dashboard data, recommendations and export for the error analysis."""

from __future__ import annotations

import json
import math
from collections.abc import Iterator
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from .adaptive_learning import adaptation
from .database import DatabaseError, HistoryRepository
from .feature_report import interval_text, percent
from .feedback_verification import audit
from .feedback_verification import summary as review_summary
from .learning_errors import CAUSES, FOUND, POSSIBLE, rounds_to_detect
from .learning_metrics import MIN_ROUNDS, TARGETS, chance_baselines, performance, scored
from .learning_models import EQUAL_CHANCES, FAMILIES, MIN_LEVEL, family_of
from .model_registry import ADVANCED, gpu_available, registry_status
from .model_streaks import streak_report, write_streaks
from .monitoring import health, render_health
from .pattern_report import _markdown_table, new_export_folder, number_text
from .research import _atomic_csv, _atomic_text, _json_text
from .research_preview import MODEL_ID as PREVIEW_MODEL
from .research_sequence import SequenceReport, build_sequence
from .self_learning import SelfLearning, times
from .training_jobs import PROFILES, Resources, TrainingFile, job_state

TARGET_TITLES = {"number": "Number", "colour": "Exact colour", "size": "Big/Small"}
DISCLAIMER = (
    "Performance cards show historical simulations. The Model streaks tab also covers live "
    "forecasts. Past accuracy does not establish the probability of "
    "any future result."
)
_CLEAR = 20
_DETECTABLE = 0.02
_EVENTS = {
    "champion_set": "First champion",
    "started": "Training started",
    "resumed": "Training resumed",
    "interrupted": "Training interrupted",
    "abandoned": "Training abandoned",
    "promoted": "Challenger promoted",
    "retained": "Champion kept",
    "rolled_back": "Rolled back",
    "feedback": "Feedback recorded",
    "review": "Error review",
}


def model_title(model_id: str) -> str:
    name, _, version = model_id.rpartition("-v")
    return f"{family_of(name).title} v{version}" if name in {**FAMILIES, **ADVANCED} else model_id


def _names(titles: list[str], trained: int) -> str:
    if len(titles) >= trained:
        return "every trained model"
    if len(titles) > 5:
        return f"{len(titles)} of {trained} trained models"
    return ", ".join(titles)


def reliability(result: dict, *, reference: bool) -> dict:
    """One plain verdict on a set of verified predictions, with the figures behind it."""
    rounds = result["evaluated"]
    if rounds < MIN_ROUNDS:
        return {
            "verdict": "Too few results to judge",
            "detail": f"{rounds} of at least {MIN_ROUNDS} evaluated rounds.",
            "times_better_than_chance": None,
        }
    scores = result["targets"]["number"]
    better = math.exp(min(rounds * (scores["chance_log_loss"] - scores["log_loss"]), 700.0))
    poor = [
        TARGET_TITLES[target]
        for target in TARGETS
        if result["calibration"][target]["p_value"] * len(TARGETS) <= 0.05
    ]
    if reference:
        return {
            "verdict": "Reference: equal chances by definition",
            "detail": "Every other model is measured against this one.",
            "times_better_than_chance": 1.0,
        }
    if better >= _CLEAR:
        verdict = "Lower observed number log loss than equal chances in this simulation"
    elif better <= 1 / _CLEAR:
        verdict = "Worse than equal chances on unseen rounds"
    else:
        verdict = "No better than equal chances so far"
    return {
        "verdict": verdict + (f"; poorly calibrated for {', '.join(poor)}" if poor else ""),
        "detail": f"Across {rounds:,} simulations it fitted the results {times(better)} times as "
        f"well as equal chances. {_CLEAR} is the descriptive reporting threshold.",
        "times_better_than_chance": better,
    }


def _views(learning: SelfLearning, report: dict | None) -> list[dict]:
    """Champion over time, then every family across its versions; one prediction per round."""
    analyses = report["models"] if report else {}
    feedback = learning.store.feedback()
    rows = learning.store.scoring_rows("evaluated_at IS NOT NULL")
    champion = [row for row in rows if row["role"] == "champion"]
    groups = [("champion", "Champion at the time", champion)]
    families = {}
    versions = {}
    for row in rows:
        name, model, period = row["model_name"], row["model_id"], row["period_id"]
        versions.setdefault(model, []).append(row)
        family = families.setdefault(name, {})
        previous = family.get(period)
        if previous is None or int(model.rpartition("-v")[2]) > int(
            previous["model_id"].rpartition("-v")[2]
        ):
            family[period] = row
    groups += [
        (
            name,
            family.title,
            list(families.get(name, {}).values()),
        )
        for name, family in {**FAMILIES, **ADVANCED}.items()
    ]
    groups.extend((model, model_title(model), sample) for model, sample in versions.items())
    views = []
    for key, title, group in groups:
        if group:
            result = performance(scored(group))
            reference = {row["model_name"] for row in group} == {EQUAL_CHANCES}
            views.append(
                {
                    "key": key,
                    "title": title,
                    "performance": result,
                    "reliability": reliability(result, reference=reference),
                    "recent_evaluations": [
                        {
                            key: row[key]
                            for key in (
                                "period_id",
                                "model_id",
                                "predicted_number",
                                "actual_number",
                                "predicted_colour",
                                "actual_colour",
                                "predicted_size",
                                "actual_size",
                            )
                        }
                        for row in reversed(group[-1000:])
                    ],
                    "errors": {
                        "model": model_title(feedback["marker"]["model_id"]),
                        **feedback["analysis"],
                    }
                    if (
                        key == "champion"
                        and feedback
                        and learning.champion()["model_id"] == feedback["marker"]["model_id"]
                    )
                    else next(
                        (
                            {"model": model_title(model_id), **analysis}
                            for model_id, analysis in analyses.items()
                            if model_id
                            == (
                                report["decision"]["champion_id"]
                                if key == "champion"
                                else group[-1]["model_id"]
                            )
                        ),
                        None,
                    ),
                }
            )
    return views


def recommendations(
    sequence: SequenceReport, step, report: dict | None, evaluated_rounds: int
) -> list[dict]:
    """Next research steps, each tied to something measured."""
    items = []

    def add(text: str, reason: str) -> None:
        items.append({"recommendation": text, "reason": reason})

    lost = sum(min(len(segment), MIN_LEVEL) for segment in sequence.segments)
    if step.rounds_needed:
        add(
            f"Import {step.rounds_needed:,} more rounds in unbroken runs.",
            "Every training needs rounds that no earlier decision has used.",
        )
    if sequence.missing_periods:
        add(
            f"Fill the {sequence.missing_periods:,} missing periods if the source still has them.",
            f"Each gap restarts the history; {lost:,} of {len(sequence.items):,} stored rounds "
            "have too little history to evaluate.",
        )
    needed = rounds_to_detect("number", _DETECTABLE)
    if evaluated_rounds < needed:
        add(
            f"Treat accuracy as provisional until about {needed:,} rounds are evaluated.",
            f"That many are needed to notice number accuracy rising from 10% to "
            f"{percent(0.1 + _DETECTABLE)}; {evaluated_rounds:,} are evaluated now.",
        )
    if not report:
        return items
    seen: dict[tuple[str, str], list[str]] = {}
    for model_id, analysis in report["models"].items():
        for finding in analysis["findings"]:
            seen.setdefault((finding["cause"], finding["status"]), []).append(model_title(model_id))
    advice = {
        "pattern_assumption": "Do not build on these patterns: {names}.",
        "overfitting": "Keep the strongest smoothing for {names}.",
        "underfitting": "Compare more flexible settings for {names} on earlier rounds.",
        "training_records": "Do not trust flexible models yet: {names}.",
        "features": "Do not add features; the chosen ones are no better than chance picks.",
        "class_imbalance": "Judge colour by its probabilities, not only by hits.",
        "missing_periods": "Evaluate rounds soon after a gap separately.",
        "distribution_change": "Check the data source and rules around the test period.",
        "calibration": "Do not read the probabilities of {names} literally.",
    }
    learned = [key for key in report["models"] if not key.startswith(f"{EQUAL_CHANCES}-v")]
    for cause, text in advice.items():
        found, possible = seen.get((cause, FOUND), []), seen.get((cause, POSSIBLE), [])
        if found or possible:
            counts = " and ".join(
                f"{status} in {len(names)}"
                for status, names in ((FOUND, found), (POSSIBLE, possible))
                if names
            )
            add(
                text.format(names=_names(found or possible, len(learned))),
                f"{CAUSES[cause]}: {counts} of {len(report['models'])} models.",
            )
    if not report["decision"]["improved"]:
        tried = any(key.rpartition("-v")[0] in ADVANCED for key in report["models"])
        add(
            "Do not expect more model types to help."
            if tried
            else "Do not add more complex models yet.",
            "No model has shown an improvement on unseen rounds that chance cannot explain.",
        )
    return items


def registry(repository: HistoryRepository) -> dict:
    """Which model types take part in the next cycle, with which resources."""
    learning = SelfLearning(repository)
    sequence = build_sequence(repository.fetch_records(), order="period")
    rounds = learning.training_size(sequence)
    resources = Resources(**learning.store.resources())
    file = TrainingFile(repository.path)
    return {
        "training_rounds": rounds,
        "models": registry_status(rounds),
        "resources": {
            **asdict(resources),
            "profiles": {key: profile.title for key, profile in PROFILES.items()},
            "threads": resources.threads,
            "memory_mib": resources.memory_mib,
            "trials": resources.budget.trials,
            "seconds": resources.budget.seconds,
            "device": resources.device,
            "gpu_available": gpu_available(),
        },
        "jobs": file.jobs(10),
        "optimization_trials": file.optimization_history(),
    }


def dashboard(repository: HistoryRepository, *, deep: bool = False) -> dict:
    """Everything the window, the command line and the export show. Only reads.

    ``deep`` also runs the slower health checks at once: the full database
    integrity check and whether every stored feature row is current.
    """
    if not repository.path.is_file():
        raise DatabaseError(f"Database not found: {repository.path}")
    learning = SelfLearning(repository)
    sequence = build_sequence(repository.fetch_records(), order="period")
    step = learning.next_step(sequence)
    champion = learning.champion()
    models, runs = learning.store.models(), learning.store.runs()
    events, reports = learning.store.events(), learning.store.reports()
    latest = next((run for run in reversed(runs) if run["run_id"] in reports), None)
    report = reports[latest["run_id"]] if latest else None
    counts = learning.store.counts()
    views = _views(learning, report)
    registered = registry(repository)
    job = next(iter(registered["jobs"]), None)
    active = sum(row["status"] == "active" for row in registered["models"])
    automatic = learning.store.automatic()
    decisions = {
        event["run_id"]: event for event in events if event["kind"] in ("retained", "promoted")
    }
    history = [
        {
            "cycle": run["cycle"],
            "created_at": decisions[run["run_id"]]["created_at"],
            "challenger": model_title(run["challenger_id"]),
            "result": _EVENTS[decisions[run["run_id"]]["kind"]],
            "reason": decisions[run["run_id"]]["details"]["reason"],
            "accuracy": reports[run["run_id"]].get("accuracy_comparison", {}),
            "previous_number_log_loss": reports[run["run_id"]]["decision"].get("champion_log_loss"),
            "candidate_number_log_loss": reports[run["run_id"]]["decision"].get(
                "challenger_log_loss"
            ),
        }
        for run in reversed(runs)
        if run["run_id"] in decisions and run["run_id"] in reports
    ]
    promoted = {event["model_id"] for event in events if event["kind"] == "promoted"}

    def validation(model_id):
        if models[model_id]["model_name"] == EQUAL_CHANCES:
            return "Equal-chance reference"
        if model_id in promoted:
            return "Passed promotion test"
        if model_id == PREVIEW_MODEL:
            return "Unvalidated research preview"
        return "Unvalidated"

    catalog = [dict(key="champion", title="Champion at the time", status="Historical role")]
    for family in registered["models"]:
        checkpoints = [m for m in models.values() if m["model_name"] == family["name"]]
        eligibility = "Eligible" if family["status"] == "active" else family["status"].capitalize()
        states = ", ".join(dict.fromkeys(validation(m["model_id"]) for m in checkpoints))
        catalog.append(
            dict(
                key=family["name"],
                title=family["title"],
                status=f"{eligibility} · {states or 'No checkpoint'}",
                note=family["note"],
            )
        )
        for m in sorted(checkpoints, key=lambda m: m["model_version"]):
            key = m["model_id"]
            catalog.append(
                dict(
                    key=key,
                    title=model_title(key),
                    status=f"{eligibility} family · {validation(key)}",
                    note=family["note"],
                )
            )
    result = {
        "selector": catalog,
        "streaks": streak_report(learning.store),
        "phase": "Phase 4D · AI training and performance",
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "database": str(repository.path),
        "record_count": len(sequence.items),
        "disclaimer": DISCLAIMER,
        "chronology_verified": sequence.chronology_verified,
        "totals": {
            "rounds": counts["rounds"],
            "predictions": counts["evaluated"],
            "waiting_for_result": counts["predictions"] - counts["evaluated"],
            **{
                target: {
                    "correct": counts[target],
                    "incorrect": counts["evaluated"] - counts[target],
                }
                for target in TARGETS
            },
        },
        "champion": champion and {**champion, "title": model_title(champion["model_id"])},
        "training": {
            "status": step.status,
            "message": step.message,
            "rounds_needed": step.rounds_needed,
            "automatic": automatic,
            "job": job,
            "job_state": job_state(job),
            "last_trained_at": history[0]["created_at"] if history else None,
            "total_models": len(registered["models"]),
            "active_models": active,
            "inactive_models": len(registered["models"]) - active,
            "retrain_every": learning.store.retrain_every(),
            "finished_cycles": len(reports),
        },
        "registry": registered,
        "improvement_history": history,
        "chance_baselines": chance_baselines(),
        "views": views,
        "latest_cycle": latest
        and {
            **{key: latest[key] for key in ("run_id", "cycle", "cause", "created_at")},
            "test_first_period": latest["test_first_period"],
            "test_last_period": latest["test_last_period"],
            "test_rounds": latest["test_rounds"],
            "details": latest["details"],
            **report,
        },
        "models": [
            {
                **{key: value for key, value in row.items() if key != "training_scores"},
                "title": model_title(model_id),
                **{
                    key: row["training_scores"].get(key)
                    for key in ("parameters", "training_log_loss", "tuning_log_loss", "features")
                },
                **{
                    key: row["training_scores"][key]
                    for key in (
                        "overfitted",
                        "calibration_exponent",
                        "members",
                        "seconds",
                        "optimization_key",
                        "training_paths",
                        "ensemble_diversity",
                    )
                    if row["training_scores"].get(key) is not None
                },
            }
            for model_id, row in models.items()
        ],
        "feedback": learning.store.feedback() or None,
        "verification": audit(learning.store),
        "reviews": [review_summary(item) for item in learning.store.reviews(20)],
        "budget": learning.budget(),
        "adaptation": runs
        and adaptation(runs[-1], models, (reports.get(runs[-1]["run_id"]) or {}).get("decision")),
        "events": [
            {
                "created_at": event["created_at"],
                "event": _EVENTS.get(event["kind"], event["kind"]),
                "model": model_title(event["model_id"]) if event["model_id"] else "",
                "details": (
                    f"Scored through period {event['details']['last_period']}."
                    if event["kind"] == "feedback"
                    else event["details"].get("reason")
                    or event["details"].get("conclusion")
                    or event["details"].get("cause", "")
                ),
                "run_id": event["run_id"],
                "model_id": event["model_id"],
            }
            for event in events
            if event["kind"] not in ("review", "check")  # listed under reviews and the budget
        ],
        "recommendations": recommendations(sequence, step, report, counts["rounds"]),
    }
    result["health"] = health(repository, result, learning=learning, deep=deep)
    return result


def summary(report: dict) -> dict:
    """The parts worth printing to a terminal."""
    return {
        **{
            key: report[key]
            for key in ("phase", "database", "record_count", "totals", "champion", "training")
        },
        "models": [
            {
                "model": view["title"],
                "evaluated": view["performance"]["evaluated"],
                "accuracy": {
                    target: view["performance"]["targets"][target]["accuracy"] for target in TARGETS
                },
                "chance": {
                    target: view["performance"]["targets"][target]["chance_rate"]
                    for target in TARGETS
                },
                "number_log_loss": view["performance"]["targets"]["number"]["log_loss"],
                "reliability": view["reliability"]["verdict"],
            }
            for view in report["views"]
        ],
        "advanced_models": {
            row["title"]: f"{row['status']}. {row['note']}"
            for row in report["registry"]["models"]
            if row["minimum_rounds"]
        },
        "recommendations": [item["recommendation"] for item in report["recommendations"]],
        "disclaimer": report["disclaimer"],
        "feedback": report["feedback"],
        "verification": report["verification"],
        "latest_review": next(iter(report["reviews"]), None),
        "error_learning": ((report.get("adaptation") or {}).get("error_learning") or {}).get(
            "conclusion"
        ),
        "health": report.get("health")
        and {
            "status": report["health"]["status"],
            "notifications": report["health"]["notifications"],
        },
        "error_budget": report.get("budget")
        and {key: report["budget"][key] for key in ("champion", "spent", "remaining", "summary")},
        "optimization": {
            "jobs": report["registry"]["jobs"],
            "recent_trials": report["registry"]["optimization_trials"],
            "latest_cycle": report["latest_cycle"],
        },
        **({"artifacts": report["artifacts"]} if "artifacts" in report else {}),
    }


# --- export ------------------------------------------------------------------------------

_PREDICTION_COLUMNS = [
    "period_id",
    "model_name",
    "model_version",
    "role",
    "predicted_number",
    "predicted_colour",
    "predicted_size",
    "actual_number",
    "actual_colour",
    "actual_size",
    "number_correct",
    "colour_correct",
    "colour_included",
    "size_correct",
    "number_probabilities",
    "colour_probabilities",
    "size_probabilities",
    "input_snapshot",
    "error_analysis",
    "past_results",
    "predicted_at",
    "evaluated_at",
    "training_dataset_version",
    "run_id",
]


def _prediction_rows(learning: SelfLearning) -> Iterator[list]:
    for row in learning.store.evaluations():
        yield [
            json.dumps(row[key], separators=(",", ":"))
            if isinstance(row[key], (dict, list))
            else row[key]
            for key in _PREDICTION_COLUMNS
        ]


def _score_rows(views: list[dict]) -> Iterator[list]:
    keys = ("evaluated", "correct", "incorrect", "accuracy", "chance_rate", "p_value")
    losses = ("log_loss", "chance_log_loss", "brier", "chance_brier")
    for view in views:
        for target in TARGETS:
            result = view["performance"]
            for window, scores in (
                ("all", {**result["targets"][target], "complete": True}),
                *((item["window"], item) for item in result["rolling"][target]),
            ):
                yield [
                    view["title"],
                    target,
                    window,
                    scores["complete"],
                    *(scores[key] for key in (*keys, *losses)),
                ]


def _finding_rows(latest: dict | None) -> Iterator[list]:
    for model_id, analysis in (latest["models"] if latest else {}).items():
        for finding in analysis["findings"]:
            yield [
                model_title(model_id),
                finding["title"],
                finding["status"],
                finding["evidence"],
                finding["p_value"],
                finding["adjusted_p_value"],
            ]


def export_learning(repository: HistoryRepository, output_directory: str | Path) -> dict:
    """Write every stored prediction and the dashboard to a new folder, or nothing."""
    report = dashboard(repository)
    learning = SelfLearning(repository)
    store = learning.store
    reports = store.reports()
    events = store.events()
    models = store.models()
    report["training_history"] = [
        {
            **run,
            "validation_report": reports.get(run["run_id"]),
            "adaptation": adaptation(
                run, models, (reports.get(run["run_id"]) or {}).get("decision")
            ),
            "events": [event for event in events if event["run_id"] == run["run_id"]],
        }
        for run in store.runs()
    ]
    report["feedback_history"] = [event for event in events if event["kind"] == "feedback"]
    report["review_history"] = store.reviews()
    report["check_history"] = [event for event in reversed(events) if event["kind"] == "check"]
    report["event_history"] = list(reversed(events))
    report["budget_history"] = learning.budget_history()
    report["verification"] = audit(store, features=True)
    training = TrainingFile(repository.path)
    report["optimization_history"] = training.optimization_history(-1)
    report["training_jobs"] = training.jobs(-1, read_only=True) if training.path.is_file() else []
    with new_export_folder(output_directory, "learning") as (directory, staging):
        report = {
            **report,
            "artifacts": {
                "directory": str(directory),
                **{
                    name.replace(".", "_"): str(directory / name)
                    for name in (
                        "predictions.csv",
                        "scores.csv",
                        "model_streaks.csv",
                        "error_analysis.csv",
                        "training_history.csv",
                        "optimization_trials.csv",
                        "learning_events.csv",
                        "early_checks.csv",
                        "reviews.csv",
                        "model_versions.csv",
                        "training_jobs.csv",
                        "report.json",
                        "report.md",
                    )
                },
            },
        }
        write_streaks(staging / "model_streaks.csv", report["streaks"])
        _atomic_csv(
            staging / "predictions.csv",
            _PREDICTION_COLUMNS,
            _prediction_rows(SelfLearning(repository)),
        )
        _atomic_csv(
            staging / "scores.csv",
            [
                "model",
                "target",
                "last_rounds",
                "window_complete",
                "evaluated",
                "correct",
                "incorrect",
                "accuracy",
                "chance_accuracy",
                "p_value",
                "log_loss",
                "chance_log_loss",
                "brier",
                "chance_brier",
            ],
            _score_rows(report["views"]),
        )
        _atomic_csv(
            staging / "error_analysis.csv",
            ["model", "cause", "verdict", "evidence", "p_value", "adjusted_p_value"],
            _finding_rows(report["latest_cycle"]),
        )
        _atomic_csv(
            staging / "training_history.csv",
            ["time", "event", "model", "details", "run_id", "model_id"],
            (
                [
                    event[key]
                    for key in ("created_at", "event", "model", "details", "run_id", "model_id")
                ]
                for event in report["events"]
            ),
        )
        trial_fields = (
            "search_key",
            "model",
            "created_at",
            "number",
            "status",
            "search",
            "settings",
            "log_loss",
            "brier",
            "macro_log_loss",
            "seconds",
            "cpu_seconds",
            "fold_log_losses",
            "reason",
        )
        _atomic_csv(
            staging / "optimization_trials.csv",
            trial_fields,
            (
                [
                    json.dumps(row.get(key))
                    if isinstance(row.get(key), (list, dict))
                    else row.get(key)
                    for key in trial_fields
                ]
                for row in report["optimization_history"]
            ),
        )
        _write_history(staging, report, models)
        _atomic_text(staging / "report.json", _json_text(report))
        _atomic_text(staging / "report.md", render_learning_report(report))
    return report


def _cell(value):
    return json.dumps(value, default=str) if isinstance(value, (list, dict)) else value


def _write_history(staging: Path, report: dict, models: dict) -> None:
    """The complete learning history: every event, check, review, model version and job."""
    _atomic_csv(
        staging / "learning_events.csv",
        ["id", "created_at", "kind", "model_id", "run_id", "details"],
        (
            [
                event.get("id"),
                event["created_at"],
                event["kind"],
                event["model_id"],
                event["run_id"],
                _cell(event["details"]),
            ]
            for event in report["event_history"]
        ),
    )
    _atomic_csv(
        staging / "early_checks.csv",
        [
            "created_at",
            "champion",
            "after_period",
            "decided",
            "rounds",
            "check",
            "kind",
            "number",
            "tested_rounds",
            "level",
            "p_value",
            "found",
            "last_period",
        ],
        (
            [
                event["created_at"],
                event["model_id"],
                event["details"]["marker"]["after_period"],
                event["details"]["decided"],
                event["details"]["rounds"],
                test["name"],
                test["kind"],
                test["checkpoint"],
                test["rounds"],
                test["level"],
                test["p_value"],
                test["found"],
                test["last_period"],
            ]
            for event in report["check_history"]
            for test in event["details"]["tests"]
        ),
    )
    _atomic_csv(
        staging / "reviews.csv",
        [
            "created_at",
            "model_id",
            "checkpoint",
            "first_period",
            "last_period",
            "rounds",
            "level",
            "excluded",
            "random_variation",
            "systematic",
            "conclusion",
        ],
        (
            [
                review.get("created_at"),
                review["marker"]["model_id"],
                review["marker"]["checkpoint"],
                review["first_period"],
                review["last_period"],
                review["rounds"],
                review["allowance"],
                review["verification"]["excluded"],
                _cell(review["random_variation"]),
                _cell(review["systematic"]),
                review["conclusion"],
            ]
            for review in report["review_history"]
        ),
    )
    _atomic_csv(
        staging / "model_versions.csv",
        [
            "model_id",
            "model_name",
            "model_version",
            "created_at",
            "training_records",
            "training_last_period",
            "training_dataset_version",
            "checkpoint_sha256",
            "settings",
            "training_scores",
        ],
        (
            [
                row["model_id"],
                row["model_name"],
                row["model_version"],
                row["created_at"],
                row["training_records"],
                row["training_last_period"],
                row["training_dataset_version"],
                row["checkpoint_sha256"],
                _cell(row["settings"]),
                _cell(row["training_scores"]),
            ]
            for row in models.values()
        ),
    )
    _atomic_csv(
        staging / "training_jobs.csv",
        [
            "id",
            "created_at",
            "updated_at",
            "state",
            "manual",
            "stage",
            "done",
            "total",
            "command",
            "resources",
            "usage",
            "result",
        ],
        (
            [
                job["id"],
                job["created_at"],
                job["updated_at"],
                job["state"],
                job["manual"],
                job["stage"],
                job["done"],
                job["total"],
                job.get("command"),
                _cell(job["resources"]),
                _cell(job.get("usage")),
                _cell(job.get("result")),
            ]
            for job in report["training_jobs"]
        ),
    )


def _adaptation_lines(summary: dict | None) -> list[str]:
    if not summary:
        return []
    errors, checks = summary["error_learning"], summary["early_checks"]
    lines = [
        f"## Adaptive learning in cycle {summary['cycle']}",
        "",
        f"Started by: {summary['cause']}.",
        "",
        "Learning from errors: "
        + (errors["conclusion"] if errors else "not recorded for cycles before Phase 6B."),
        "",
    ]
    if errors and errors["evidence"]:
        lines += _markdown_table(
            ["Verified source", "Periods", "Level", "Systematic"],
            (
                [
                    f"Review {item['checkpoint']} of {model_title(item['model_id'])}"
                    if item["source"] == "review"
                    else f"Test block of cycle {item['cycle']} ({item['models']} models)",
                    f"{item['first_period']} to {item['last_period']}",
                    number_text(item["level"]),
                    "; ".join(item["systematic"])
                    if item["source"] == "review"
                    else "; ".join(
                        f"{model_title(key)}: {', '.join(value)}"
                        for key, value in item["systematic"].items()
                    ),
                ]
                for item in errors["evidence"]
            ),
        )
    if checks:
        lines += [
            "Early checks on the rounds before the test block. Check j of a champion uses "
            "0.01 / (j (j + 1)) for number shares and the same for its losses; with reviews and "
            "rollback, every automatic alarm about one champion shares a 5% error budget:",
            "",
            *_markdown_table(
                ["Check", "Checkpoint", "Level", "p", "Found"],
                (
                    [
                        test["name"],
                        test["checkpoint"],
                        number_text(test["level"]),
                        number_text(test.get("p_value")),
                        "yes" if test["found"] else "no",
                    ]
                    for test in checks["tests"]
                ),
            ),
        ]
    decision = summary["decision"]
    lines += [
        f"- Training window: {summary['training_window']}.",
        f"- Feature reselection: {len(summary['feature_changes'])} models changed their "
        "selected features.",
        "- Recalibration chosen on tuning rounds: "
        + (", ".join(f"{key} {value}" for key, value in summary["calibration"].items()) or "none")
        + ".",
        "- Incremental updates: "
        + (", ".join(map(model_title, summary["incremental"])) or "none; every model was refitted")
        + ".",
        f"- Ensembles weighted on held-back rounds: {len(summary['ensembles'])}.",
        "- Champion–challenger: "
        + (
            "promoted, because it beat both the champion and equal chances."
            if decision and decision["improved"]
            else "the champion stays, because no challenger beat both it and equal chances "
            "by a statistically meaningful margin."
            if decision
            else "decision pending."
        ),
        "",
    ]
    return lines


def _verification_lines(verification: dict, reviews: list[dict]) -> list[str]:
    from .feedback_verification import describe

    problems = verification["problems"]
    lines = [
        "## Feedback verification and error reviews",
        "",
        f"{verification['evaluated']:,} of {verification['predictions']:,} stored predictions have "
        f"a verified result; {verification['waiting']:,} are waiting. "
        + (describe(problems) if problems else "Every stored evaluation passed its checks."),
        "",
        "A review tests the champion each time another 50 of its rounds are verified. Review k "
        "uses the level 0.02 / (k (k + 1)), its 2% share of the champion's 5% error budget, so "
        "all reviews, early checks and rollbacks of one champion together raise a false alarm at "
        "most 5% of the time.",
        "",
    ]
    if reviews:
        lines += _markdown_table(
            ["Review", "Model", "Rounds", "Last period", "Level", "Verdict"],
            (
                [
                    review["checkpoint"],
                    model_title(review["model_id"]),
                    review["rounds"],
                    review["last_period"],
                    number_text(review["allowance"]),
                    review["conclusion"],
                ]
                for review in reviews
            ),
        )
    return lines


def render_learning_report(report: dict) -> str:
    totals, latest = report["totals"], report["latest_cycle"]
    champion = report["champion"]
    lines = [
        "# Phase 4D AI training and historical performance",
        "",
        f"{report['record_count']:,} stored records. {totals['predictions']:,} evaluated "
        f"predictions on {totals['rounds']:,} rounds.",
        "",
        f"Champion: {champion['title'] if champion else 'none yet'}. "
        f"{report['training']['message']}",
        "",
        report["disclaimer"],
        "",
        "Full histories, matched comparisons and streak distributions are in model_streaks.csv.",
        "",
        "## Historical simulation accuracy",
        "",
        *_markdown_table(
            ["Model", "Target", "Rounds", "Correct", "Accuracy", "95% interval", "Chance", "p"]
            + ["Log loss", "Chance log loss", "Brier"],
            (
                [
                    view["title"],
                    TARGET_TITLES[target],
                    scores["evaluated"],
                    scores["correct"],
                    percent(scores["accuracy"]),
                    interval_text(scores["interval_95"]),
                    percent(scores["chance_rate"]),
                    number_text(scores["p_value"]),
                    number_text(scores["log_loss"], 4),
                    number_text(scores["chance_log_loss"], 4),
                    number_text(scores["brier"], 4),
                ]
                for view in report["views"]
                for target, scores in view["performance"]["targets"].items()
            ),
        ),
        "## Reliability",
        "",
        *_markdown_table(
            ["Model", "Verdict", "Detail"],
            (
                [view["title"], view["reliability"]["verdict"], view["reliability"]["detail"]]
                for view in report["views"]
            ),
        ),
        *_verification_lines(report["verification"], report["reviews"]),
        *_adaptation_lines(report.get("adaptation")),
        *render_health(report.get("health")),
    ]
    if latest:
        lines += [
            f"## Cycle {latest['cycle']}: {latest['cause']}",
            "",
            f"Tested on {latest['test_rounds']:,} rounds, periods {latest['test_first_period']} to "
            f"{latest['test_last_period']}. "
            + next(
                event["details"]
                for event in report["events"]
                if event["event"] in ("Challenger promoted", "Champion kept")
            ),
            "",
        ]
        for model_id, analysis in latest["models"].items():
            lines += [
                f"### {model_title(model_id)}",
                "",
                analysis["conclusion"],
                "",
                *_markdown_table(
                    ["Cause", "Verdict", "Evidence", "Adjusted p"],
                    (
                        [
                            finding["title"],
                            finding["status"],
                            finding["evidence"],
                            number_text(finding["adjusted_p_value"]),
                        ]
                        for finding in analysis["findings"]
                    ),
                ),
            ]
    lines += [
        "## Model types",
        "",
        f"{report['registry']['training_rounds']:,} rounds can be used for the next training.",
        "",
        *_markdown_table(
            ["Model type", "Group", "Minimum rounds", "Status", "Note"],
            (
                [row["title"], row["group"], row["minimum_rounds"], row["status"], row["note"]]
                for row in report["registry"]["models"]
            ),
        ),
        "## What chance alone scores",
        "",
        *_markdown_table(
            ["Definition", "Always naming", "Accuracy", "Log loss", "Brier"],
            (
                [
                    row["definition"],
                    row["naming"],
                    percent(row["accuracy"]),
                    number_text(row["log_loss"], 4),
                    number_text(row["brier"], 4),
                ]
                for row in report["chance_baselines"]
            ),
        ),
        "## Recommended research improvements",
        "",
        *(
            f"{index}. {item['recommendation']} {item['reason']}"
            for index, item in enumerate(report["recommendations"], 1)
        ),
        "",
        "## Training history",
        "",
        *_markdown_table(
            ["Time (UTC)", "Event", "Model", "Details", "Cycle ID", "Model ID"],
            (
                [
                    event[key]
                    for key in ("created_at", "event", "model", "details", "run_id", "model_id")
                ]
                for event in report["events"]
            ),
        ),
    ]
    return "\n".join(lines)

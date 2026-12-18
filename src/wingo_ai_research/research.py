"""Phase 2 validation, descriptive analysis, and offline reference experiments.

No estimator is trained here. Source bytes, collection time, verified event
time, period ordering, and retrospective random results remain distinct.
"""

from __future__ import annotations

import csv
import json
import os
import tempfile
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .backup import BackupError, BackupManager
from .database import HistoryRepository
from .dataset_audit import (
    audit_periods,
    check_classifications,
    classification_issues,
    describe_csv_columns,
    parse_snapshot,
    preserve_source,
    same_result,
)
from .evaluation import PredictionLedger, run_uniform_baseline
from .features import build_features, walk_forward_folds
from .research_sequence import build_sequence
from .service import ImportService
from .statistics import analyze_history


def _json_text(value) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False, default=str) + "\n"


def _atomic_text(path: Path, value: str) -> None:
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="",
            dir=path.parent,
            prefix=".research-",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
            handle.write(value)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _atomic_csv(path: Path, columns: list[str], rows) -> None:
    import io

    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow(columns)
    writer.writerows(rows)
    _atomic_text(path, buffer.getvalue())


def _validation_summary(report) -> dict:
    return {
        "total_rows": report.total_rows,
        "valid_rows": report.valid_rows,
        "invalid_rows": report.invalid_rows,
        "naive_timestamp_rows": report.naive_timestamp_rows,
        "issues": [asdict(issue) for issue in report.issues],
        "issues_truncated": report.issues_truncated,
    }


def analyze_database(
    repository: HistoryRepository,
    *,
    order: str = "event",
    seed: int = 1729,
    output_directory: str | Path | None = None,
    context_window: int = 5,
    source_details: dict | None = None,
) -> dict:
    """Analyze a real database snapshot and save every random-reference result.

    ``order='period'`` must be selected explicitly when true event timestamps
    are unavailable. It is always reported as an unverified ordering proxy.
    Features and random references reset their context at every gap/source.
    """
    repository.initialize()
    records = repository.fetch_records()
    sequence = build_sequence(records, order=order)
    statistics = analyze_history(sequence)
    features = build_features(sequence, lags=3, rolling_window=context_window)
    # This class space is declared by the research profile before outcomes
    # are inspected; it must never expand based on held-out/future labels.
    colours = ("red", "green", "red+violet", "green+violet")
    baseline = run_uniform_baseline(
        sequence, seed=seed, context_window=max(3, context_window), colour_classes=colours
    )
    if baseline.eligible_targets != len(features.rows):
        raise ValueError("Feature and baseline eligibility differ; no evaluation was saved.")
    backups = BackupManager(repository)
    backups.ensure_backup(reason="pre-evaluation", max_age=timedelta(0))
    ledger = PredictionLedger(repository)
    ledger.save_run(baseline)
    predictions = ledger.fetch_predictions(baseline.run_id)
    observed = ledger.summaries(baseline.run_id)
    backup_warning = None
    try:
        backups.ensure_backup(reason="post-evaluation", max_age=timedelta(0))
    except (BackupError, OSError) as exc:
        backup_warning = f"Evaluation saved, but its new backup failed: {exc}"
    folds = walk_forward_folds(features, min_train_size=20, test_size=1)
    output_root = (
        Path(output_directory).expanduser().resolve()
        if output_directory is not None
        else repository.path.parent / "research_reports"
    )
    directory = output_root / f"run_{baseline.run_id}"
    directory.mkdir(parents=True, exist_ok=False)
    status = repository.status()
    remaining = [
        "No trained prediction model has been developed; Phase 3 has not started.",
        "Tests of selected null hypotheses cannot establish randomness or future predictability.",
        "The supplied sample may be incomplete or selected; findings describe observed history.",
    ]
    if not sequence.chronology_verified:
        remaining.append(
            "Verified event chronology is unavailable. Numeric periods are an explicit proxy; "
            "collection timestamps were not treated as event times."
        )
    if sequence.missing_periods:
        remaining.append(
            f"{sequence.missing_periods} interior numeric periods are missing; none were imputed."
        )
    mismatches = classification_issues(records)
    if mismatches:
        remaining.append(
            f"{len(mismatches)} stored rows disagree with the declared standard-0-9 profile. "
            "They were not silently changed; review source rules before modeling."
        )
    if backup_warning:
        remaining.append(backup_warning)
    report = {
        "phase": "Phase 2",
        "created_at": datetime.now(UTC).isoformat(),
        "database": str(repository.path),
        "actual_database_records": status.records,
        "analyzed_records": len(records),
        "latest_completed_period": status.latest_completed_period,
        "source": source_details,
        "database_period_audit": audit_periods(records),
        "stored_classification_mismatches": mismatches,
        "statistics": statistics,
        "feature_preparation": {
            "eligible_rows": len(features.rows),
            "excluded_warmup_rows": features.excluded_warmup_rows,
            "feature_count": len(features.feature_names),
            "feature_names": features.feature_names,
            "lags": features.lags,
            "rolling_window": features.rolling_window,
            "ordering_basis": features.order,
            "chronology_verified": features.chronology_verified,
            "warnings": features.warnings,
            "walk_forward_min_train_rows": 20,
            "walk_forward_folds": [
                {
                    "train_start": fold.train_start,
                    "train_stop": fold.train_stop,
                    "test_start": fold.test_start,
                    "test_stop": fold.test_stop,
                }
                for fold in folds
            ],
            "folds_fit_no_model_or_preprocessor": True,
            "target_and_metadata_columns_are_not_predictors": True,
        },
        "random_baseline": {
            "model_name": baseline.model_name,
            "run_id": baseline.run_id,
            "seed": baseline.seed,
            "source_fingerprint": baseline.source_fingerprint,
            "class_spaces_fixed_before_predictions": baseline.class_spaces,
            "context_window": baseline.context_window,
            "eligible_target_periods": baseline.eligible_targets,
            "stored_predictions": len(predictions),
            "observed_results_from_ledger": observed,
            "interpretation": (
                "Seeded uniform-label reference on known history; every correct/incorrect outcome "
                "is stored. Accuracy is the realized retrospective fraction, not a model score, "
                "verified future probability, or evidence of predictive skill."
            ),
        },
        "remaining_issues": remaining,
        "artifacts": {
            "report_json": str(directory / "report.json"),
            "report_markdown": str(directory / "report.md"),
            "ordered_history_csv": str(directory / "ordered_history.csv"),
            "features_csv": str(directory / "features.csv"),
            "targets_csv": str(directory / "targets.csv"),
            "predictions_csv": str(directory / "random_predictions.csv"),
            "transitions_csv": str(directory / "transitions.csv"),
        },
    }
    try:
        _atomic_csv(
            directory / "ordered_history.csv",
            [
                "period_id",
                "number",
                "colour",
                "size",
                "event_timestamp",
                "collection_timestamp",
                "timestamp_kind",
                "data_source",
                "segment_id",
            ],
            (
                (
                    item.record.period_id,
                    item.record.number,
                    item.record.colour,
                    item.record.size,
                    item.record.timestamp.isoformat()
                    if item.record.timestamp_kind == "event"
                    else "",
                    item.record.collection_timestamp.isoformat()
                    if item.record.collection_timestamp
                    else "",
                    item.record.timestamp_kind,
                    item.record.data_source,
                    item.segment_id,
                )
                for item in sequence.items
            ),
        )
        _atomic_csv(
            directory / "features.csv",
            list(features.feature_names),
            (
                tuple(row.features[column] for column in features.feature_names)
                for row in features.rows
            ),
        )
        _atomic_csv(
            directory / "targets.csv",
            [
                "target_period_id",
                "event_timestamp",
                "event_timestamp_available",
                "segment_id",
                "target_number",
                "target_colour",
                "target_size",
            ],
            (
                (
                    row.target_period_id,
                    row.target_timestamp.isoformat() if row.target_timestamp else "",
                    row.event_timestamp_available,
                    row.segment_id,
                    row.number,
                    row.colour,
                    row.size,
                )
                for row in features.rows
            ),
        )
        columns = [
            "run_id",
            "model_name",
            "target",
            "target_period_id",
            "target_sequence_no",
            "context_end_sequence_no",
            "context_period_ids",
            "predicted_label",
            "actual_label",
            "correct",
        ]
        _atomic_csv(
            directory / "random_predictions.csv",
            columns,
            (
                tuple(
                    json.dumps(row[column]) if column == "context_period_ids" else row[column]
                    for column in columns
                )
                for row in predictions
            ),
        )
        _atomic_csv(
            directory / "transitions.csv",
            [
                "field",
                "from_label",
                "to_label",
                "count",
                "from_support",
                "empirical_conditional_proportion",
            ],
            (
                (
                    field,
                    start,
                    end,
                    count,
                    table["source_support"][start],
                    table["empirical_conditional_proportions"][start][end],
                )
                for field, table in statistics["transitions"].items()
                for start, row in table["counts"].items()
                for end, count in row.items()
            ),
        )
        _atomic_text(directory / "report.json", _json_text(report))
        _atomic_text(directory / "report.md", render_report(report))
    except OSError as exc:
        raise OSError(
            f"Evaluation {baseline.run_id} was saved to SQLite, "
            f"but report publication failed: {exc}"
        ) from exc
    return report


def research_csv(
    path: str | Path,
    repository: HistoryRepository,
    *,
    output_directory: str | Path,
    order: str = "event",
    seed: int = 1729,
    naive_timezone: str = "UTC",
) -> dict:
    """Preserve exact source bytes, check declared rules, merge valid rows, then analyze."""
    root = Path(output_directory).expanduser().resolve()
    snapshot = preserve_source(path, root / "source_backups")
    parsed = parse_snapshot(snapshot, naive_timezone=naive_timezone)
    validated, classification = check_classifications(parsed)
    input_audit = audit_periods(validated.records)
    repository.initialize()
    existing = {record.period_id: record for record in repository.fetch_records()}
    comparison = {"already_identical": 0, "conflicting_with_database": 0, "new_period_ids": 0}
    new_periods = set()
    for record in validated.records:
        if record.period_id not in existing:
            new_periods.add(record.period_id)
        elif same_result(existing[record.period_id], record):
            comparison["already_identical"] += 1
        else:
            comparison["conflicting_with_database"] += 1
    comparison["new_period_ids"] = len(new_periods)
    outcome = ImportService(repository).commit(
        validated, source_name=snapshot.original_path.name, allow_partial=True
    )
    source = {
        **asdict(snapshot),
        "validation": _validation_summary(validated),
        "columns": describe_csv_columns(snapshot),
        "classifications": classification,
        "period_audit": input_audit,
        "comparison_before_import": comparison,
        "import_result": asdict(outcome.insertion),
        "backup_warning": outcome.backup_warning,
        "feature_warning": outcome.feature_warning,
        "learning_warning": outcome.learning_warning,
        "original_file_not_deleted_or_rewritten": True,
    }
    try:
        return analyze_database(
            repository, order=order, seed=seed, output_directory=root, source_details=source
        )
    except (ValueError, OSError, BackupError) as exc:
        _atomic_text(
            root / "import_saved_analysis_incomplete.json",
            _json_text(
                {
                    "source": source,
                    "actual_database_records": repository.count_records(),
                    "analysis_error": str(exc),
                    "analysis_complete": False,
                }
            ),
        )
        raise ValueError(
            f"Valid import saved ({outcome.insertion.inserted} new, "
            f"{outcome.insertion.duplicates} duplicates skipped); analysis incomplete: {exc}"
        ) from exc


def render_report(report: dict) -> str:
    """A compact human report; JSON retains full transition matrices and test details."""
    stats = report["statistics"]
    seq = stats["sequence"]
    source = report.get("source") or {}
    imported = source.get("import_result", {})
    lines = [
        "# Phase 2 historical research report",
        "",
        f"Database: `{report['database']}`",
        "",
        f"Actual stored records: **{report['actual_database_records']}**. "
        f"New records in this import: **{imported.get('inserted', 'not requested')}**. "
        "Duplicate rows rejected in this import: "
        f"**{imported.get('duplicates', 'not requested')}**. "
        f"Conflicts skipped: **{imported.get('conflicts', 'not requested')}**.",
        "",
        f"Missing interior numeric periods: **{seq['missing_periods']}**. "
        f"Contiguous segments: **{seq['segment_count']}**. "
        f"Observed adjacent pairs: **{seq['contiguous_pairs']}**.",
        "",
        f"Ordering basis: **{seq['order']}**. "
        f"Verified event chronology: **{seq['chronology_verified']}**. "
        "No missing outcomes were filled in.",
        "",
    ]
    if source:
        lines.extend(
            [
                f"Source snapshot: `{source['backup_path']}`",
                "",
                f"SHA-256: `{source['sha256']}`",
                "",
                f"Valid rows: {source['validation']['valid_rows']}; "
                f"invalid rows: {source['validation']['invalid_rows']}; "
                f"classification mismatches: {source['classifications']['mismatched_rows']} "
                "against the explicitly declared standard-0-9 profile. "
                "The original file was not edited or deleted.",
                "",
            ]
        )
    lines.extend(
        [
            "## Frequency distributions",
            "",
            "| Number | Count | Sample share |",
            "| --- | ---: | ---: |",
        ]
    )
    for number, value in stats["frequencies"]["number"].items():
        proportion = value["proportion"]
        lines.append(
            f"| {number} | {value['count']} | {proportion:.2%} |"
            if proportion is not None
            else f"| {number} | 0 | unavailable |"
        )
    for name in ("colour", "colour_membership", "size"):
        lines.extend(
            [
                "",
                f"{name}: "
                + ", ".join(
                    f"{label}={value['count']}"
                    for label, value in stats["frequencies"][name].items()
                )
                + ".",
            ]
        )
    hot = stats["hot_cold"]
    lines.extend(
        [
            "",
            f"Hot (most observed): {hot['hot_numbers']} at {hot['hot_count']} each; "
            f"cold (least observed): {hot['cold_numbers']} at {hot['cold_count']} each. "
            "These are historical counts, not recommendations.",
            "",
            f"Longest colour-label streak: {stats['streaks']['colour']['longest']}. "
            f"Longest size streak: {stats['streaks']['size']['longest']}. "
            f"Colour ABAB windows: {stats['patterns']['colour']['ABAB']['count']}; "
            f"AABB windows: {stats['patterns']['colour']['AABB']['count']}. "
            "Windows overlap, with A and B distinct, and never cross a gap.",
            "",
            "Transition tables in report.json contain observed counts and conditional "
            "sample proportions. Unsupported rows contain null values. "
            "They are not verified future prediction probabilities.",
            "",
            "## Statistical checks",
            "",
        ]
    )
    for test in stats["randomness_tests"]["tests"]:
        lines.append(
            f"- {test['id']}: {test['status']}; p={test.get('p_value')}; "
            f"Holm-adjusted p={test.get('holm_adjusted_p_value')}."
        )
    lines.extend(
        [
            "",
            "Failure to reject these limited null hypotheses does not prove randomness. "
            "Sample selection, missing history, and limited test power remain constraints.",
            "",
            "## Model preparation and random references",
            "",
            f"Past-only feature rows: **{report['feature_preparation']['eligible_rows']}**; "
            f"predictor columns: **{report['feature_preparation']['feature_count']}**; "
            f"warm-up exclusions: **{report['feature_preparation']['excluded_warmup_rows']}**. "
            "Features and targets are exported separately. "
            "Fold boundaries are chronological/proxy-ordered, with no shuffling or fitted model.",
            "",
        ]
    )
    for target, values in report["random_baseline"]["observed_results_from_ledger"].items():
        accuracy = values["accuracy"]
        display = f"{accuracy:.2%}" if accuracy is not None else "unavailable"
        lines.append(
            f"- Uniform random {target}: {values['correct']}/{values['total']} correct "
            f"({display}); {values['incorrect']} incorrect, all saved to SQLite."
        )
    lines.extend(
        [
            "",
            f"Seed: {report['random_baseline']['seed']}. "
            "These are actual seeded retrospective random-reference results, not trained-model "
            "accuracy or future outcome probabilities.",
            "",
            "## Remaining issues",
            "",
        ]
    )
    lines.extend(f"- {issue}" for issue in report["remaining_issues"])
    lines.extend(
        [
            "",
            "Phase 2 research operations are implemented. Phase 3 was not started. "
            "Automated test results and source-specific limitations "
            "are documented in VALIDATION.md.",
            "",
        ]
    )
    return "\n".join(lines)

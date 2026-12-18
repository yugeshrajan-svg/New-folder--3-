"""Summaries, checks and exports of the generated features."""

from __future__ import annotations

import csv
from collections import Counter
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path

from .colour import MEMBERSHIPS, colour_streaks, memberships
from .database import DatabaseError, HistoryRepository
from .evaluation import _fingerprint
from .feature_engine import (
    CATALOGUE,
    CATALOGUE_VERSION,
    CONTEXT_LEVELS,
    GROUPS,
    dataset_features,
    decode,
)
from .feature_store import FeatureStore, FeatureStoreError, TrainingSet, distributions
from .feature_verification import DEFAULT_LEVEL, verify_features
from .pattern_report import _markdown_table, new_export_folder, number_text
from .research import _atomic_csv, _atomic_text, _json_text
from .research_sequence import SequenceReport, build_sequence

# About 40 MB of CSV. Beyond this only the checked training set is written by default.
MAX_EXPORT_CELLS = 5_000_000
_TOP_PAIRS = 25


def _training_sets(sequence: SequenceReport) -> list[dict]:
    lengths = [len(segment) for segment in sequence.segments]
    longest = max(lengths, default=0)
    sets = []
    for level in CONTEXT_LEVELS:
        rows = sum(max(length - level, 0) for length in lengths)
        features = len(dataset_features(level))
        if not rows:
            note = (
                f"Empty: needs an unbroken run of {level + 1}; the longest unbroken run is "
                f"{longest}."
            )
        elif rows < 10 * features:
            note = "Far fewer rows than features: a fitted model would mostly learn noise."
        else:
            note = "At least 10 rows per feature."
        sets.append({"past_results": level, "rows": rows, "features": features, "note": note})
    return sets


def _overview(repository: HistoryRepository) -> tuple[dict, SequenceReport]:
    if not repository.path.is_file():
        raise DatabaseError(f"Database not found: {repository.path}")
    records = repository.fetch_records()
    sequence = build_sequence(records, order="period")
    store = FeatureStore(repository)
    groups = Counter(feature.group for feature in CATALOGUE)
    return {
        "phase": "Phase 3B · Feature engineering and statistical research",
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "database": str(repository.path),
        "feature_file": str(store.path),
        "record_count": len(records),
        "history_fingerprint": _fingerprint(sequence.records),
        "up_to_date": store.is_current(),
        "sequence": {
            "order": sequence.order,
            "chronology_verified": sequence.chronology_verified,
            "segment_lengths": [len(segment) for segment in sequence.segments],
            "missing_periods": sequence.missing_periods,
        },
        "features": {
            "total": len(CATALOGUE),
            "catalogue_version": CATALOGUE_VERSION,
            "windows": list(CONTEXT_LEVELS),
            "groups": [
                {"group": name, "description": text, "count": groups[name]}
                for name, text in GROUPS.items()
            ],
        },
        "training_sets": _training_sets(sequence),
        "distributions": distributions(records),
        "colour_streaks": colour_streaks(sequence.segments),
        "update_log": store.log(50),
    }, sequence


def overview(repository: HistoryRepository) -> dict:
    """What exists now. Reads only; it neither refreshes features nor runs checks."""
    return _overview(repository)[0]


def research_repository(
    repository: HistoryRepository,
    *,
    level: int = DEFAULT_LEVEL,
    reorderings: int | None = None,
    seed: int = 1729,
    permutations: int | None = None,
) -> dict:
    """Refresh the features, then check them against chance."""
    if not repository.path.is_file():
        raise DatabaseError(f"Database not found: {repository.path}")
    update = FeatureStore(repository).update(trigger="research", log_unchanged=False)
    if update.status == "failed":
        raise FeatureStoreError(f"Features could not be refreshed: {update.message}")
    report, sequence = _overview(repository)
    report["verification"] = verify_features(
        sequence, level=level, reorderings=reorderings, seed=seed, permutations=permutations
    )
    return report


def _catalogue_rows() -> Iterator[tuple]:
    members = {level: set(dataset_features(level)) for level in CONTEXT_LEVELS}
    for position, feature in enumerate(CATALOGUE):
        used = [str(level) for level in CONTEXT_LEVELS if position in members[level]]
        yield (
            feature.name,
            feature.group,
            feature.context,
            feature.window,
            feature.description,
            " ".join(feature.labels or ()),
            " ".join(used),
        )


def _streak_rows(streaks: dict) -> Iterator[tuple]:
    for definition, runs in (
        ("exact colour", streaks["exact"]["streaks"]),
        *(("includes " + name, value["streaks"]) for name, value in streaks["membership"].items()),
    ):
        for run in runs:
            yield (
                definition,
                run["value"],
                run["length"],
                run["start_period"],
                run["end_period"],
                run["cut_off_by_gap_or_end"],
                run["may_have_started_earlier"],
            )


def _interval_rows(intervals: list[dict]) -> Iterator[tuple]:
    for item in intervals:
        yield (
            item["field"],
            item["label"],
            item["count"],
            item["records"],
            item["share"],
            *(item["interval_95"] or (None, None)),
            *(item["simultaneous_95"] or (None, None)),
            item["reference"],
            item["reference_inside"],
        )


_TEST_KEYS = ("source", "field", "name", "p_value", "adjusted_p_value", "verdict", "reason")
_PAIR_KEYS = (
    "feature",
    "label",
    "outcome",
    "correlation",
    "chance_average",
    "p_value",
    "adjusted_p_value",
    "verdict",
)
_LOG_KEYS = (
    "finished_at",
    "trigger",
    "status",
    "records",
    "new_rows",
    "recalculated_rows",
    "unchanged_rows",
    "removed_rows",
    "duplicates",
    "conflicts",
    "feature_count",
    "duration_seconds",
    "message",
)


def _picked(items: list[dict], keys: tuple[str, ...]) -> Iterator[list]:
    return ([item[key] for key in keys] for item in items)


def _stream_csv(path: Path, columns: list[str], rows: Iterable) -> None:
    """Training sets can be large, so they are written row by row into the working folder."""
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(columns)
        writer.writerows(rows)


def _write_training_set(folder: Path, prepared: TrainingSet) -> None:
    """Features and outcomes go in separate files whose rows line up."""
    stem = f"training_{prepared.level}_past_results"
    _stream_csv(
        folder / f"{stem}_features.csv",
        [feature.name for feature in prepared.features],
        (
            [
                decode(feature, value)
                for feature, value in zip(prepared.features, row.tolist(), strict=True)
            ]
            for row in prepared.values
        ),
    )
    _stream_csv(
        folder / f"{stem}_outcomes.csv",
        [
            "period_id",
            "unbroken_run",
            "outcome_number",
            "outcome_exact_colour",
            "outcome_size",
            *(f"outcome_includes_{member}" for member in MEMBERSHIPS),
        ],
        (
            (
                record.period_id,
                segment_id + 1,
                record.number,
                record.colour,
                record.size,
                *(int(member in memberships(record.colour)) for member in MEMBERSHIPS),
            )
            for record, segment_id in zip(prepared.records, prepared.segment_ids, strict=True)
        ),
    )


def export_features(
    report: dict, repository: HistoryRepository, output_directory: str | Path
) -> dict:
    """Publish the checked report with its training sets, or nothing."""
    store = FeatureStore(repository)
    verification = report["verification"]
    chosen = verification["settings"]["level"]
    # The checked set is loaded first and proves the stored history is the one that was checked.
    prepared = store.training_set(chosen)
    if _fingerprint(prepared.sequence.records) != report["history_fingerprint"]:
        raise FeatureStoreError(
            "The stored history changed after this report was made. Run the checks again."
        )
    sets, cells = [], 0
    for item in sorted(report["training_sets"], key=lambda item: item["past_results"] != chosen):
        size = item["rows"] * item["features"]
        wanted = item["rows"] > 0 and (
            item["past_results"] == chosen or cells + size <= MAX_EXPORT_CELLS
        )
        cells += size if wanted else 0
        sets.append({**item, "exported": wanted})
    sets.sort(key=lambda item: item["past_results"])

    with new_export_folder(output_directory, "features") as (directory, staging):
        report = {**report, "training_sets": sets}
        _atomic_csv(
            staging / "feature_catalogue.csv",
            [
                "feature",
                "group",
                "past_results_needed",
                "window",
                "description",
                "labels",
                "in_training_sets",
            ],
            _catalogue_rows(),
        )
        for item in sets:
            if item["exported"]:
                level = item["past_results"]
                _write_training_set(
                    staging, prepared if level == chosen else store.training_set(level)
                )
        _atomic_csv(
            staging / "colour_streaks.csv",
            [
                "definition",
                "colour",
                "length",
                "start_period",
                "end_period",
                "cut_off_by_gap_or_end",
                "may_have_started_earlier",
            ],
            _streak_rows(report["colour_streaks"]),
        )
        _atomic_csv(
            staging / "confidence_intervals.csv",
            [
                "field",
                "label",
                "count",
                "records",
                "share",
                "low_95",
                "high_95",
                "simultaneous_low_95",
                "simultaneous_high_95",
                "reference_share",
                "reference_inside",
            ],
            _interval_rows(verification["confidence_intervals"]),
        )
        screen = verification["feature_screen"]
        for name, keys, items in (
            ("standard_tests", _TEST_KEYS, verification["standard_tests"]),
            ("feature_screen", _PAIR_KEYS, screen["pairs"]),
            ("update_log", _LOG_KEYS, report["update_log"]),
        ):
            _atomic_csv(staging / f"{name}.csv", list(keys), _picked(items, keys))
        report["artifacts"] = {
            "directory": str(directory),
            "files": sorted([*(p.name for p in staging.iterdir()), "report.json", "report.md"]),
        }
        # Every pair is in feature_screen.csv; the JSON keeps only the strongest.
        report["verification"] = {
            **verification,
            "feature_screen": {**screen, "pairs": screen["pairs"][:_TOP_PAIRS]},
        }
        _atomic_text(staging / "report.json", _json_text(report))
        _atomic_text(staging / "report.md", render_feature_report(report))
    return report


def summary(report: dict) -> dict:
    """The parts worth printing to a terminal; the full detail is in report.json."""
    screen = report["verification"]["feature_screen"]
    return {
        "phase": report["phase"],
        "database": report["database"],
        "record_count": report["record_count"],
        "features_generated": report["features"]["total"],
        "training_sets": report["training_sets"],
        "checks": report["verification"]["summary"],
        "feature_screen": {
            key: screen[key]
            for key in (
                "status",
                "reason",
                "level",
                "rows",
                "features",
                "pairs_tested",
                "pairs_without_enough_variation",
                "unusual",
                "random_reorderings",
                "verdict",
            )
        },
        "warnings": report["verification"]["warnings"],
        "interpretation": report["verification"]["interpretation"],
        "artifacts": report["artifacts"],
    }


def percent(value: float | None) -> str:
    return "—" if value is None else f"{value:.1%}"


def interval_text(interval) -> str:
    return "—" if interval is None else f"{percent(interval[0])} to {percent(interval[1])}"


def streak_summary(streaks: dict) -> list[tuple]:
    """Definition, longest streak and latest streak, one row per definition."""
    current = streaks["exact"]["current"]
    return [
        (
            "Exact colour (identical label)",
            streaks["exact"]["longest"],
            f"{current['value']} x{current['length']}" if current else "—",
        ),
        *(
            (f"Includes {member}", value["longest"], value["current"] or "—")
            for member, value in streaks["membership"].items()
        ),
    ]


def screen_text(screen: dict) -> str:
    if screen["status"] != "performed":
        return f"Feature screen not run. {screen['reason']}"
    return (
        f"{screen['pairs_tested']:,} feature and outcome pairs on {screen['rows']:,} rows with "
        f"{screen['level']} past results: {screen['unusual']:,} unusual after adjusting for all "
        f"pairs. Without that adjustment {screen['unadjusted_below_significance']:,} would have "
        f"looked unusual, against about "
        f"{screen['pairs_tested'] * screen['significance']:,.0f} expected from chance alone."
    )


def render_feature_report(report: dict) -> str:
    verification, seq = report["verification"], report["sequence"]
    screen, baseline = verification["feature_screen"], verification["random_baseline"]
    lines = [
        "# Phase 3B feature research",
        "",
        f"> {verification['interpretation']}",
        "",
        f"Stored records: **{report['record_count']}** in unbroken runs of "
        f"{', '.join(map(str, seq['segment_lengths'])) or 'none'}. Missing periods: "
        f"**{seq['missing_periods']}**. No feature crosses a missing period or a source change. "
        "Order comes from period IDs; event times are unverified.",
        "",
        "## Generated features",
        "",
        f"**{report['features']['total']}** features for each record, using windows of "
        f"{', '.join(map(str, report['features']['windows']))}. A feature is blank until enough "
        "past results exist; nothing is estimated.",
        "",
        *_markdown_table(
            ["Group", "Content", "Features"],
            (
                (item["group"].replace("_", " "), item["description"], item["count"])
                for item in report["features"]["groups"]
            ),
        ),
        "## Training sets",
        "",
        *_markdown_table(
            ["Past results", "Rows", "Features", "Note", "Exported"],
            (
                (
                    item["past_results"],
                    item["rows"],
                    item["features"],
                    item["note"],
                    "yes"
                    if item["exported"]
                    else "no rows"
                    if not item["rows"]
                    else "no, too large to add",
                )
                for item in report["training_sets"]
            ),
        ),
        "Rows have no blanks. Features and outcomes are in separate files whose rows line up.",
        "",
        "## Colour streaks",
        "",
        report["colour_streaks"]["definition"],
        "Number 0 includes red and violet; number 5 includes green and violet.",
        "",
        *_markdown_table(
            ["Definition", "Longest streak", "Latest streak"],
            streak_summary(report["colour_streaks"]),
        ),
        "## Shares with 95% confidence intervals",
        "",
        *_markdown_table(
            ["Field", "Label", "Count", "Share", "95% interval", "All labels together", "Expected"],
            (
                (
                    item["field"].replace("_", " "),
                    item["label"],
                    item["count"],
                    percent(item["share"]),
                    interval_text(item["interval_95"]),
                    interval_text(item["simultaneous_95"]),
                    percent(item["reference"])
                    + (" (outside)" if item["reference_inside"] is False else ""),
                )
                for item in verification["confidence_intervals"]
            ),
        ),
        "'Expected' assumes every number is equally likely and is not a verified game rule. "
        "'Outside' compares it with the 'all labels together' interval.",
        "",
        "## Standard tests (Phase 2 and Phase 3A)",
        "",
        *_markdown_table(
            ["From", "Field", "Test", "p", "Adjusted p", "Result"],
            (
                (
                    item["source"],
                    item["field"],
                    item["name"],
                    number_text(item["p_value"]),
                    number_text(item["adjusted_p_value"]),
                    item["verdict"],
                )
                for item in verification["standard_tests"]
            ),
        ),
        "## Random baseline",
        "",
        *_markdown_table(
            ["Outcome", "Correct", "Accuracy", "95% interval", "Chance rate"],
            (
                (
                    item["target"],
                    f"{item['correct']} of {item['total']}",
                    percent(item["accuracy"]),
                    interval_text(item["interval_95"]),
                    percent(item["chance_rate"]),
                )
                for item in baseline["targets"]
            ),
        ),
        baseline["note"],
        "",
        "## Does any feature relate to the next result?",
        "",
        screen_text(screen),
        "",
    ]
    if screen["pairs"]:
        lines += [
            "Strongest links:",
            "",
            *_markdown_table(
                ["Feature", "Outcome", "Correlation", "p", "Adjusted p", "Result"],
                (
                    (
                        f"{item['feature']}{' = ' + item['label'] if item['label'] else ''}",
                        item["outcome"],
                        f"{item['correlation']:+.3f}",
                        number_text(item["p_value"]),
                        number_text(item["adjusted_p_value"]),
                        item["verdict"],
                    )
                    for item in screen["pairs"][:10]
                ),
            ),
            f"Each comparison used {screen['random_reorderings']} reorderings of the same results "
            "inside each unbroken run, with every feature rebuilt each time.",
            "",
        ]
    lines += [
        "## Recent feature updates",
        "",
        *_markdown_table(
            ["Finished (UTC)", "Cause", "Status", "New", "Recalculated", "Duplicates rejected"],
            (
                (
                    entry["finished_at"],
                    entry["trigger"],
                    entry["status"],
                    entry["new_rows"],
                    entry["recalculated_rows"],
                    entry["duplicates"],
                )
                for entry in report["update_log"][:10]
            ),
        ),
        "## Warnings",
        "",
        f"- {verification['summary']['false_alarm_rule']}",
        *(f"- {warning}" for warning in verification["warnings"]),
        "",
    ]
    return "\n".join(lines)

"""Read stored history, run the pattern analysis, and publish CSV and report files."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from .database import DatabaseError, HistoryRepository
from .pattern_analysis import UNUSUAL, analyze_patterns
from .pattern_windows import FIELDS, WINDOW_SIZES, rolling_columns, rolling_rows
from .research import _atomic_csv, _atomic_text, _json_text
from .research_sequence import SequenceReport, build_sequence

_TABLES = (
    "window_frequencies",
    "window_patterns",
    "rolling_windows",
    "hypotheses",
    "repeating_sequences",
    "dragon_streaks",
    "markov_transitions",
    "bayesian",
    "autocorrelation",
    "entropy",
    "drift",
)
EXPORT_FILES = ("report.json", "report.md", *(f"{name}.csv" for name in _TABLES))


def analyze_repository(
    repository: HistoryRepository, *, order: str = "period", **settings
) -> tuple[dict, SequenceReport]:
    """Analyze stored records through a read-only connection."""
    if not repository.path.is_file():
        raise DatabaseError(f"Database not found: {repository.path}")
    sequence = build_sequence(repository.fetch_records(), order=order)
    report = analyze_patterns(sequence, **settings)
    report["database"] = str(repository.path)
    report["created_at"] = datetime.now(UTC).isoformat()
    return report, sequence


def run_pattern_analysis(
    repository: HistoryRepository, *, output_directory: str | Path, **settings
) -> dict:
    report, sequence = analyze_repository(repository, **settings)
    return export_patterns(report, sequence, output_directory)


def sequence_text(values) -> str:
    """Join labels without dashes or slashes, which spreadsheets read as dates."""
    return " > ".join(str(value) for value in values)


def _window_frequencies(report: dict) -> Iterator[tuple]:
    for window, summary in report["windows"].items():
        status = summary["status"]
        for field in FIELDS:
            for label, value in summary["frequencies"][field].items():
                yield (
                    window,
                    status["label"],
                    status["complete"],
                    status["spans_missing_periods"],
                    summary["start_period"],
                    summary["end_period"],
                    field,
                    label,
                    value["count"],
                    value["proportion"],
                )


def _window_patterns(report: dict) -> Iterator[tuple]:
    for window, summary in report["windows"].items():
        status = summary["status"]
        for field in FIELDS:
            patterns = summary["order_patterns"][field]
            rows = {
                **patterns["shapes"],
                **patterns["block_repeats"],
                **{f"Mirror {name}": count for name, count in patterns["mirrors"].items()},
                "Longest streak": patterns["longest_streak"],
            }
            for name, value in rows.items():
                yield window, status["label"], status["complete"], field, name, value


def _hypotheses(report: dict) -> Iterator[tuple]:
    for item in report["hypotheses"]:
        low, high = item["chance_range_95"] or (None, None)
        yield (
            item["field"],
            item["family"],
            item["name"],
            item["observed"],
            item["expected_by_chance"],
            low,
            high,
            item["support"],
            item["p_value"],
            item["holm_adjusted_p_value"],
            item["verdict"],
            item["reason"],
        )


def _repeating(report: dict) -> Iterator[tuple]:
    for field in FIELDS:
        for width, table in report["repeating_sequences"][field]["by_width"].items():
            for row in table["sequences"]:
                yield (
                    field,
                    width,
                    sequence_text(row["values"]),
                    row["count"],
                    row["expected_if_independent"],
                    table["windows"],
                    row["first_period"],
                    row["last_period"],
                )


def _dragons(report: dict) -> Iterator[tuple]:
    for field in FIELDS:
        for run in report["dragon_streaks"][field]["dragons"]:
            yield (
                field,
                run["value"],
                run["length"],
                run["start_period"],
                run["end_period"],
                run["cut_off_by_gap_or_end"],
                run["may_have_started_earlier"],
            )


def _transitions(report: dict) -> Iterator[tuple]:
    for field in FIELDS:
        for name in ("first_order", "second_order"):
            chain = report["markov"][field][name]
            for row in chain["rows"]:
                for label, count in row["counts"].items():
                    yield (
                        field,
                        chain["order"],
                        sequence_text(row["context"]),
                        label,
                        count,
                        row["support"],
                        row["support_label"],
                        row["proportions"][label],
                    )


def _bayesian(report: dict) -> Iterator[tuple]:
    for field in FIELDS:
        result = report["bayesian"][field]
        for label, row in result["labels"].items():
            yield (
                field,
                label,
                row["count"],
                row["posterior_mean"],
                *row["interval_95"],
                row["reference"],
                row["probability_above_reference"],
                result["bayes_factor_for_reference"],
                result["evidence"],
            )


def _autocorrelation(report: dict) -> Iterator[tuple]:
    for field in FIELDS:
        result = report["autocorrelation"][field]
        for row in result["lags"]:
            low, high = row["chance_range_95"] or (None, None)
            yield field, result["measure"], row["lag"], row["pairs"], row["value"], low, high


def _entropy(report: dict) -> Iterator[tuple]:
    for window, summary in report["windows"].items():
        for field in FIELDS:
            row = summary["entropy"][field]
            yield (
                window,
                summary["status"]["label"],
                field,
                row["records"],
                row["entropy_bits"],
                row["bias_corrected_bits"],
                row["maximum_bits"],
                row["reference_entropy_bits"],
                row["transitions"],
                row["conditional_entropy_bits"],
            )


def _drift(report: dict) -> Iterator[tuple]:
    tests = {item["id"]: item for item in report["hypotheses"]}
    for field in FIELDS:
        for row in report["drift"][field]["windows"]:
            test = tests.get(f"{field}:drift:latest_{row['window']}", {})
            yield (
                field,
                f"latest {row['window']} vs earlier",
                row["recent_records"],
                row["earlier_records"],
                row["share_difference"],
                None,
                test.get("p_value"),
                test.get("holm_adjusted_p_value"),
                test.get("verdict", "not enough data"),
                row["reason"],
            )
        change = report["drift"][field]["change_point"]
        test = tests[f"{field}:drift:change_point"]
        yield (
            field,
            "strongest change point",
            change["records_after"] if change else None,
            change["records_before"] if change else None,
            None,
            change["first_period_after"] if change else None,
            test["p_value"],
            test["holm_adjusted_p_value"],
            test["verdict"],
            test["reason"],
        )


_COLUMNS = {
    "window_frequencies": (
        "window,window_label,complete,spans_missing_periods,start_period,end_period,"
        "field,label,count,share"
    ),
    "window_patterns": "window,window_label,complete,field,pattern,value",
    "hypotheses": (
        "field,family,pattern,observed,expected_by_chance,chance_low_95,chance_high_95,"
        "comparable_positions,p_value,adjusted_p_value,verdict,reason"
    ),
    "repeating_sequences": (
        "field,width,sequence,count,expected_if_independent,windows,"
        "first_start_period,last_start_period"
    ),
    "dragon_streaks": (
        "field,value,length,start_period,end_period,cut_off_by_gap_or_end,may_have_started_earlier"
    ),
    "markov_transitions": (
        "field,order,previous_labels,next_label,count,context_support,support_label,share"
    ),
    "bayesian": (
        "field,label,count,posterior_mean,interval_low_95,interval_high_95,reference_share,"
        "probability_above_reference,bayes_factor_for_reference,evidence"
    ),
    "autocorrelation": "field,measure,lag,pairs,value,chance_low_95,chance_high_95",
    "entropy": (
        "window,window_label,field,records,entropy_bits,bias_corrected_bits,maximum_bits,"
        "reference_entropy_bits,transitions,entropy_after_last_result_bits"
    ),
    "drift": (
        "field,comparison,recent_records,earlier_records,share_difference,change_period,"
        "p_value,adjusted_p_value,verdict,reason"
    ),
}
_ROWS = {
    "window_frequencies": _window_frequencies,
    "window_patterns": _window_patterns,
    "hypotheses": _hypotheses,
    "repeating_sequences": _repeating,
    "dragon_streaks": _dragons,
    "markov_transitions": _transitions,
    "bayesian": _bayesian,
    "autocorrelation": _autocorrelation,
    "entropy": _entropy,
    "drift": _drift,
}


def _rolling_table(sequence: SequenceReport) -> tuple[list[str], Iterator[list]]:
    columns = rolling_columns(sequence)
    return columns, (
        [
            " ".join(map(str, row[column])) if isinstance(row[column], list) else row[column]
            for column in columns
        ]
        for row in rolling_rows(sequence, WINDOW_SIZES)
    )


@contextmanager
def new_export_folder(output_directory: str | Path, prefix: str) -> Iterator[tuple[Path, Path]]:
    """Yield the final and the working folder; publish a complete folder, or nothing."""
    root = Path(output_directory).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    name = f"{prefix}_{datetime.now(UTC):%Y%m%dT%H%M%SZ}_{uuid4().hex[:8]}"
    directory, staging = root / name, root / f".{name}.partial"
    staging.mkdir()
    try:
        yield directory, staging
        staging.rename(directory)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def export_patterns(report: dict, sequence: SequenceReport, output_directory: str | Path) -> dict:
    """Publish a complete new folder, or nothing. Earlier exports are never replaced."""
    with new_export_folder(output_directory, "patterns") as (directory, staging):
        report = {
            **report,
            "artifacts": {
                "directory": str(directory),
                "report_json": str(directory / "report.json"),
                "report_markdown": str(directory / "report.md"),
                **{f"{table}_csv": str(directory / f"{table}.csv") for table in _TABLES},
            },
        }
        for table in _TABLES:
            if table == "rolling_windows":
                columns, rows = _rolling_table(sequence)
            else:
                columns, rows = _COLUMNS[table].split(","), _ROWS[table](report)
            _atomic_csv(staging / f"{table}.csv", columns, rows)
        _atomic_text(staging / "report.json", _json_text(report))
        _atomic_text(staging / "report.md", render_pattern_report(report))
    return report


def summary(report: dict) -> dict:
    """The parts worth printing to a terminal; the full detail is in report.json."""
    return {
        "phase": report["phase"],
        "database": report["database"],
        "record_count": report["record_count"],
        "settings": report["settings"],
        "sequence": report["sequence"],
        "windows": {key: value["status"]["label"] for key, value in report["windows"].items()},
        "hypothesis_summary": report["hypothesis_summary"],
        "unusual_patterns": [
            item["id"] for item in report["hypotheses"] if item["verdict"] == UNUSUAL
        ],
        "warnings": report["warnings"],
        "interpretation": report["interpretation"],
        "artifacts": report["artifacts"],
    }


def number_text(value: float | None, digits: int = 3) -> str:
    if value is None:
        return "—"
    return f"{value:,.0f}" if float(value).is_integer() else f"{value:,.{digits}f}"


def _markdown_table(columns: list[str], rows) -> list[str]:
    return [
        "| " + " | ".join(columns) + " |",
        "| " + " | ".join("---" for _ in columns) + " |",
        *("| " + " | ".join(str(cell) for cell in row) + " |" for row in rows),
        "",
    ]


def render_pattern_report(report: dict) -> str:
    settings, seq = report["settings"], report["sequence"]
    totals = report["hypothesis_summary"]
    lines = [
        "# Phase 3 pattern analysis",
        "",
        f"> {report['interpretation']}",
        "",
        f"Stored records: **{report['record_count']}** in **{seq['segment_count']}** unbroken "
        f"segments (lengths {', '.join(map(str, seq['segment_lengths'])) or 'none'}). "
        f"Missing periods: **{seq['missing_periods']}**. Segments are never joined.",
        "",
        f"Tested: **{totals['tested']}** patterns. Unusual after adjustment: "
        f"**{totals['unusual']}**. Not enough data: **{totals['not_enough_data']}**. "
        f"{settings['random_reorderings']} random reorderings, seed {settings['seed']}.",
        "",
        "## Windows (latest records)",
        "",
        *_markdown_table(
            ["Window", "Status", "Hot", "Cold", "Small / Big"],
            (
                (
                    window,
                    value["status"]["label"],
                    f"{' '.join(map(str, value['hot_cold']['hot_numbers'])) or '—'} "
                    f"({value['hot_cold']['hot_count']}x)",
                    f"{' '.join(map(str, value['hot_cold']['cold_numbers'])) or '—'} "
                    f"({value['hot_cold']['cold_count']}x)",
                    f"{value['frequencies']['size']['small']['count']} / "
                    f"{value['frequencies']['size']['big']['count']}",
                )
                for window, value in report["windows"].items()
            ),
        ),
        "Hot and cold are past counts. In short windows most numbers tie or appear once.",
        "",
        "## Patterns compared with chance",
        "",
        "Chance values come from reordering the same records inside each segment. Drift rows "
        "reorder the whole history because they compare label shares, not adjacent rounds.",
        "",
        *_markdown_table(
            [
                "Field",
                "Pattern",
                "Observed",
                "Chance average",
                "Chance 95%",
                "Adjusted p",
                "Result",
            ],
            (
                (
                    item["field"],
                    item["name"],
                    number_text(item["observed"], 2),
                    number_text(item["expected_by_chance"], 2),
                    " to ".join(number_text(v, 2) for v in item["chance_range_95"])
                    if item["chance_range_95"]
                    else "—",
                    number_text(item["holm_adjusted_p_value"]),
                    item["verdict"],
                )
                for item in report["hypotheses"]
            ),
        ),
        f"## Dragon streaks (length {settings['dragon_length']} or more)",
        "",
    ]
    dragons = list(_dragons(report))
    if dragons:
        lines += _markdown_table(
            ["Field", "Value", "Length", "From", "To", "Cut off by a gap or the end"],
            ((*row[:5], "yes" if row[5] else "no") for row in dragons),
        )
    else:
        lines += ["None in this history.", ""]
    lines += [
        "## Markov chains",
        "",
        *_markdown_table(
            ["Field", "Memory", "Transitions", "Previous-label cases seen", "Well supported"],
            (
                (
                    field,
                    f"last {'result' if chain['order'] == 1 else 'two results'}",
                    chain["transitions"],
                    f"{chain['contexts_observed']} of {chain['contexts_possible']}",
                    sum(row["support_label"] == "supported" for row in chain["rows"]),
                )
                for field in FIELDS
                for chain in (
                    report["markov"][field]["first_order"],
                    report["markov"][field]["second_order"],
                )
            ),
        ),
        *(
            f"- {field}: {report['markov'][field]['memory']['evidence'] or 'not enough data'}."
            for field in FIELDS
        ),
        "",
        "Full matrices are in markov_transitions.csv. Unseen cases are blank, not estimated.",
        "",
        "## Bayesian analysis",
        "",
        *_markdown_table(
            ["Field", "Label", "Count", "Estimated share", "95% interval", "Reference"],
            (
                (
                    field,
                    label,
                    row["count"],
                    f"{row['posterior_mean']:.1%}",
                    f"{row['interval_95'][0]:.1%} to {row['interval_95'][1]:.1%}",
                    f"{row['reference']:.0%}" if row["reference"] is not None else "—",
                )
                for field in FIELDS
                for label, row in report["bayesian"][field]["labels"].items()
            ),
        ),
        *(
            f"- {field}: {report['bayesian'][field]['evidence'] or 'no comparison available'}"
            f" (Bayes factor {number_text(report['bayesian'][field]['bayes_factor_for_reference'])}"
            f")."
            for field in FIELDS
        ),
        "",
        "## Entropy (all history, bits)",
        "",
        *_markdown_table(
            ["Field", "Entropy", "Bias-corrected", "Reference", "Maximum", "After last result"],
            (
                (
                    field,
                    *(
                        number_text(report["entropy"][field][key])
                        for key in (
                            "entropy_bits",
                            "bias_corrected_bits",
                            "reference_entropy_bits",
                            "maximum_bits",
                            "conditional_entropy_bits",
                        )
                    ),
                )
                for field in FIELDS
            ),
        ),
        "'After last result' always looks lower in small samples. The 'Next depends on last "
        "result' rows above show whether the drop is more than chance.",
        "",
        "## Warnings",
        "",
        *(f"- {warning}" for warning in report["warnings"]),
        "",
    ]
    return "\n".join(lines)

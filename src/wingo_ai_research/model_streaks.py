"""Descriptive streaks from recorded forecasts and their matching original results."""

from __future__ import annotations

import csv
import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from itertools import groupby

from .database import HistoryRepository
from .dataset_audit import expected_labels
from .feedback_verification import feature_checks
from .learning_metrics import TARGETS
from .learning_models import EQUAL_CHANCES
from .periods import period_distance
from .research_sequence import build_sequence
from .simulation import SOURCE as SIMULATOR_SOURCE

SIMULATION = "Historical simulation"
PREVIEW = "Live preview ledger (unvalidated)"
CHAMPION = "Live champion estimate"
FULL = "Full history"
MATCHED = "Identical unseen periods"


@dataclass(frozen=True, slots=True)
class Observation:
    period: str
    model: str
    version: int
    family: str
    champion: bool
    hits: tuple[bool, ...]
    comparable: bool


def describe(rows, target):
    """One observed run ends at a gap, checkpoint change, verdict change or sample end."""
    runs = {True: Counter(), False: Counter()}
    previous = None
    verdict = None
    length = right = count = comparable = 0
    first = last = None
    for row in rows:
        hit = row.hits[target]
        if previous and (
            hit != verdict
            or row.model != previous.model
            or period_distance(previous.period, row.period) != 1
        ):
            runs[verdict][length] += 1
            length = 0
        first = first or row.period
        last = row.period
        count += 1
        comparable += row.comparable
        right += hit
        length += 1
        previous, verdict = row, hit
    if length:
        runs[verdict][length] += 1
    result = dict(
        evaluated=count,
        comparable_rounds=comparable,
        correct=right,
        incorrect=count - right,
        accuracy=right / count if count else None,
        first_period=first,
        last_period=last,
        current=("correct" if verdict else "incorrect") if count else None,
        current_length=length if count else None,
    )
    for flag, label in [(True, "correct"), (False, "incorrect")]:
        dist = runs[flag]
        result.update(
            {
                label + "_shortest": min(dist, default=None),
                label + "_longest": max(dist, default=None),
                label + "_average": sum(n * k for n, k in dist.items()) / dist.total()
                if dist
                else None,
                label + "_distribution": dict(sorted(dist.items())),
            }
        )
    return result


def _input_verdicts(
    connection, table, outcomes, stamp, originals, origins, *, diagnostics=None, kinds=None
):
    rows = connection.execute(f"""
        SELECT p.id, p.period_id, p.{stamp} AS predicted_at,
               json_extract(input_snapshot, '$.feature_list') AS feature_list,
               json_extract(input_snapshot, '$.features_sha256') AS features_sha256,
               json_extract(input_snapshot, '$.catalogue_values') AS catalogue_values
        FROM {table} p JOIN {outcomes} o ON o.prediction_id=p.id
    """)
    groups = defaultdict(list)
    for row in rows:
        scope = origins.get(row["period_id"], ())[:2] if table == "preview_forecasts" else ()
        groups[scope].append(dict(row))
    verdicts = {}
    for scope, items in groups.items():
        history = [r for p, r in originals.items() if not scope or origins.get(p, ())[:2] == scope]
        sequence = build_sequence((HistoryRepository._from_row(r) for r in history), order="period")
        stamps = {r["period_id"]: r["imported_at"] for r in history}
        group_diagnostics = [] if diagnostics is not None else None
        group_kinds = [] if kinds is not None else None
        checks = feature_checks(
            items, sequence, stamps, diagnostics=group_diagnostics, difference_kinds=group_kinds
        )
        verdicts.update((item["id"], check) for item, check in zip(items, checks, strict=True))
        if diagnostics is not None:
            diagnostics.update(
                (item["id"], reason) for item, reason in zip(items, group_diagnostics, strict=True)
            )
        if kinds is not None:
            kinds.update((item["id"], kind) for item, kind in zip(items, group_kinds, strict=True))
    return verdicts


def _streams(connection, *, row_log: list | None = None):
    tables = {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    origins = {}
    if {"history_record_origin", "history_receipts"} <= tables:
        origins = {
            p: (s, g or "", t)
            for p, s, g, t in connection.execute(
                "SELECT period_id, source_id, game_id, collected_at FROM history_record_origin "
                "JOIN history_receipts USING(import_run_id)"
            )
        }
    originals = {
        r["period_id"]: r
        for r in connection.execute(
            "SELECT h.*, v.timestamp_kind, v.collection_timestamp FROM results h "
            "LEFT JOIN result_provenance v USING(period_id)"
        )
    }
    models = {
        r["model_id"]: r
        for r in connection.execute(
            "SELECT model_id, model_name, model_version, created_at, training_last_period "
            "FROM learning_models"
        )
    }
    streams = defaultdict(list)
    exclusions = Counter()

    quality = defaultdict(Counter)
    later_import = {}
    earliest = {}
    for period in sorted(originals, key=int, reverse=True):
        original = originals[period]
        scope = origins.get(period, (original["source_name"], "", None))[:2]
        later_import[period] = earliest.get(scope)
        stamp = datetime.fromisoformat(original["imported_at"])
        earliest[scope] = min(earliest.get(scope, stamp), stamp)

    def add(row, evidence, inputs=None, diagnosis=None, kind=None):
        period = row["period_id"]
        original = originals.get(period)
        if original is None:
            exclusions[evidence + " / missing original"] += 1
            return
        model = models[row["model_id"]]
        source, game, collected = origins.get(period, (original["source_name"], "", None))
        trained = model["training_last_period"]
        unseen = model["model_name"] == EQUAL_CHANCES or (trained and int(period) > int(trained))
        hits = tuple(row["predicted_" + t] == original[t] for t in TARGETS)
        if evidence != CHAMPION and any(
            original[t] != row["actual_" + t] or hits[i] != row[t + "_correct"]
            for i, t in enumerate(TARGETS)
        ):
            exclusions[evidence + " / inconsistent outcome"] += 1
            return
        imported = datetime.fromisoformat(original["imported_at"])
        if evidence == SIMULATION:
            issued = datetime.fromisoformat(row["predicted_at"])
            timing = imported < issued <= datetime.fromisoformat(row["evaluated_at"])

        else:
            issued = datetime.fromisoformat(row["estimated_at"])
            origin = origins.get(row["after_period"])
            if not (
                origin
                and collected
                and source == row["source_id"]
                and origin[:2] == (source, game)
                and (evidence == CHAMPION or game == row["game_id"])
                and period_distance(row["after_period"], period) == 1
                and issued < imported
                and issued < datetime.fromisoformat(collected)
                and (
                    original["timestamp_kind"] == "collection"
                    or (
                        original["timestamp_kind"] == "event"
                        and issued < datetime.fromisoformat(original["timestamp"])
                    )
                )
            ):
                exclusions[evidence + " / unconfirmed issuance or origin"] += 1
                return
            timing = datetime.fromisoformat(
                originals[row["after_period"]]["imported_at"]
            ) <= issued and (later_import[period] is None or later_import[period] > issued)
        reasons = []
        if not unseen:
            reasons.append("training cutoff")
        if not timing:
            reasons.append("historical timing" if evidence == SIMULATION else "issue-time history")
        if issued < datetime.fromisoformat(model["created_at"]):
            reasons.append("issued before checkpoint creation")
        if inputs is not None and inputs != "reproduced":
            reasons.append("archived inputs " + inputs)
        quality[evidence].update(reasons)
        comparable = not reasons
        if row_log is not None:
            row_log.append(
                {
                    "evidence": evidence,
                    "prediction_id": row["id"] if "id" in row.keys() else None,
                    "period_id": period,
                    "model_id": row["model_id"],
                    "source_id": source,
                    "game_id": game,
                    "training_cutoff": "training cutoff" in reasons,
                    "timing": "historical timing" in reasons or "issue-time history" in reasons,
                    "issued_before_checkpoint": "issued before checkpoint creation" in reasons,
                    "feature_outcome": inputs,
                    "feature_diagnosis": diagnosis,
                    "feature_difference_kind": kind,
                    "reasons": tuple(reasons),
                    "comparable": bool(comparable),
                }
            )
        ledger = f"Synthetic simulator / {evidence}" if source == SIMULATOR_SOURCE else evidence
        streams[(ledger, source, game)].append(
            Observation(
                period,
                row["model_id"],
                model["model_version"],
                model["model_name"],
                evidence == CHAMPION or (evidence == SIMULATION and row["role"] == "champion"),
                hits,
                bool(comparable),
            )
        )

    columns = ", ".join(f"p.predicted_{t}, o.actual_{t}, o.{t}_correct" for t in TARGETS)
    diagnoses = {} if row_log is not None else None
    kinds = {} if row_log is not None else None
    checks = _input_verdicts(
        connection,
        "learning_predictions",
        "learning_results",
        "predicted_at",
        originals,
        origins,
        diagnostics=diagnoses,
        kinds=kinds,
    )
    for row in connection.execute(
        f"SELECT p.id, p.model_id, p.period_id, p.role, p.predicted_at, o.evaluated_at, {columns} "
        "FROM learning_predictions p JOIN learning_results o ON o.prediction_id=p.id"
    ):
        add(
            row,
            SIMULATION,
            checks[row["id"]],
            diagnoses.get(row["id"]) if diagnoses else None,
            kinds.get(row["id"]) if kinds else None,
        )
    if "preview_forecasts" in tables:
        diagnoses = {} if row_log is not None else None
        kinds = {} if row_log is not None else None
        checks = _input_verdicts(
            connection,
            "preview_forecasts",
            "preview_outcomes",
            "estimated_at",
            originals,
            origins,
            diagnostics=diagnoses,
            kinds=kinds,
        )
        for row in connection.execute(
            "SELECT p.id, p.model_id, p.period_id, p.after_period, p.source_id, p.game_id, "
            f"p.estimated_at, {columns} "
            "FROM preview_forecasts p JOIN preview_outcomes o ON o.prediction_id=p.id"
        ):
            add(
                row,
                PREVIEW,
                checks[row["id"]],
                diagnoses.get(row["id"]) if diagnoses else None,
                kinds.get(row["id"]) if kinds else None,
            )
    if "round_estimates" in tables:
        for row in connection.execute(
            "SELECT p.* FROM round_estimates p JOIN results USING(period_id)"
        ):
            colour, size = expected_labels(row["predicted_number"])
            add({**dict(row), "predicted_colour": colour, "predicted_size": size}, CHAMPION)
    return streams, exclusions, dict(quality)


def _summary_rows(group, stream, scope, cohort):
    evidence, source, game = stream
    for model, sample in group.items():
        for i, target in enumerate(TARGETS):
            yield dict(
                evidence=evidence,
                source=source,
                game=game,
                scope=scope,
                cohort=cohort,
                model=model,
                target=target,
                **describe(sample, i),
            )


def streak_report(store):
    output = []
    cohorts = {}
    exclusions, quality = {}, {}
    if store.exists():
        with store.reader() as connection:
            connection.execute("BEGIN")
            streams, exclusions, quality = _streams(connection)
    else:
        streams = {}
    for stream, rows in streams.items():
        rows.sort(key=lambda r: (int(r.period), r.period, r.version, r.model))
        by_model = defaultdict(list)
        peer_groups = defaultdict(lambda: defaultdict(list))
        for _, period_rows in groupby(rows, key=lambda r: r.period):
            period = list(period_rows)
            newest = {r.family: r for r in period}
            for r in period:
                by_model[r.model].append(r)
                if r.champion:
                    by_model["champion"].append(r)
            for family, r in newest.items():
                by_model[family].append(r)
            peers = tuple(sorted(r.model for r in period if r.comparable))
            if len(peers) >= 2:
                for r in period:
                    if r.comparable:
                        peer_groups[peers][r.model].append(r)

        output.extend(_summary_rows(by_model, stream, FULL, ""))
        for peers, group in peer_groups.items():
            key = f"C{len(cohorts) + 1}"
            cohorts[key] = list(peers)
            output.extend(_summary_rows(group, stream, MATCHED, key))
    return {
        "rows": output,
        "cohorts": cohorts,
        "excluded": dict(exclusions),
        "comparison_exclusions": quality,
    }


def write_streaks(path, report):
    fields = [
        "evidence",
        "source",
        "game",
        "scope",
        "cohort",
        "peer_models",
        "model",
        "target",
        *describe([], 0),
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in report["rows"]:
            writer.writerow(
                {
                    **{k: json.dumps(v) if isinstance(v, dict) else v for k, v in row.items()},
                    "peer_models": ", ".join(report["cohorts"].get(row["cohort"], [])),
                }
            )

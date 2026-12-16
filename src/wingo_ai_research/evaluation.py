"""Reproducible offline random references and an append-only prediction ledger.

These baselines are reference experiments, not trained models or forecasts.
Accuracy is computed only from predictions actually made against known history.
No model score or asserted outcome probability is produced or persisted.
"""

from __future__ import annotations

import hashlib
import json
import random
import re
import sqlite3
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from .domain import COLOURS, ResultRecord

if TYPE_CHECKING:
    from .database import HistoryRepository
    from .research_sequence import SequenceReport

MODEL_NAME = "uniform_random"
TARGETS = ("number", "colour", "size")
_PERIOD = re.compile(r"[0-9]{1,64}\Z")
_LEDGER_VERSION = "1"


@dataclass(frozen=True, slots=True)
class OfflinePrediction:
    run_id: str
    model_name: str
    target: str
    target_period_id: str
    target_sequence_no: int
    context_end_sequence_no: int
    context_period_ids: tuple[str, ...]
    predicted_label: str
    actual_label: str
    correct: bool


@dataclass(frozen=True, slots=True)
class BaselineRun:
    run_id: str
    created_at: datetime
    seed: int
    context_window: int
    chronology_basis: str
    chronology_verified: bool
    source_fingerprint: str
    source_period_ids: tuple[str, ...]
    class_spaces: dict[str, tuple[str, ...]]
    predictions: tuple[OfflinePrediction, ...]

    @property
    def model_name(self) -> str:
        return MODEL_NAME

    @property
    def eligible_targets(self) -> int:
        return len(self.predictions) // len(TARGETS)

    def summaries(self) -> dict[str, dict]:
        """Observed fractions, not a claim about future predictive performance."""
        return _summaries(self.predictions)


def _summaries(predictions: Iterable[OfflinePrediction | dict]) -> dict[str, dict]:
    totals = {target: {"total": 0, "correct": 0} for target in TARGETS}
    for prediction in predictions:
        if isinstance(prediction, dict):
            target, correct = prediction["target"], prediction["correct"]
        else:
            target, correct = prediction.target, prediction.correct
        totals[target]["total"] += 1
        totals[target]["correct"] += int(correct)
    return {
        target: {
            **counts,
            "incorrect": counts["total"] - counts["correct"],
            "accuracy": counts["correct"] / counts["total"] if counts["total"] else None,
        }
        for target, counts in totals.items()
    }


def _fingerprint(records: Iterable[ResultRecord]) -> str:
    payload = [
        {
            "period_id": record.period_id,
            "number": record.number,
            "colour": record.colour,
            "size": record.size,
            "timestamp": record.timestamp.isoformat(timespec="microseconds"),
            "timestamp_kind": record.timestamp_kind,
            "collection_timestamp": record.collection_timestamp.isoformat(timespec="microseconds")
            if record.collection_timestamp
            else None,
            "data_source": record.data_source,
        }
        for record in records
    ]
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode()
    ).hexdigest()


def _spaces(colour_classes: Iterable[str] | None) -> dict[str, tuple[str, ...]]:
    colours = tuple(sorted(COLOURS)) if colour_classes is None else tuple(colour_classes)
    if not colours or len(colours) != len(set(colours)) or any(c not in COLOURS for c in colours):
        raise ValueError(
            "Colour classes must be distinct canonical labels fixed before evaluation."
        )
    return {
        "number": tuple(str(number) for number in range(10)),
        "colour": colours,
        "size": ("small", "big"),
    }


def _period_number(period: str) -> int:
    if not isinstance(period, str) or _PERIOD.fullmatch(period) is None:
        raise ValueError("Prediction periods must contain 1 to 64 ASCII digits.")
    return int(period)


def run_uniform_baseline(
    sequence: SequenceReport,
    *,
    seed: int = 1729,
    context_window: int = 5,
    colour_classes: Iterable[str] | None = None,
) -> BaselineRun:
    """Draw fixed-class labels before reading each eligible target's labels.

    Eligibility requires ``context_window`` immediately preceding observed
    periods in the same supplied sequence segment. The random reference does
    not fit or use those labels, but shares the future model's eligibility.
    Fixed class spaces are never estimated from held-out/future observations.
    One Python ``random.Random(seed)`` stream draws number, colour, then size
    for each target in sequence order. Identical inputs and seed reproduce it.
    ``period`` chronology is an explicit proxy, not verified event chronology.
    """
    from .research_sequence import SequenceReport

    if not isinstance(sequence, SequenceReport):
        raise ValueError("Build a validated SequenceReport before evaluating a baseline.")
    if type(seed) is not int:
        raise ValueError("Seed must be an integer.")
    if type(context_window) is not int or context_window < 1:
        raise ValueError("Context window must be a positive integer.")
    if sequence.order not in {"period", "event"}:
        raise ValueError("Unsupported chronology basis.")
    spaces = _spaces(colour_classes)
    records = tuple(record for segment in sequence.segments for record in segment)
    seen: set[int] = set()
    previous_event = None
    for record in records:
        if not isinstance(record, ResultRecord):
            raise ValueError("Sequence contains an invalid result record.")
        number = _period_number(record.period_id)
        if number in seen:
            raise ValueError("Duplicate or numerically ambiguous source periods are not evaluable.")
        seen.add(number)
        if sequence.order == "event":
            if record.timestamp_kind != "event" or (
                previous_event is not None and record.timestamp <= previous_event
            ):
                raise ValueError(
                    "Event baseline needs distinct, strictly ordered event timestamps."
                )
            previous_event = record.timestamp
    run_id = str(uuid.uuid4())
    rng = random.Random(seed)
    predictions: list[OfflinePrediction] = []
    offset = 0
    for segment in sequence.segments:
        for before, after in zip(segment, segment[1:], strict=False):
            if int(after.period_id) != int(before.period_id) + 1:
                raise ValueError("A baseline segment must not cross a missing period.")
        for index in range(context_window, len(segment)):
            record = segment[index]
            context = tuple(r.period_id for r in segment[index - context_window : index])
            # Generate every label first; no held-out target label influences RNG.
            predicted = {target: rng.choice(spaces[target]) for target in TARGETS}
            for target in TARGETS:
                actual = str(getattr(record, target))
                predictions.append(
                    OfflinePrediction(
                        run_id=run_id,
                        model_name=MODEL_NAME,
                        target=target,
                        target_period_id=record.period_id,
                        target_sequence_no=offset + index,
                        context_end_sequence_no=offset + index - 1,
                        context_period_ids=context,
                        predicted_label=predicted[target],
                        actual_label=actual,
                        correct=predicted[target] == actual,
                    )
                )
        offset += len(segment)
    return BaselineRun(
        run_id=run_id,
        created_at=datetime.now(UTC),
        seed=seed,
        context_window=context_window,
        chronology_basis=sequence.order,
        chronology_verified=sequence.chronology_verified,
        source_fingerprint=_fingerprint(records),
        source_period_ids=tuple(record.period_id for record in records),
        class_spaces=spaces,
        predictions=tuple(predictions),
    )


class PredictionLedger:
    """Append complete, verified offline runs without modifying core schema 2."""

    def __init__(self, repository: HistoryRepository):
        self.repository = repository

    def _connect(self, *, readonly: bool = False) -> sqlite3.Connection:
        mode = "ro" if readonly else "rw"
        connection = sqlite3.connect(
            f"{self.repository.path.as_uri()}?mode={mode}", uri=True, timeout=5
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection

    def initialize(self) -> None:
        self.repository.initialize()
        connection = self._connect()
        try:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                present = {
                    row[0]
                    for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name IN "
                        "('research_evaluation_meta','research_evaluation_runs',"
                        "'research_evaluation_predictions')"
                    )
                }
                if present:
                    if len(present) != 3:
                        raise ValueError("Incomplete or unsupported research evaluation schema.")
                    version = connection.execute(
                        "SELECT value FROM research_evaluation_meta WHERE key='schema_version'"
                    ).fetchone()
                    if version is None or version[0] != _LEDGER_VERSION:
                        raise ValueError("Unsupported research evaluation schema version.")
                    return
                connection.execute(
                    "CREATE TABLE research_evaluation_meta "
                    "(key TEXT PRIMARY KEY, value TEXT NOT NULL)"
                )
                connection.execute(
                    "INSERT INTO research_evaluation_meta VALUES ('schema_version', ?)",
                    (_LEDGER_VERSION,),
                )
                connection.execute("""CREATE TABLE research_evaluation_runs (
                    run_id TEXT PRIMARY KEY,
                    model_name TEXT NOT NULL CHECK(model_name='uniform_random'),
                    created_at TEXT NOT NULL,
                    seed TEXT NOT NULL,
                    context_window INTEGER NOT NULL CHECK(context_window > 0),
                    chronology_basis TEXT NOT NULL CHECK(chronology_basis IN ('period','event')),
                    chronology_verified INTEGER NOT NULL CHECK(chronology_verified IN (0,1)),
                    source_fingerprint TEXT NOT NULL,
                    source_period_ids TEXT NOT NULL,
                    class_spaces TEXT NOT NULL
                )""")
                connection.execute("""CREATE TABLE research_evaluation_predictions (
                    id INTEGER PRIMARY KEY,
                    run_id TEXT NOT NULL REFERENCES research_evaluation_runs(run_id),
                    model_name TEXT NOT NULL CHECK(model_name='uniform_random'),
                    target TEXT NOT NULL CHECK(target IN ('number','colour','size')),
                    target_period_id TEXT NOT NULL,
                    target_sequence_no INTEGER NOT NULL CHECK(target_sequence_no > 0),
                    context_end_sequence_no INTEGER NOT NULL
                        CHECK(context_end_sequence_no >= 0
                              AND context_end_sequence_no < target_sequence_no),
                    context_period_ids TEXT NOT NULL,
                    predicted_label TEXT NOT NULL,
                    actual_label TEXT NOT NULL,
                    correct INTEGER NOT NULL CHECK(correct IN (0,1)),
                    CHECK(correct = (predicted_label = actual_label)),
                    UNIQUE(run_id,target,target_period_id)
                )""")
        finally:
            connection.close()

    def _validate_run(self, run: BaselineRun, records: dict[str, ResultRecord]) -> None:
        if not isinstance(run, BaselineRun):
            raise ValueError("Only a complete BaselineRun can be persisted.")
        if not isinstance(run.run_id, str) or str(uuid.UUID(run.run_id)) != run.run_id:
            raise ValueError("Run ID must be a canonical UUID.")
        if (
            not isinstance(run.created_at, datetime)
            or run.created_at.tzinfo is None
            or run.created_at.utcoffset() is None
            or type(run.seed) is not int
            or type(run.context_window) is not int
            or run.context_window < 1
            or run.chronology_basis not in {"event", "period"}
            or type(run.chronology_verified) is not bool
            or run.chronology_verified != (run.chronology_basis == "event")
        ):
            raise ValueError("Invalid offline run metadata.")
        if run.class_spaces != _spaces(run.class_spaces.get("colour")):
            raise ValueError("Offline class spaces must be fixed canonical label spaces.")
        source = []
        numeric_ids = set()
        for period in run.source_period_ids:
            numeric_id = _period_number(period)
            if period not in records or numeric_id in numeric_ids:
                raise ValueError("Source history is absent, duplicated, or numerically ambiguous.")
            numeric_ids.add(numeric_id)
            source.append(records[period])
        if _fingerprint(source) != run.source_fingerprint:
            raise ValueError("Source history changed after the offline run was evaluated.")
        positions = {period: index for index, period in enumerate(run.source_period_ids)}
        seen = set()
        target_groups: dict[str, set[str]] = {}
        for prediction in run.predictions:
            if not isinstance(prediction, OfflinePrediction):
                raise ValueError("Every evaluation row must be an OfflinePrediction.")
            if (
                prediction.run_id != run.run_id
                or prediction.model_name != MODEL_NAME
                or prediction.target not in TARGETS
                or type(prediction.correct) is not bool
                or prediction.correct != (prediction.predicted_label == prediction.actual_label)
                or prediction.predicted_label not in run.class_spaces[prediction.target]
            ):
                raise ValueError("Invalid prediction identity, label, or correctness flag.")
            target_number = _period_number(prediction.target_period_id)
            if (
                type(prediction.target_sequence_no) is not int
                or type(prediction.context_end_sequence_no) is not int
                or prediction.target_sequence_no != positions.get(prediction.target_period_id)
                or prediction.context_end_sequence_no != prediction.target_sequence_no - 1
                or len(prediction.context_period_ids) != run.context_window
                or prediction.target_sequence_no < run.context_window
                or tuple(
                    run.source_period_ids[
                        prediction.target_sequence_no
                        - run.context_window : prediction.target_sequence_no
                    ]
                )
                != prediction.context_period_ids
            ):
                raise ValueError("Prediction context must precede its target in sequence order.")
            context_numbers = [_period_number(period) for period in prediction.context_period_ids]
            if context_numbers != list(range(target_number - run.context_window, target_number)):
                raise ValueError("Prediction context crosses a missing or future period.")
            actual = records[prediction.target_period_id]
            if prediction.actual_label != str(getattr(actual, prediction.target)):
                raise ValueError("Actual labels must match the persisted historical result.")
            if run.chronology_basis == "event":
                context_records = [records[period] for period in prediction.context_period_ids]
                sequence = [*context_records, actual]
                if any(record.timestamp_kind != "event" for record in sequence) or any(
                    left.timestamp >= right.timestamp
                    for left, right in zip(sequence, sequence[1:], strict=False)
                ):
                    raise ValueError("Event contexts must contain strictly past event timestamps.")
            identity = (prediction.target, prediction.target_period_id)
            if identity in seen:
                raise ValueError("Duplicate prediction in offline run.")
            seen.add(identity)
            target_groups.setdefault(prediction.target_period_id, set()).add(prediction.target)
        if any(group != set(TARGETS) for group in target_groups.values()):
            raise ValueError("A complete run must preserve every target's reference prediction.")

    def save_run(self, run: BaselineRun) -> str:
        """Validate against persisted history; atomically append all outcomes."""
        if not isinstance(run, BaselineRun):
            raise ValueError("Only a complete BaselineRun can be persisted.")
        self.initialize()
        # The writer lock is acquired before validating source state, so another
        # process cannot replace labels between validation and persistence.
        connection = self._connect()
        try:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                records = {record.period_id: record for record in self.repository.fetch_records()}
                self._validate_run(run, records)
                connection.execute(
                    "INSERT INTO research_evaluation_runs VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (
                        run.run_id,
                        MODEL_NAME,
                        run.created_at.astimezone(UTC).isoformat(),
                        str(run.seed),
                        run.context_window,
                        run.chronology_basis,
                        int(run.chronology_verified),
                        run.source_fingerprint,
                        json.dumps(run.source_period_ids),
                        json.dumps(run.class_spaces),
                    ),
                )
                connection.executemany(
                    """INSERT INTO research_evaluation_predictions
                       (run_id,model_name,target,target_period_id,target_sequence_no,
                        context_end_sequence_no,context_period_ids,predicted_label,actual_label,correct)
                       VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    [
                        (
                            prediction.run_id,
                            prediction.model_name,
                            prediction.target,
                            prediction.target_period_id,
                            prediction.target_sequence_no,
                            prediction.context_end_sequence_no,
                            json.dumps(prediction.context_period_ids),
                            prediction.predicted_label,
                            prediction.actual_label,
                            int(prediction.correct),
                        )
                        for prediction in run.predictions
                    ],
                )
        finally:
            connection.close()
        return run.run_id

    def fetch_predictions(self, run_id: str) -> list[dict]:
        connection = self._connect(readonly=True)
        try:
            rows = connection.execute(
                "SELECT * FROM research_evaluation_predictions WHERE run_id=? "
                "ORDER BY target_sequence_no,id",
                (run_id,),
            )
            result = []
            for row in rows:
                item = dict(row)
                item["context_period_ids"] = json.loads(item["context_period_ids"])
                item["correct"] = bool(item["correct"])
                result.append(item)
            return result
        finally:
            connection.close()

    def summaries(self, run_id: str) -> dict[str, dict]:
        return _summaries(self.fetch_predictions(run_id))

    def list_runs(self, limit: int = 100) -> list[dict]:
        if type(limit) is not int or not 0 <= limit <= 10_000:
            raise ValueError("Run limit must be an integer between 0 and 10000.")
        connection = self._connect(readonly=True)
        try:
            rows = connection.execute(
                "SELECT * FROM research_evaluation_runs ORDER BY created_at DESC,run_id LIMIT ?",
                (limit,),
            )
            result = []
            for row in rows:
                item = dict(row)
                item["seed"] = int(item["seed"])
                item["chronology_verified"] = bool(item["chronology_verified"])
                item["source_period_ids"] = json.loads(item["source_period_ids"])
                item["class_spaces"] = json.loads(item["class_spaces"])
                result.append(item)
            return result
        finally:
            connection.close()

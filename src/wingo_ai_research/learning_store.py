"""Permanent record of models, simulated predictions, results and training history.

The tables sit in the history database so that every backup contains them.
Rows can be added but never changed, deleted or replaced: triggers refuse it,
including ``INSERT OR REPLACE``, which skips delete triggers by default. The
core schema is untouched.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

from .database import DatabaseError, HistoryRepository
from .learning_models import CheckpointError, Model

_VERSION = "1"
_JSON = {
    "settings",
    "training_scores",
    "details",
    "report",
    "input_snapshot",
    "number_probabilities",
    "colour_probabilities",
    "size_probabilities",
    "error_analysis",
}
ROLES = ("champion", "previous_champion", "challenger", "reference")
_TABLES = {
    "learning_models": """(
        model_id TEXT PRIMARY KEY NOT NULL,
        model_name TEXT NOT NULL,
        model_version INTEGER NOT NULL CHECK(model_version > 0),
        created_at TEXT NOT NULL,
        settings TEXT NOT NULL,
        training_dataset_version TEXT NOT NULL,
        training_records INTEGER NOT NULL,
        training_last_period TEXT,
        training_scores TEXT NOT NULL,
        checkpoint TEXT NOT NULL,
        checkpoint_sha256 TEXT NOT NULL,
        UNIQUE(model_name, model_version)
    )""",
    "learning_runs": """(
        run_id TEXT PRIMARY KEY NOT NULL,
        cycle INTEGER NOT NULL CHECK(cycle > 0),
        created_at TEXT NOT NULL,
        cause TEXT NOT NULL,
        dataset_version TEXT NOT NULL,
        test_first_period TEXT NOT NULL,
        test_last_period TEXT NOT NULL,
        test_rounds INTEGER NOT NULL CHECK(test_rounds > 0),
        champion_id TEXT NOT NULL REFERENCES learning_models(model_id),
        challenger_id TEXT NOT NULL REFERENCES learning_models(model_id),
        details TEXT NOT NULL
    )""",
    "learning_predictions": """(
        id INTEGER PRIMARY KEY,
        run_id TEXT REFERENCES learning_runs(run_id),
        role TEXT NOT NULL
            CHECK(role IN ('champion','previous_champion','challenger','reference')),
        model_id TEXT NOT NULL REFERENCES learning_models(model_id),
        period_id TEXT NOT NULL,
        past_results INTEGER NOT NULL CHECK(past_results >= 0),
        input_snapshot TEXT NOT NULL,
        number_probabilities TEXT NOT NULL,
        colour_probabilities TEXT NOT NULL,
        size_probabilities TEXT NOT NULL,
        predicted_number INTEGER NOT NULL CHECK(predicted_number BETWEEN 0 AND 9),
        predicted_colour TEXT NOT NULL,
        predicted_size TEXT NOT NULL CHECK(predicted_size IN ('small','big')),
        predicted_at TEXT NOT NULL,
        UNIQUE(model_id, period_id)
    )""",
    "learning_results": """(
        prediction_id INTEGER PRIMARY KEY NOT NULL REFERENCES learning_predictions(id),
        actual_number INTEGER NOT NULL,
        actual_colour TEXT NOT NULL,
        actual_size TEXT NOT NULL,
        number_correct INTEGER NOT NULL CHECK(number_correct IN (0,1)),
        colour_correct INTEGER NOT NULL CHECK(colour_correct IN (0,1)),
        colour_included INTEGER NOT NULL CHECK(colour_included IN (0,1)),
        size_correct INTEGER NOT NULL CHECK(size_correct IN (0,1)),
        error_analysis TEXT NOT NULL,
        evaluated_at TEXT NOT NULL
    )""",
    "learning_reports": """(
        run_id TEXT PRIMARY KEY NOT NULL REFERENCES learning_runs(run_id),
        created_at TEXT NOT NULL,
        report TEXT NOT NULL
    )""",
    "learning_events": """(
        id INTEGER PRIMARY KEY,
        created_at TEXT NOT NULL,
        kind TEXT NOT NULL,
        run_id TEXT REFERENCES learning_runs(run_id),
        model_id TEXT REFERENCES learning_models(model_id),
        details TEXT NOT NULL
    )""",
}
# An existing row with any of these keys blocks an insert, so REPLACE cannot remove it.
_KEYS = {
    "learning_models": "model_id=NEW.model_id OR "
    "(model_name=NEW.model_name AND model_version=NEW.model_version)",
    "learning_runs": "run_id=NEW.run_id",
    "learning_predictions": "id=NEW.id OR (model_id=NEW.model_id AND period_id=NEW.period_id)",
    "learning_results": "prediction_id=NEW.prediction_id",
    "learning_reports": "run_id=NEW.run_id",
    "learning_events": "id=NEW.id",
}
_RESULT_CHECK = """CREATE TRIGGER learning_results_match BEFORE INSERT ON learning_results
    WHEN NOT EXISTS (
        SELECT 1 FROM learning_predictions p JOIN results r ON r.period_id = p.period_id
        WHERE p.id = NEW.prediction_id
          AND r.number = NEW.actual_number
          AND r.colour = NEW.actual_colour
          AND r.size = NEW.actual_size
          AND NEW.number_correct = (p.predicted_number = r.number)
          AND NEW.colour_correct = (p.predicted_colour = r.colour)
          AND NEW.size_correct = (p.predicted_size = r.size)
    )
    BEGIN SELECT RAISE(ABORT, 'result does not match the prediction and stored history'); END"""
_VIEW = """CREATE VIEW learning_evaluations AS
    SELECT p.id, p.period_id, m.model_name, m.model_version, p.model_id, p.role, p.run_id,
           p.past_results, p.input_snapshot, p.predicted_number, p.predicted_colour,
           p.predicted_size, p.number_probabilities, p.colour_probabilities,
           p.size_probabilities, r.actual_number, r.actual_colour, r.actual_size,
           r.number_correct, r.colour_correct, r.colour_included, r.size_correct,
           p.predicted_at, r.evaluated_at, r.error_analysis, m.training_dataset_version
    FROM learning_predictions p
    JOIN learning_models m ON m.model_id = p.model_id
    LEFT JOIN learning_results r ON r.prediction_id = p.id"""


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def _encode(row: dict) -> dict:
    return {
        key: json.dumps(value, separators=(",", ":"), allow_nan=False) if key in _JSON else value
        for key, value in row.items()
    }


def _decode(row: sqlite3.Row) -> dict:
    return {
        key: json.loads(row[key]) if key in _JSON and row[key] is not None else row[key]
        for key in row.keys()  # noqa: SIM118 - sqlite3.Row iterates over values
    }


def _insert(connection: sqlite3.Connection, table: str, row: dict) -> int:
    if (
        table == "learning_results"
        and connection.execute(
            "SELECT 1 FROM learning_results WHERE prediction_id=?", (row["prediction_id"],)
        ).fetchone()
    ):
        return row["prediction_id"]  # already matched, for example by an import meanwhile
    encoded = _encode(row)
    columns = ",".join(encoded)
    marks = ",".join("?" * len(encoded))
    return connection.execute(
        f"INSERT INTO {table} ({columns}) VALUES ({marks})", tuple(encoded.values())
    ).lastrowid


class LearningStore:
    def __init__(self, repository: HistoryRepository):
        self.repository = repository

    def exists(self) -> bool:
        if not self.repository.path.is_file():
            return False
        with self._open("ro") as connection:
            return self._ready(connection)

    @contextmanager
    def _open(self, mode: str) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(
            f"{self.repository.path.as_uri()}?mode={mode}", uri=True, timeout=30
        )
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            yield connection
        finally:
            connection.close()

    @staticmethod
    def _ready(connection: sqlite3.Connection) -> bool:
        """False before first use; refuses tables this version did not make."""
        present = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'learning\\_%' "
                "ESCAPE '\\'"
            )
        }
        if not present:
            return False
        if present == {*_TABLES, "learning_meta"}:
            row = connection.execute(
                "SELECT value FROM learning_meta WHERE key='version'"
            ).fetchone()
            if row and row[0] == _VERSION:
                return True
        raise DatabaseError("The learning tables were made by another version; left unchanged.")

    def initialize(self) -> None:
        self.repository.initialize()
        with self._open("rw") as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            if self._ready(connection):
                return
            connection.execute(
                "CREATE TABLE learning_meta (key TEXT PRIMARY KEY NOT NULL, value TEXT NOT NULL)"
            )
            connection.execute("INSERT INTO learning_meta VALUES ('version', ?)", (_VERSION,))
            for table, columns in _TABLES.items():
                connection.execute(f"CREATE TABLE {table} {columns}")
                for action in ("UPDATE", "DELETE"):
                    connection.execute(
                        f"CREATE TRIGGER {table}_no_{action.lower()} BEFORE {action} ON {table} "
                        f"BEGIN SELECT RAISE(ABORT, '{table} rows are permanent'); END"
                    )
                connection.execute(
                    f"CREATE TRIGGER {table}_no_replace BEFORE INSERT ON {table} "
                    f"WHEN EXISTS (SELECT 1 FROM {table} WHERE {_KEYS[table]}) "
                    f"BEGIN SELECT RAISE(ABORT, '{table} row already exists'); END"
                )
            connection.execute(_RESULT_CHECK)
            connection.execute(_VIEW)

    @contextmanager
    def reader(self) -> Iterator[sqlite3.Connection]:
        with self._open("ro") as connection:
            if not self._ready(connection):
                raise DatabaseError("No learning history is stored yet.")
            yield connection

    @contextmanager
    def writer(self) -> Iterator[sqlite3.Connection]:
        """A connection for many short transactions; see ``save``."""
        with self._open("rw") as connection:
            self._ready(connection)
            yield connection

    @staticmethod
    def append(connection: sqlite3.Connection, rows: Iterable[tuple[str, dict]]) -> list[int]:
        return [_insert(connection, table, row) for table, row in rows]

    @staticmethod
    def round_predictions(
        connection: sqlite3.Connection, period: str, models: tuple[str, ...]
    ) -> Iterator[dict]:
        marks = ",".join("?" for _ in models)
        return (
            _decode(row)
            for row in connection.execute(
                f"SELECT * FROM learning_evaluations WHERE period_id=? AND model_id IN ({marks})",
                (period, *models),
            )
        )

    @staticmethod
    def save(connection: sqlite3.Connection, rows: Iterable[tuple[str, dict]]) -> list[int]:
        """Add rows in one transaction that is on disk before this returns."""
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            return LearningStore.append(connection, rows)

    def _select(self, sql: str, values: tuple = ()) -> list[dict]:
        if not self.exists():
            return []
        with self.reader() as connection:
            return [_decode(row) for row in connection.execute(sql, values)]

    # --- settings -------------------------------------------------------------------------

    def preview_mode(self) -> bool:
        rows = self._select("SELECT value FROM learning_meta WHERE key='research_preview'")
        return bool(rows and rows[0]["value"] == "on")

    def set_preview_mode(self, enabled: bool) -> None:
        if type(enabled) is not bool:
            raise ValueError("Research Preview must be enabled or disabled.")
        self.initialize()
        with self.writer() as connection, connection:
            connection.execute(
                "INSERT OR REPLACE INTO learning_meta VALUES ('research_preview', ?)",
                ("on" if enabled else "off",),
            )

    def preview_view(self) -> str:
        """Which predictions the displays show; every view leaves the champion alone."""
        if not self.preview_mode():
            return "champion"
        rows = self._select("SELECT value FROM learning_meta WHERE key='preview_view'")
        return rows[0]["value"] if rows else "selected_features"

    def set_preview_view(self, view: str) -> None:
        if view not in ("champion", "selected_features", "per_category", "both"):
            raise ValueError("Unknown display mode.")
        if view != "champion":
            self.initialize()
            with self.writer() as connection, connection:
                connection.execute(
                    "INSERT OR REPLACE INTO learning_meta VALUES ('preview_view', ?)", (view,)
                )
        self.set_preview_mode(view != "champion")

    def automatic(self) -> bool:
        rows = self._select("SELECT value FROM learning_meta WHERE key='automatic'")
        return not rows or rows[0]["value"] == "on"

    def set_automatic(self, enabled: bool) -> None:
        self.initialize()
        with self.writer() as connection, connection:
            connection.execute(
                "INSERT OR REPLACE INTO learning_meta VALUES ('automatic', ?)",
                ("on" if enabled else "off",),
            )

    def retrain_every(self) -> int:
        rows = self._select("SELECT value FROM learning_meta WHERE key='retrain_every'")
        return int(rows[0]["value"]) if rows else 0

    def set_retrain_every(self, rounds: int) -> None:
        if type(rounds) is not int or (rounds != 0 and not 50 <= rounds <= 1000):
            raise ValueError("Set the retraining interval to 0 (adaptive) or 50–1000 rounds.")
        self.initialize()
        with self.writer() as connection, connection:
            connection.execute(
                "INSERT OR REPLACE INTO learning_meta VALUES ('retrain_every', ?)", (rounds,)
            )

    def resources(self) -> dict:
        """The chosen training resources; empty until someone changes them."""
        rows = self._select("SELECT value FROM learning_meta WHERE key='resources'")
        return json.loads(rows[0]["value"]) if rows else {}

    def set_resources(self, values: dict) -> None:
        self.initialize()
        with self.writer() as connection, connection:
            connection.execute(
                "INSERT OR REPLACE INTO learning_meta VALUES ('resources', ?)",
                (json.dumps(values),),
            )

    # --- reading --------------------------------------------------------------------------

    def evaluations(self, where: str = "1", values: tuple = ()) -> list[dict]:
        """Predictions with their results, in period order; fields match the view."""
        rows = self._select(f"SELECT * FROM learning_evaluations WHERE {where}", values)
        return sorted(rows, key=lambda row: (int(row["period_id"]), row["id"]))

    def scoring_rows(self, where: str, values: tuple = ()) -> list[dict]:
        """Metrics do not need to load the archived feature vectors."""
        columns = (
            "id, period_id, model_id, model_name, role, run_id, past_results, "
            "predicted_number, predicted_colour, predicted_size, "
            "actual_number, actual_colour, actual_size, "
            "number_probabilities, colour_probabilities, size_probabilities"
        )
        rows = self._select(f"SELECT {columns} FROM learning_evaluations WHERE {where}", values)
        return sorted(rows, key=lambda row: (int(row["period_id"]), row["id"]))

    def monitoring_revision(self) -> tuple[int, int, int, bool, int]:
        """Cheap invalidation keys for data and settings displayed while training."""
        rows = self._select(
            "SELECT COALESCE((SELECT MAX(id) FROM learning_events), 0) AS event, "
            "COALESCE((SELECT MAX(id) FROM learning_predictions), 0) AS prediction, "
            "(SELECT COUNT(*) FROM learning_results) AS evaluated, "
            "COALESCE((SELECT value FROM learning_meta WHERE key='automatic'), 'on') AS automatic, "
            "COALESCE((SELECT value FROM learning_meta WHERE key='retrain_every'), '0') AS interval"
        )
        if not rows:
            return 0, 0, 0, True, 0
        row = rows[0]
        return (
            row["event"],
            row["prediction"],
            row["evaluated"],
            row["automatic"] == "on",
            int(row["interval"]),
        )

    def recent_simulations(self, limit: int = 10) -> list[dict]:
        """Newest archived model outputs, with the observed outcome where matched."""
        return self._select(
            "SELECT period_id, model_name, model_version, model_id, role, run_id, "
            "past_results, number_correct, colour_correct, size_correct, "
            "predicted_number, predicted_colour, predicted_size, "
            "actual_number, actual_colour, actual_size, "
            "number_probabilities, colour_probabilities, size_probabilities, "
            "predicted_at, evaluated_at FROM learning_evaluations ORDER BY id DESC LIMIT ?",
            (limit,),
        )

    def training_metadata(self, model_id: str | None) -> tuple[int | None, str | None]:
        """Return the model's persisted version and last completed training cycle time."""
        rows = self._select(
            "SELECT (SELECT model_version FROM learning_models WHERE model_id=?) AS version, "
            "(SELECT created_at FROM learning_events WHERE kind IN ('promoted', 'retained') "
            "ORDER BY id DESC LIMIT 1) AS last_trained_at",
            (model_id,),
        )
        return (rows[0]["version"], rows[0]["last_trained_at"]) if rows else (None, None)

    def feedback(self, *, before: int | None = None) -> dict:
        if not self.exists():
            return {}
        with self.reader() as connection:
            rows = connection.execute(
                "SELECT details FROM learning_events WHERE kind='feedback' ORDER BY id DESC"
            )
            for row in rows:
                details = json.loads(row["details"])
                if before is None or int(details["last_period"]) < before:
                    return details
        return {}

    def reviews(self, limit: int = -1) -> list[dict]:
        """Checkpoint reviews of champions, newest first."""
        return [
            {**row["details"], "created_at": row["created_at"]}
            for row in self._select(
                "SELECT created_at, details FROM learning_events WHERE kind='review' "
                "ORDER BY id DESC LIMIT ?",
                (limit,),
            )
        ]

    def checks(self, model_id: str, after_period: str) -> list[dict]:
        """Early checks of one champion's tenure, newest first: its spent error budget."""
        return [
            {**row["details"], "created_at": row["created_at"]}
            for row in self._select(
                "SELECT created_at, details FROM learning_events WHERE kind='check' "
                "AND model_id=? AND json_extract(details, '$.marker.after_period')=? "
                "ORDER BY id DESC",
                (model_id, after_period),
            )
        ]

    def latest_review(
        self, before: int, *, model_id: str | None = None, after_period: str | None = None
    ) -> dict | None:
        """The newest review whose rounds all end before period ``before``."""
        rows = self._select(
            "SELECT created_at, details FROM learning_events WHERE kind='review' "
            "AND CAST(json_extract(details, '$.last_period') AS INTEGER) < ? "
            "AND (? IS NULL OR model_id = ?) "
            "AND (? IS NULL OR json_extract(details, '$.marker.after_period') = ?) "
            "ORDER BY id DESC LIMIT 1",
            (before, model_id, model_id, after_period, after_period),
        )
        return {**rows[0]["details"], "created_at": rows[0]["created_at"]} if rows else None

    def reviewed_checkpoint(self, model_id: str, after_period: str) -> int:
        """The last checkpoint reviewed while this model was champion since ``after_period``."""
        rows = self._select(
            "SELECT MAX(json_extract(details, '$.marker.checkpoint')) AS checkpoint "
            "FROM learning_events WHERE kind='review' AND model_id=? "
            "AND json_extract(details, '$.marker.after_period')=?",
            (model_id, after_period),
        )
        return rows[0]["checkpoint"] or 0 if rows else 0

    def evaluated_since(self, model_id: str, after_period: str) -> int:
        rows = self._select(
            "SELECT COUNT(*) AS rounds FROM learning_evaluations WHERE evaluated_at IS NOT NULL "
            "AND model_id=? AND CAST(period_id AS INTEGER) > ?",
            (model_id, int(after_period)),
        )
        return rows[0]["rounds"] if rows else 0

    def review_rows(
        self, model_id: str, after_period: str, through: str | None = None
    ) -> list[dict]:
        """One model's evaluations after a period, with the stored history they must match."""
        last = "AND CAST(e.period_id AS INTEGER) <= ?" if through is not None else ""
        rows = self._select(
            "SELECT e.id, e.period_id, e.model_id, e.past_results, e.predicted_number, "
            "e.predicted_colour, e.predicted_size, e.actual_number, e.actual_colour, "
            "e.actual_size, e.number_correct, e.colour_correct, e.colour_included, "
            "e.size_correct, e.number_probabilities, e.colour_probabilities, "
            "e.size_probabilities, e.predicted_at, e.evaluated_at, "
            "json_extract(e.input_snapshot, '$.latest_numbers') AS latest_numbers, "
            "json_extract(e.input_snapshot, '$.feature_list') AS feature_list, "
            "json_extract(e.input_snapshot, '$.features_sha256') AS features_sha256, "
            "h.number AS stored_number, h.colour AS stored_colour, h.size AS stored_size, "
            "h.imported_at FROM learning_evaluations e "
            "LEFT JOIN results h ON h.period_id = e.period_id "
            "WHERE e.evaluated_at IS NOT NULL AND e.model_id=? "
            f"AND CAST(e.period_id AS INTEGER) > ? {last}",
            (model_id, int(after_period), *(() if through is None else (int(through),))),
        )
        return sorted(rows, key=lambda row: (int(row["period_id"]), row["id"]))

    def import_times(self) -> dict[str, str]:
        """When each stored round was imported, which fixes the history a prediction saw."""
        return {
            row["period_id"]: row["imported_at"]
            for row in self._select("SELECT period_id, imported_at FROM results")
        }

    def catalogue_values(self, ids: list[int]) -> dict[int, str]:
        """The archived 618 input values of these predictions."""
        found = {}
        for start in range(0, len(ids), 500):
            part = ids[start : start + 500]
            found.update(
                (row["id"], row["catalogue_values"])
                for row in self._select(
                    "SELECT id, json_extract(input_snapshot, '$.catalogue_values') "
                    f"AS catalogue_values FROM learning_predictions "
                    f"WHERE id IN ({','.join('?' * len(part))})",
                    tuple(part),
                )
            )
        return found

    def feature_snapshots(self) -> list[dict]:
        """Every (archived input snapshot, issuance time) pair, with the predictions sharing it.

        Grouped by ``predicted_at`` as well as by the snapshot itself: two
        predictions can share one identical archived snapshot (the same
        training cycle producing it twice) while being issued at different
        moments, and a late-import timing check depends on exactly when a
        prediction was issued. Folding every distinct issuance time of a
        shared snapshot into one group would let one member's worst-case
        timing state decide the verdict for every other member, inflating a
        single genuine mismatch into as many false ones as the group has.
        """
        return self._select(
            "SELECT period_id, "
            "json_extract(input_snapshot, '$.feature_list') AS feature_list, "
            "json_extract(input_snapshot, '$.features_sha256') AS features_sha256, "
            "json_extract(input_snapshot, '$.catalogue_values') AS catalogue_values, "
            "predicted_at, COUNT(*) AS predictions "
            "FROM learning_predictions GROUP BY 1, 2, 3, 4, 5"
        )

    def counts(self) -> dict:
        rows = self._select(
            "SELECT COUNT(*) AS predictions, COUNT(evaluated_at) AS evaluated, "
            "COUNT(DISTINCT CASE WHEN evaluated_at IS NOT NULL THEN period_id END) AS rounds, "
            "COALESCE(SUM(number_correct),0) AS number, COALESCE(SUM(colour_correct),0) AS colour,"
            " COALESCE(SUM(size_correct),0) AS size FROM learning_evaluations"
        )
        return (
            rows[0]
            if rows
            else dict.fromkeys(
                ("predictions", "evaluated", "rounds", "number", "colour", "size"), 0
            )
        )

    def events(self, limit: int = -1, *, include_feedback: bool = True) -> list[dict]:
        where = "" if include_feedback else " WHERE kind NOT IN ('feedback', 'review', 'check')"
        return self._select(
            f"SELECT * FROM learning_events{where} ORDER BY id DESC LIMIT ?", (limit,)
        )

    def runs(self) -> list[dict]:
        return self._select("SELECT * FROM learning_runs ORDER BY cycle, created_at")

    def reports(self) -> dict[str, dict]:
        return {
            row["run_id"]: row["report"] for row in self._select("SELECT * FROM learning_reports")
        }

    def models(self) -> dict[str, dict]:
        """Every model version without its checkpoint."""
        return {
            row["model_id"]: row
            for row in self._select(
                "SELECT model_id, model_name, model_version, created_at, settings, "
                "training_dataset_version, training_records, training_last_period, "
                "training_scores, checkpoint_sha256 FROM learning_models ORDER BY created_at"
            )
        }

    def load_model(self, model_id: str) -> Model:
        rows = self._select(
            "SELECT checkpoint, checkpoint_sha256 FROM learning_models WHERE model_id=?",
            (model_id,),
        )
        if not rows:
            raise CheckpointError(f"No checkpoint is stored for {model_id}.")
        model = Model.from_checkpoint(rows[0]["checkpoint"], rows[0]["checkpoint_sha256"])
        if "members" not in model.state:
            return model
        known = self.models()
        for member in model.state["members"]:
            stored = known.get(member["model_id"], {}).get("checkpoint_sha256")
            if stored != member["checkpoint_sha256"]:
                raise CheckpointError(f"{member['model_id']} changed since {model_id} was built.")
        return model.with_members(
            tuple(self.load_model(member["model_id"]) for member in model.state["members"])
        )

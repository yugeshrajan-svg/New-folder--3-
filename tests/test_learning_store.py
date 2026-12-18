import sqlite3

import pytest
from pattern_helpers import history

from wingo_ai_research.backup import BackupManager
from wingo_ai_research.database import HistoryRepository
from wingo_ai_research.learning_store import _TABLES, LearningStore
from wingo_ai_research.self_learning import SelfLearning

NUMBERS = [(index * 7 + index // 3) % 10 for index in range(100)]


@pytest.fixture
def repository(tmp_path):
    repository = HistoryRepository(tmp_path / "history.sqlite3")
    repository.initialize()
    repository.import_records(history(NUMBERS), source_name="test")
    return repository


def test_nothing_can_be_changed_deleted_or_replaced(repository):
    SelfLearning(repository).train()
    connection = sqlite3.connect(repository.path)
    for table in _TABLES:
        before = connection.execute(f"SELECT * FROM {table}").fetchall()
        assert before
        marks = ",".join("?" * len(before[0]))
        column = connection.execute(f"SELECT * FROM {table}").description[1][0]
        for sql, values in (
            (f"DELETE FROM {table}", ()),
            (f"UPDATE {table} SET {column}={column}", ()),
            (f"INSERT OR REPLACE INTO {table} VALUES ({marks})", before[0]),
        ):
            with pytest.raises(sqlite3.IntegrityError, match="permanent|already exists"):
                connection.execute(sql, values)
        assert connection.execute(f"SELECT * FROM {table}").fetchall() == before
    connection.close()


def test_every_prediction_is_on_disk_before_its_result_is_read(repository, monkeypatch):
    seen = []
    original = SelfLearning._actual

    def spy(connection, period_id):
        # A separate connection sees only committed rows.
        other = sqlite3.connect(repository.path)
        seen.append(
            other.execute(
                "SELECT COUNT(*), COUNT(evaluated_at) FROM learning_evaluations WHERE period_id=?",
                (period_id,),
            ).fetchone()
        )
        other.close()
        return original(connection, period_id)

    monkeypatch.setattr(SelfLearning, "_actual", staticmethod(spy))
    learning = SelfLearning(repository)
    learning.train()
    assert len(seen) == 50 and set(seen) == {(6, 0)}
    rows = learning.store.evaluations()
    assert len(rows) == 300
    assert all(row["predicted_at"] <= row["evaluated_at"] for row in rows)


def test_a_result_that_contradicts_the_history_is_refused(repository):
    learning = SelfLearning(repository)
    done = []
    learning.train(stop=lambda: len(done) == 3, progress=lambda *step: done.append(step))
    row = learning.store.evaluations()[0]
    connection = sqlite3.connect(repository.path)
    connection.execute(
        "INSERT INTO learning_predictions SELECT NULL, run_id, role, model_id, '1', past_results, "
        "input_snapshot, number_probabilities, colour_probabilities, size_probabilities, "
        "predicted_number, predicted_colour, predicted_size, predicted_at "
        "FROM learning_predictions WHERE id=?",
        (row["id"],),
    )
    key = connection.execute("SELECT MAX(id) FROM learning_predictions").fetchone()[0]
    actual = NUMBERS[0]
    wrong = (key, (actual + 1) % 10, "red", "small", 0, 0, 0, 0, "{}", "now")
    with pytest.raises(sqlite3.IntegrityError, match="stored history"):
        connection.execute("INSERT INTO learning_results VALUES (?,?,?,?,?,?,?,?,?,?)", wrong)
    connection.commit()
    connection.close()
    # The waiting prediction is matched automatically with the right result.
    assert learning.match_results() == 1
    matched = next(row for row in learning.store.evaluations() if row["id"] == key)
    assert matched["actual_number"] == actual
    assert matched["number_correct"] == int(matched["predicted_number"] == actual)


def test_evaluations_are_part_of_backups_and_leave_the_core_schema_alone(repository):
    SelfLearning(repository).train()
    HistoryRepository(repository.path).initialize()
    assert repository.status().schema_version == 2
    copy = HistoryRepository(BackupManager(repository).create_backup())
    assert LearningStore(copy).counts() == LearningStore(repository).counts()

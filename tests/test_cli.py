import json
from pathlib import Path

import pytest

from wingo_ai_research.__main__ import main
from wingo_ai_research.database import HistoryRepository


def test_cli_sample_import_and_status(tmp_path, capsys):
    db = tmp_path / "history.sqlite3"
    sample = Path(__file__).resolve().parents[1] / "examples" / "history_sample.csv"
    assert main(["import-csv", str(sample), "--db", str(db)]) == 0
    imported = json.loads(capsys.readouterr().out)
    assert imported["import"] == {"inserted": 3, "duplicates": 1, "conflicts": 0}
    assert main(["status", "--db", str(db)]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["records"] == 3
    assert status["missing_periods"] == 1
    assert main(["gaps", "--db", str(db)]) == 0
    gaps = json.loads(capsys.readouterr().out)
    assert gaps["ranges"] == [{"start": "202612160003", "end": "202612160003", "count": 1}]


def test_validate_does_not_create_database(tmp_path, capsys):
    source = tmp_path / "bad.csv"
    source.write_text(
        "period_id,number,colour,size,timestamp\n1,99,red,big,2026-12-16T00:00:00Z\n",
        encoding="utf-8",
    )
    assert main(["validate-csv", str(source)]) == 2
    assert json.loads(capsys.readouterr().out)["invalid_rows"] == 1
    assert not list(tmp_path.glob("*.sqlite3"))


def test_invalid_import_reports_error_without_writing(tmp_path, capsys):
    source = tmp_path / "bad.csv"
    source.write_text(
        "period_id,number,colour,size,timestamp\n1,99,red,big,2026-12-16T00:00:00Z\n",
        encoding="utf-8",
    )
    db = tmp_path / "history.sqlite3"
    assert main(["import-csv", str(source), "--db", str(db)]) == 2
    assert "no records written" in json.loads(capsys.readouterr().out)["error"]
    assert not db.exists()


def test_database_schema_error_is_json(tmp_path, capsys):
    import sqlite3

    db = tmp_path / "future.sqlite3"
    with sqlite3.connect(db) as connection:
        connection.execute("PRAGMA user_version = 999")
    assert main(["status", "--db", str(db)]) == 2
    assert "schema" in json.loads(capsys.readouterr().out)["error"].lower()


@pytest.mark.parametrize("limit", ["0", "-1"])
def test_invalid_gap_limit_does_not_create_database(tmp_path, capsys, limit):
    db = tmp_path / "never.sqlite3"
    assert main(["gaps", "--db", str(db), "--limit", limit]) == 2
    assert "positive" in json.loads(capsys.readouterr().out)["error"]
    assert not db.exists()


def test_no_model_metrics_are_fabricated(tmp_path, capsys):
    db = tmp_path / "history.sqlite3"
    HistoryRepository(db).initialize()
    assert main(["status", "--db", str(db)]) == 0
    status = json.loads(capsys.readouterr().out)
    assert "accuracy" not in status
    assert "probability" not in status

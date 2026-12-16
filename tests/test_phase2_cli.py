import csv
import json

from wingo_ai_research.__main__ import main


def test_generic_import_export_backup_cli(tmp_path, capsys):
    source = tmp_path / "history.json"
    source.write_text(
        json.dumps(
            {
                "results": [
                    {"period": "0007", "number": 8, "colour": "Red", "size": "Big"},
                ]
            }
        ),
        encoding="utf-8",
    )
    db = tmp_path / "research.sqlite3"
    assert main(["validate-data", str(source)]) == 0
    assert json.loads(capsys.readouterr().out)["valid_rows"] == 1
    assert main(["import-data", str(source), "--db", str(db)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["import"]["inserted"] == 1
    assert report["backup_path"]
    export = tmp_path / "export.csv"
    assert main(["export-csv", str(export), "--db", str(db)]) == 0
    assert json.loads(capsys.readouterr().out)["records"] == 1
    with export.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert rows[0]["period_id"] == "0007"
    assert rows[0]["timestamp_kind"] == "collection"
    assert rows[0]["data_source"] == "history.json"
    assert main(["import-data", str(export), "--db", str(db)]) == 0
    assert json.loads(capsys.readouterr().out)["import"]["duplicates"] == 1
    assert main(["backup", "--db", str(db)]) == 0
    assert json.loads(capsys.readouterr().out)["backup"].endswith(".sqlite3")


def test_explicit_db_does_not_require_resolving_ambiguous_default(tmp_path, monkeypatch, capsys):
    import wingo_ai_research.__main__ as command

    def ambiguous_default():
        raise ValueError("Multiple existing databases")

    monkeypatch.setattr(command, "default_database_path", ambiguous_default)
    assert main(["init-db", "--db", str(tmp_path / "chosen.sqlite3")]) == 0
    assert json.loads(capsys.readouterr().out)["initialized"]

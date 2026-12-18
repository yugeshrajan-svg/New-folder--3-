import csv
import json

import numpy as np
import pytest
from pattern_helpers import history

from wingo_ai_research.__main__ import main
from wingo_ai_research.database import DatabaseError, HistoryRepository
from wingo_ai_research.feature_engine import CATALOGUE
from wingo_ai_research.feature_report import export_features, overview, research_repository
from wingo_ai_research.feature_store import FeatureStore, FeatureStoreError, store_path

NUMBERS = np.random.default_rng(8).integers(0, 10, 60).tolist()
PERIODS = [*range(1, 31), *range(41, 71)]
FAST = {"reorderings": 19, "permutations": 49}


@pytest.fixture
def repository(tmp_path):
    repository = HistoryRepository(tmp_path / "db" / "history.sqlite3")
    repository.initialize()
    repository.import_records(history(NUMBERS, periods=PERIODS), source_name="history.csv")
    return repository


def read(path):
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def test_overview_counts_features_and_training_rows(repository):
    FeatureStore(repository).update()
    view = overview(repository)
    assert view["features"]["total"] == 618
    assert sum(group["count"] for group in view["features"]["groups"]) == 618
    sets = {item["past_results"]: item for item in view["training_sets"]}
    assert [(sets[level]["rows"], sets[level]["features"]) for level in (5, 10, 20)] == [
        (50, 123),
        (40, 229),
        (20, 305),
    ]
    assert sets[50]["rows"] == 0
    assert "longest unbroken run is 30" in sets[50]["note"]
    assert "51" in sets[50]["note"]
    assert view["up_to_date"] is True
    repository.import_records(history([4], periods=[71]), source_name="history.csv")
    assert overview(repository)["up_to_date"] is False


def test_overview_before_any_features_exist(tmp_path):
    repository = HistoryRepository(tmp_path / "history.sqlite3")
    repository.initialize()
    view = overview(repository)
    assert view["record_count"] == 0
    assert view["update_log"] == []
    assert view["colour_streaks"]["exact"]["current"] is None
    assert not store_path(repository.path).exists()


def test_export_contains_matching_feature_and_outcome_files(repository, tmp_path):
    report = research_repository(repository, level=10, seed=1, **FAST)
    saved = export_features(report, repository, tmp_path / "out")
    folder = next((tmp_path / "out").iterdir())
    assert saved["artifacts"]["directory"] == str(folder)
    names = {path.name for path in folder.iterdir()}
    assert names == {
        "report.json",
        "report.md",
        "feature_catalogue.csv",
        "colour_streaks.csv",
        "confidence_intervals.csv",
        "standard_tests.csv",
        "feature_screen.csv",
        "update_log.csv",
        *(
            f"training_{level}_past_results_{part}.csv"
            for level in (5, 10, 20)
            for part in ("features", "outcomes")
        ),
    }
    assert len(read(folder / "feature_catalogue.csv")) == len(CATALOGUE)
    stored = {row.period_id: row for row in repository.fetch_records()}
    for level, rows in ((5, 50), (10, 40), (20, 20)):
        features = read(folder / f"training_{level}_past_results_features.csv")
        outcomes = read(folder / f"training_{level}_past_results_outcomes.csv")
        assert len(features) == len(outcomes) == rows
        assert not any("outcome" in name or "period" in name for name in features[0])
        assert all(value != "" for row in features for value in row.values())
        for feature, outcome in zip(features, outcomes, strict=True):
            record = stored[outcome["period_id"]]
            previous = stored[str(int(record.period_id) - 1)]
            assert feature["lag_1_number"] == str(previous.number)
            assert feature["lag_1_exact_colour"] == previous.colour
            assert outcome["outcome_exact_colour"] == record.colour
            assert outcome["outcome_includes_violet"] == str(int("violet" in record.colour))
    report_json = json.loads((folder / "report.json").read_text(encoding="utf-8"))
    assert report_json["record_count"] == 60
    assert len(report_json["verification"]["feature_screen"]["pairs"]) <= 25
    screen = read(folder / "feature_screen.csv")
    assert len(screen) == report_json["verification"]["feature_screen"]["pairs_tested"]


def test_report_states_both_colour_definitions(repository, tmp_path):
    report = research_repository(repository, level=10, seed=1, **FAST)
    folder = export_features(report, repository, tmp_path / "out")["artifacts"]["directory"]
    text = (tmp_path / "out" / folder / "report.md").read_text(encoding="utf-8")
    assert "Exact colour" in text
    assert "Includes red" in text
    assert "618" in text
    assert "not a prediction rule" in text


def test_failed_export_leaves_nothing(repository, tmp_path, monkeypatch):
    report = research_repository(repository, level=10, seed=1, **FAST)

    def broken(*args):
        raise OSError("disk full")

    monkeypatch.setattr("wingo_ai_research.feature_report.render_feature_report", broken)
    with pytest.raises(OSError, match="disk full"):
        export_features(report, repository, tmp_path / "out")
    assert list((tmp_path / "out").iterdir()) == []


def test_export_refuses_a_report_from_an_older_history(repository, tmp_path):
    report = research_repository(repository, level=10, seed=1, **FAST)
    repository.import_records(history([4], periods=[71]), source_name="history.csv")
    FeatureStore(repository).update()
    with pytest.raises(FeatureStoreError, match="again"):
        export_features(report, repository, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_very_large_exports_keep_the_verified_set(repository, tmp_path, monkeypatch):
    monkeypatch.setattr("wingo_ai_research.feature_report.MAX_EXPORT_CELLS", 10_000)
    report = research_repository(repository, level=10, seed=1, **FAST)
    saved = export_features(report, repository, tmp_path / "out")
    exported = {item["past_results"]: item["exported"] for item in saved["training_sets"]}
    assert exported == {5: False, 10: True, 20: False, 50: False, 100: False, 500: False}


def test_research_refreshes_features_first(repository):
    assert not store_path(repository.path).exists()
    report = research_repository(repository, level=10, seed=1, **FAST)
    assert report["up_to_date"] is True
    assert report["update_log"][0]["new_rows"] == 60


def test_missing_database_is_refused(tmp_path):
    repository = HistoryRepository(tmp_path / "absent.sqlite3")
    with pytest.raises(DatabaseError, match="not found"):
        research_repository(repository)
    with pytest.raises(DatabaseError, match="not found"):
        overview(repository)
    assert list(tmp_path.iterdir()) == []


# Command line


def run(capsys, *arguments):
    code = main([str(argument) for argument in arguments])
    return code, json.loads(capsys.readouterr().out)


def test_cli_refresh_log_and_research(repository, tmp_path, capsys):
    code, output = run(capsys, "update-features", "--db", repository.path)
    assert (code, output["status"], output["new_rows"]) == (0, "updated", 60)
    assert output["feature_count"] == 618
    code, output = run(capsys, "update-features", "--db", repository.path)
    assert (code, output["status"]) == (0, "unchanged")
    code, output = run(capsys, "feature-log", "--db", repository.path, "--limit", "1")
    assert code == 0
    assert [entry["status"] for entry in output["updates"]] == ["unchanged"]
    code, output = run(
        capsys,
        *("feature-research", "--db", repository.path, "--output-dir", tmp_path / "out"),
        *("--past-results", "5", "--reorderings", "19", "--seed", "3"),
    )
    assert code == 0
    assert output["feature_screen"]["rows"] == 50
    assert (tmp_path / "out").is_dir()


def test_cli_import_reports_the_feature_update(tmp_path, capsys):
    path = tmp_path / "history.csv"
    path.write_text(
        "period_id,number,colour,size,timestamp\n"
        "1,0,red+violet,small,2026-01-01T00:00:00Z\n"
        "2,5,green+violet,big,2026-01-01T00:01:00Z\n",
        encoding="utf-8",
    )
    code, output = run(capsys, "import-csv", path, "--db", tmp_path / "db" / "h.sqlite3")
    assert code == 0
    assert output["import"]["inserted"] == 2
    assert output["feature_update"]["new_rows"] == 2
    assert output["feature_warning"] is None
    code, output = run(capsys, "import-csv", path, "--db", tmp_path / "db" / "h.sqlite3")
    assert output["import"]["duplicates"] == 2
    assert output["feature_update"] is None


@pytest.mark.parametrize("command", ["update-features", "feature-log", "feature-research"])
def test_cli_refuses_a_missing_database(command, tmp_path, capsys):
    extra = ["--output-dir", tmp_path / "out"] if command == "feature-research" else []
    code, output = run(capsys, command, "--db", tmp_path / "absent.sqlite3", *extra)
    assert code == 2
    assert "not found" in output["error"]
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("command", ["update-features", "feature-log", "feature-research"])
def test_cli_reports_a_damaged_feature_file(command, repository, tmp_path, capsys):
    path = store_path(repository.path)
    path.write_bytes(b"not a database" * 100)
    extra = ["--output-dir", tmp_path / "out"] if command == "feature-research" else []
    code, output = run(capsys, command, "--db", repository.path, *extra)
    assert code == 2
    assert "not a database" in (output.get("error") or output["message"])
    assert path.read_bytes() == b"not a database" * 100

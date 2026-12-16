import csv
import json
from pathlib import Path

import pytest

from wingo_ai_research.database import HistoryRepository
from wingo_ai_research.dataset_audit import expected_labels
from wingo_ai_research.evaluation import PredictionLedger
from wingo_ai_research.research import research_csv


def dataset(tmp_path):
    source = tmp_path / "history.csv"
    lines = ["period,number,colour,size"]
    for index in range(1, 13):
        number = index % 10
        colour, size = expected_labels(number)
        lines.append(f"{index:06},{number},{colour},{size}")
    content = ("\r\n".join(lines) + "\r\n").encode("utf-8-sig")
    source.write_bytes(content)
    return source


def test_complete_research_flow_preserves_source_and_stores_actual_outcomes(tmp_path):
    source = dataset(tmp_path)
    before = source.read_bytes()
    repository = HistoryRepository(tmp_path / "history.sqlite3")
    result = research_csv(source, repository, output_directory=tmp_path / "reports", order="period")
    assert result["actual_database_records"] == 12
    assert result["source"]["import_result"]["inserted"] == 12
    assert source.read_bytes() == Path(result["source"]["backup_path"]).read_bytes() == before
    assert result["feature_preparation"]["eligible_rows"] == 7
    assert not result["feature_preparation"]["chronology_verified"]
    run_id = result["random_baseline"]["run_id"]
    ledger = PredictionLedger(repository)
    predictions = ledger.fetch_predictions(run_id)
    assert len(predictions) == 21
    assert result["random_baseline"]["observed_results_from_ledger"] == ledger.summaries(run_id)
    for prediction in predictions:
        assert prediction["correct"] == (
            prediction["predicted_label"] == prediction["actual_label"]
        )
    with Path(result["artifacts"]["features_csv"]).open(encoding="utf-8", newline="") as handle:
        columns = csv.DictReader(handle).fieldnames
    assert not {"target_number", "target_colour", "target_period_id", "timestamp"} & set(columns)
    with Path(result["artifacts"]["targets_csv"]).open(encoding="utf-8", newline="") as handle:
        assert all(row["event_timestamp"] == "" for row in csv.DictReader(handle))
    assert (
        json.loads(Path(result["artifacts"]["report_json"]).read_text(encoding="utf-8"))["phase"]
        == "Phase 2"
    )
    assert "Phase 3 was not started" in Path(result["artifacts"]["report_markdown"]).read_text(
        encoding="utf-8"
    )


def test_repeated_import_merges_without_adding_periods_and_keeps_both_runs(tmp_path):
    source = dataset(tmp_path)
    repository = HistoryRepository(tmp_path / "history.sqlite3")
    first = research_csv(source, repository, output_directory=tmp_path / "reports", order="period")
    second = research_csv(source, repository, output_directory=tmp_path / "reports", order="period")
    assert second["actual_database_records"] == 12
    assert second["source"]["import_result"] == {"inserted": 0, "duplicates": 12, "conflicts": 0}
    assert second["source"]["comparison_before_import"]["already_identical"] == 12
    assert (
        first["random_baseline"]["observed_results_from_ledger"]
        == second["random_baseline"]["observed_results_from_ledger"]
    )
    assert len(PredictionLedger(repository).list_runs()) == 2


def test_invalid_classifications_are_skipped_without_inventing_gap_results(tmp_path):
    source = tmp_path / "history.csv"
    source.write_text(
        "period,number,colour,size\n1,2,red,small\n2,5,red,big\n3,8,red,big\n",
        encoding="utf-8",
    )
    repository = HistoryRepository(tmp_path / "history.sqlite3")
    report = research_csv(source, repository, output_directory=tmp_path / "reports", order="period")
    assert report["source"]["validation"]["invalid_rows"] == 1
    assert report["actual_database_records"] == 2
    assert report["database_period_audit"]["missing_periods"] == 1
    assert report["random_baseline"]["stored_predictions"] == 0


def test_missing_event_time_never_becomes_verified_chronology(tmp_path):
    source = dataset(tmp_path)
    repository = HistoryRepository(tmp_path / "history.sqlite3")
    with pytest.raises(ValueError, match="analysis incomplete"):
        research_csv(source, repository, output_directory=tmp_path / "reports")
    incomplete = json.loads(
        (tmp_path / "reports" / "import_saved_analysis_incomplete.json").read_text(encoding="utf-8")
    )
    assert not incomplete["analysis_complete"]
    assert incomplete["actual_database_records"] == 12
    assert Path(incomplete["source"]["backup_path"]).is_file()


def test_missing_source_creates_no_database(tmp_path):
    repository = HistoryRepository(tmp_path / "history.sqlite3")
    with pytest.raises(FileNotFoundError):
        research_csv(tmp_path / "missing.csv", repository, output_directory=tmp_path / "reports")
    assert not repository.path.exists()

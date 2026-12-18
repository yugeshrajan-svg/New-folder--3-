import csv
import hashlib
import json
import sqlite3
from pathlib import Path

import numpy as np
import pytest
from pattern_helpers import history

import wingo_ai_research.pattern_report as pattern_report
from wingo_ai_research.__main__ import main
from wingo_ai_research.database import HistoryRepository
from wingo_ai_research.pattern_report import (
    EXPORT_FILES,
    render_pattern_report,
    run_pattern_analysis,
)


@pytest.fixture
def repository(tmp_path):
    numbers = np.random.default_rng(8).integers(0, 10, 60).tolist()
    periods = [f"{value:04}" for value in (*range(1, 31), *range(41, 71))]
    result = HistoryRepository(tmp_path / "history.sqlite3")
    result.initialize()
    result.import_records(history(numbers, periods=periods), source_name="history.csv")
    return result


def read(path):
    with Path(path).open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def contents(path):
    connection = sqlite3.connect(path)
    try:
        return list(connection.iterdump())
    finally:
        connection.close()


def test_export_writes_every_file_and_labels_windows(repository, tmp_path):
    report = run_pattern_analysis(repository, output_directory=tmp_path / "out", permutations=99)
    directory = Path(report["artifacts"]["directory"])
    assert {path.name for path in directory.iterdir()} == set(EXPORT_FILES)
    saved = json.loads((directory / "report.json").read_text(encoding="utf-8"))
    assert saved["record_count"] == 60
    assert saved["hypotheses"] == report["hypotheses"]

    rolling = read(directory / "rolling_windows.csv")
    assert len(rolling) == 60 * 6
    last = {row["window"]: row for row in rolling if row["end_period"] == "0070"}
    assert last["20"]["complete"] == "True"
    assert last["20"]["spans_missing_periods"] == "False"
    assert (
        last["50"]["label"] == "Complete · 50 of 50 records · SPANS 10 MISSING PERIODS in 1 break"
    )
    assert last["100"]["label"].startswith("INCOMPLETE · 60 of 100 records")
    assert last["20"]["start_period"] == "0051"

    frequencies = read(directory / "window_frequencies.csv")
    assert {row["window"] for row in frequencies} == {"5", "10", "20", "50", "100", "500", "all"}
    assert all(row["window_label"] for row in frequencies)
    transitions = read(directory / "markov_transitions.csv")
    assert len([row for row in transitions if row["order"] == "2"]) == 1000 + 4**3 + 2**3
    assert all(row["share"] == "" for row in transitions if row["context_support"] == "0")
    assert len(read(directory / "hypotheses.csv")) == len(report["hypotheses"])


def test_analysis_does_not_change_the_database(repository, tmp_path):
    before = contents(repository.path)
    digest = hashlib.sha256(repository.path.read_bytes()).hexdigest()
    run_pattern_analysis(repository, output_directory=tmp_path / "out", permutations=99)
    assert contents(repository.path) == before
    assert hashlib.sha256(repository.path.read_bytes()).hexdigest() == digest


def test_repeated_runs_never_overwrite_each_other(repository, tmp_path):
    first = run_pattern_analysis(repository, output_directory=tmp_path / "out", permutations=99)
    second = run_pattern_analysis(repository, output_directory=tmp_path / "out", permutations=99)
    assert first["artifacts"]["directory"] != second["artifacts"]["directory"]
    assert len(list((tmp_path / "out").iterdir())) == 2


def test_failed_export_leaves_no_partial_folder(repository, tmp_path, monkeypatch):
    def broken(*_):
        raise OSError("disk full")

    monkeypatch.setattr(pattern_report, "render_pattern_report", broken)
    with pytest.raises(OSError, match="disk full"):
        run_pattern_analysis(repository, output_directory=tmp_path / "out", permutations=99)
    assert list((tmp_path / "out").iterdir()) == []


def test_markdown_states_limits_and_window_labels(repository, tmp_path):
    report = run_pattern_analysis(repository, output_directory=tmp_path / "out", permutations=99)
    text = render_pattern_report(report)
    assert "INCOMPLETE · 60 of 500 records" in text
    assert "SPANS 10 MISSING PERIODS" in text
    assert "not verified prediction rules" in text
    assert "ABBB" in text


def test_missing_database_is_refused_and_not_created(tmp_path, capsys):
    target = tmp_path / "typo.sqlite3"
    code = main(["pattern-analysis", "--db", str(target), "--output-dir", str(tmp_path / "out")])
    assert code == 2
    assert "not found" in json.loads(capsys.readouterr().out)["error"]
    assert not target.exists()
    assert not (tmp_path / "out").exists()


def test_empty_database_exports_without_inventing_results(tmp_path):
    empty = HistoryRepository(tmp_path / "empty.sqlite3")
    empty.initialize()
    report = run_pattern_analysis(empty, output_directory=tmp_path / "out")
    assert report["record_count"] == 0
    directory = Path(report["artifacts"]["directory"])
    assert read(directory / "rolling_windows.csv") == []
    assert "not enough data" in (directory / "report.md").read_text(encoding="utf-8")


def test_cli_prints_a_compact_summary(repository, tmp_path, capsys):
    code = main(
        [
            "pattern-analysis",
            "--db",
            str(repository.path),
            "--output-dir",
            str(tmp_path / "out"),
            "--permutations",
            "99",
            "--dragon-length",
            "4",
            "--seed",
            "3",
        ]
    )
    assert code == 0
    result = json.loads(capsys.readouterr().out)
    assert result["record_count"] == 60
    assert result["settings"]["dragon_length"] == 4
    assert result["settings"]["seed"] == 3
    assert result["windows"]["500"].startswith("INCOMPLETE")
    assert Path(result["artifacts"]["report_markdown"]).is_file()
    assert "unusual_patterns" in result


def test_cli_rejects_event_order_without_event_times(repository, tmp_path, capsys):
    code = main(
        [
            "pattern-analysis",
            "--db",
            str(repository.path),
            "--output-dir",
            str(tmp_path / "out"),
            "--order",
            "event",
        ]
    )
    assert code == 2
    assert "event" in json.loads(capsys.readouterr().out)["error"]

import json

from wingo_ai_research.__main__ import main
from wingo_ai_research.dataset_audit import expected_labels
from wingo_ai_research.evaluation import PredictionLedger
from wingo_ai_research.ui.main_window import MainWindow


def source_csv(tmp_path):
    path = tmp_path / "source.csv"
    lines = ["period,number,colour,size"]
    for number in range(10):
        colour, size = expected_labels(number)
        lines.append(f"{100 + number},{number},{colour},{size}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_research_cli_writes_reports_from_actual_database(tmp_path, capsys):
    source = source_csv(tmp_path)
    assert (
        main(
            [
                "research-csv",
                str(source),
                "--db",
                str(tmp_path / "data.sqlite3"),
                "--order",
                "period",
                "--output-dir",
                str(tmp_path / "reports"),
            ]
        )
        == 0
    )
    result = json.loads(capsys.readouterr().out)
    assert result["actual_database_records"] == 10
    assert result["random_baseline"]["stored_predictions"] == 15
    assert result["source"]["import_result"]["inserted"] == 10


def test_research_ui_displays_real_count_and_saved_baselines(qtbot, tmp_path):
    window = MainWindow(tmp_path / "ui.sqlite3")
    qtbot.addWidget(window)
    qtbot.waitUntil(lambda: not window._busy, timeout=10_000)
    window.service.import_data(source_csv(tmp_path))
    window.analyze_stored_history()
    qtbot.waitUntil(lambda: not window._busy, timeout=15_000)
    assert window.record_count.text() == "10"
    assert "Actual stored records: **10**" in window.analysis_text.toPlainText()
    assert "Phase 3 was not started" in window.analysis_text.toPlainText()
    assert len(PredictionLedger(window.repository).list_runs()) == 1

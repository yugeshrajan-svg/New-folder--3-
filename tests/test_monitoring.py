"""Phase 6C: health monitoring, diagnostics and complete learning-history exports."""

import csv
import json
import sqlite3
from datetime import timedelta

import numpy as np
from pattern_helpers import history

from wingo_ai_research import monitoring
from wingo_ai_research.__main__ import main
from wingo_ai_research.backup import BackupManager
from wingo_ai_research.database import HistoryRepository
from wingo_ai_research.learning_report import dashboard, export_learning
from wingo_ai_research.learning_store import LearningStore
from wingo_ai_research.self_learning import SelfLearning
from wingo_ai_research.ui.main_window import MainWindow

RANDOM = np.random.default_rng(8).integers(0, 10, 700).tolist()


def patterned(count, seed=5, step=3, strength=0.6):
    rng = np.random.default_rng(seed)
    numbers = [0]
    for _ in range(count - 1):
        follow, other = rng.random() < strength, int(rng.integers(0, 10))
        numbers.append((numbers[-1] + step) % 10 if follow else other)
    return numbers


def learning_on(path, numbers):
    repository = HistoryRepository(path)
    repository.initialize()
    repository.import_records(history(numbers), source_name="test")
    return SelfLearning(repository)


def rows(path):
    with open(path, newline="", encoding="utf-8") as file:
        return list(csv.DictReader(file))


def test_integrity_runs_again_only_after_a_change_and_the_interval(tmp_path, monkeypatch):
    learning = learning_on(tmp_path / "integrity.sqlite3", RANDOM[:120])
    learning.train()
    calls = []
    original = monitoring._integrity_check
    monkeypatch.setattr(
        monitoring, "_integrity_check", lambda path: calls.append(path) or original(path)
    )
    first = monitoring.database_health(learning.repository)
    assert first["integrity"]["ok"] and first["integrity"]["protected_tables"] == 6
    assert monitoring.database_health(learning.repository)["integrity"]["changed_since"] is False
    assert len(calls) == 1  # unchanged: the stored result stands

    learning.repository.import_records(history(RANDOM[:130]), source_name="test")
    changed = monitoring.database_health(learning.repository)
    assert len(calls) == 1 and changed["integrity"]["changed_since"] is True  # within interval
    monkeypatch.setattr(monitoring, "INTEGRITY_INTERVAL", timedelta(0))
    assert monitoring.database_health(learning.repository)["integrity"]["changed_since"] is False
    assert len(calls) == 2
    monitoring.database_health(learning.repository, force=True)
    assert len(calls) == 3


def test_health_finds_a_damaged_checkpoint_and_unprotected_history(tmp_path):
    numbers = patterned(400)
    learning = learning_on(tmp_path / "damaged.sqlite3", numbers)
    assert learning.train().status == "promoted"
    healthy = dashboard(learning.repository, deep=True)["health"]
    assert healthy["database"]["integrity"]["ok"]
    assert [item["verified"] for item in healthy["models"]["checkpoints"]] == [True, True]
    assert len(healthy["models"]["models"]) == 19
    reference = healthy["models"]["models"][0]
    assert reference["name"] == "equal_chances" and reference["evaluated"] > 0
    assert reference["verdict"] == "Reference: equal chances by definition"
    assert {notice["level"] for notice in healthy["notifications"]} <= {"warning", "info"}

    damaged = learning.champion()["model_id"]
    connection = sqlite3.connect(learning.repository.path)
    connection.execute("DROP TRIGGER learning_models_no_update")
    connection.execute(
        "UPDATE learning_models SET checkpoint=replace(checkpoint,'0.1','0.2') WHERE model_id=?",
        (damaged,),
    )
    connection.commit()
    connection.close()
    report = dashboard(learning.repository, deep=True)["health"]
    assert report["status"] == "Problem"
    messages = {notice["source"]: notice["message"] for notice in report["notifications"]}
    assert "learning_models" in messages["database"]
    assert "champion checkpoint failed verification" in messages["models"]
    # Reading changed nothing: the champion and its history are as they were.
    assert learning.champion()["model_id"] == damaged
    assert main(["health", "--db", str(learning.repository.path)]) == 1


def test_backups_and_disk_space_raise_notifications(tmp_path, monkeypatch):
    learning = learning_on(tmp_path / "backups.sqlite3", RANDOM[:60])
    # Before any training the dashboard and its health report work too.
    untrained = dashboard(learning.repository)["health"]
    assert untrained["models"]["models"][0]["evaluated"] == 0
    assert untrained["budget"]["budget"] is None
    backups = BackupManager(learning.repository, tmp_path / "kept")
    missing = monitoring.backup_health(backups)
    assert missing["latest"] is None and missing["notifications"][0]["level"] == "warning"
    backups.create_backup(reason="manual")
    current = monitoring.backup_health(backups)
    assert current["readable"] and current["notifications"] == []
    assert current["count"] == 1

    class Small:
        free, total = 100 * 1024**2, 1024**3

    monkeypatch.setattr(monitoring.shutil, "disk_usage", lambda _folder: Small)
    resources = monitoring.resource_health(learning.repository, settings={"profile": "light"})
    assert resources["notifications"][0]["level"] == "error"
    assert resources["training"]["profile"] == "light"


def test_exports_hold_the_complete_learning_history_and_diagnostics(tmp_path, capsys):
    numbers = patterned(400)
    learning = learning_on(tmp_path / "history.sqlite3", numbers)
    learning.train()
    learning.repository.import_records(history(numbers + RANDOM[:60]), source_name="test")
    learning.observe()
    store = learning.store
    assert learning.champion()["model_id"] == "equal_chances-v1"  # rolled back

    saved = export_learning(learning.repository, tmp_path / "learning")
    artifacts = saved["artifacts"]
    events = rows(artifacts["learning_events_csv"])
    assert len(events) == len(store.events())
    assert {event["kind"] for event in events} >= {"champion_set", "promoted", "rolled_back"}
    assert len(rows(artifacts["model_versions_csv"])) == len(store.models())
    assert [item["how"] for item in saved["budget_history"]] == [
        "champion_set",
        "promoted",
        "rolled_back",
    ]
    assert all(item["spent"] <= item["budget"] for item in saved["budget_history"])
    assert all(run["adaptation"] for run in saved["training_history"])
    markdown = open(artifacts["report_md"], encoding="utf-8").read()
    assert "## Health and reliability" in markdown

    code = main(
        ["diagnostics", "--db", str(learning.repository.path), "--output-dir", str(tmp_path)]
    )
    result = json.loads(capsys.readouterr().out)
    assert code == 0, result["notifications"]
    written = json.loads(open(result["artifacts"]["diagnostics_json"], encoding="utf-8").read())
    assert written["health"]["database"]["integrity"]["ok"]
    assert written["database"]["tables"]["learning_events"] == len(store.events())
    assert written["packages"]["numpy"]
    assert len(written["budget_history"]) == 3
    text = json.dumps(written).lower()
    assert "secret" not in text and "token" not in text
    assert (
        "# WinGo AI Research diagnostics"
        in open(result["artifacts"]["diagnostics_md"], encoding="utf-8").read()
    )
    assert main(["health", "--db", str(learning.repository.path)]) == 0
    assert json.loads(capsys.readouterr().out)["database"]["integrity"]["ok"]


# --- the desktop app -----------------------------------------------------------------------


def idle(qtbot, window):
    qtbot.waitUntil(lambda: not window._busy and window._training_job is None, timeout=60_000)


def test_ai_dashboard_shows_health_and_refreshes_after_imports_and_training(qtbot, tmp_path):
    window = MainWindow(tmp_path / "ui.sqlite3")
    qtbot.addWidget(window)
    idle(qtbot, window)
    LearningStore(window.repository).set_automatic(False)
    window.repository.import_records(history(RANDOM[:200]), source_name="test")
    window.refresh()
    idle(qtbot, window)
    assert window.health["database"]["integrity"]["ok"]
    window.learning_button.click()
    idle(qtbot, window)
    view = window.learning
    health_tab = next(
        index
        for index in range(view.views.count())
        if view.views.tabText(index) == "Health and reliability"
    )
    assert view.views.widget(health_tab) is not None
    assert view.health_cards["database"][0].text() == "Passed"
    assert view.health_table.rowCount() == 19
    assert view.diagnostics_button.isEnabled()
    assert view.report["record_count"] == 200

    # An import while the dashboard is open refreshes it without any click.
    window.repository.import_records(history(RANDOM[:260]), source_name="test")
    window.refresh()
    idle(qtbot, window)
    qtbot.waitUntil(lambda: view.report["record_count"] == 260, timeout=30_000)

    # So does a finished training cycle.
    assert view.report["training"]["finished_cycles"] == 0
    view.train_button.click()
    idle(qtbot, window)
    qtbot.waitUntil(lambda: view.report["training"]["finished_cycles"] == 1, timeout=60_000)
    assert view.budget_table.rowCount() == 4
    window.export_diagnostics(tmp_path / "diagnostics")
    idle(qtbot, window)
    assert "Diagnostic report exported" in view.outcome.text()


def test_control_panel_shows_a_failed_integrity_check(qtbot, tmp_path, monkeypatch):
    window = MainWindow(tmp_path / "panel.sqlite3")
    qtbot.addWidget(window)
    idle(qtbot, window)
    LearningStore(window.repository).set_automatic(False)
    window.repository.import_records(history(RANDOM[:120]), source_name="test")
    window.refresh()
    idle(qtbot, window)
    assert "Health" not in window.session_panel.error.text()
    connection = sqlite3.connect(window.repository.path)
    connection.execute("DROP TRIGGER learning_events_no_delete")
    connection.commit()
    connection.close()
    monkeypatch.setattr(monitoring, "INTEGRITY_INTERVAL", timedelta(0))
    window.refresh()
    idle(qtbot, window)
    assert "Health: The database failed its integrity check" in window.session_panel.error.text()

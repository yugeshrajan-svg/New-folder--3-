from dataclasses import replace
from random import Random

from pattern_helpers import history

from wingo_ai_research.database import HistoryRepository
from wingo_ai_research.training_controller import TrainingController


def test_schedule_refresh_and_restart(tmp_path):
    repo = HistoryRepository(tmp_path / "history.sqlite3")
    repo.initialize()
    rows = history(Random(42).choices(range(10), k=200))
    repo.import_records(rows[:30], source_name="test")
    controller = TrainingController(repo)
    assert controller.tick().status == "waiting"
    repo.import_records(rows[30:], source_name="test")
    controller.worker.learning.store.set_automatic(False)
    assert controller.tick().status == "waiting"
    assert controller.features.is_current()
    assert not controller.worker.jobs()
    controller.worker.learning.store.set_automatic(True)
    assert controller.tick().status == "retained"
    details = controller.worker.learning.store.runs()[0]["details"]
    assert details["catalogue_features"] == 618
    decisions = details["model_decisions"]
    assert len(decisions) == 19
    assert decisions["random_forest"]["action"] == "skipped"
    assert decisions["random_forest"]["reason"]
    assert TrainingController(repo).tick().status == "waiting"
    assert len(controller.worker.jobs()) == 1


def test_conflicting_event_order_blocks_training(tmp_path):
    repo = HistoryRepository(tmp_path / "history.sqlite3")
    repo.initialize()
    rows = history([1, 2] * 80)
    rows[0] = replace(rows[0], timestamp_kind="event", timestamp=rows[-1].timestamp)
    rows[1] = replace(rows[1], timestamp_kind="event")
    repo.import_records(rows, source_name="test")
    state = TrainingController(repo).refresh()
    assert not state.scheduled
    assert "conflict" in state.learning.message


def test_feedback_survives_restart_and_interval_controls_retraining(tmp_path):
    from wingo_ai_research.advanced_models import unpack
    from wingo_ai_research.feature_engine import CATALOGUE

    repo = HistoryRepository(tmp_path / "history.sqlite3")
    repo.initialize()
    rows = history(Random(42).choices(range(10), k=300))
    repo.import_records(rows[:200], source_name="test")
    controller = TrainingController(repo)
    assert controller.tick().status == "retained"
    store = controller.worker.learning.store
    store.set_retrain_every(60)
    repo.import_records(rows[200:259], source_name="test")
    assert controller.tick().rounds_needed == 1
    feedback = store.feedback()
    assert feedback["last_period"] == "259"
    assert not store.feedback(before=201)
    assert store.feedback(before=260) == feedback
    assert feedback["scores"]["number"]["evaluated"] == 59
    assert any(finding["cause"] == "underfitting" for finding in feedback["analysis"]["findings"])
    miss = next(row for row in store.evaluations("run_id IS NULL AND number_correct=0"))
    assert len(unpack(miss["input_snapshot"]["catalogue_values"])) == len(CATALOGUE) == 618
    assert miss["model_version"] == 1
    reopened = TrainingController(repo)
    assert reopened.tick().rounds_needed == 1
    assert sum(event["kind"] == "feedback" for event in store.events()) == 1

    repo.import_records(rows[259:260], source_name="test")
    update = reopened.tick()
    run = store.runs()[-1]
    report = store.reports()[update.run_id]
    assert run["details"]["retrain_every"] == 60
    assert run["details"]["model_changes"]
    assert report["decision"]["against_equal_chances"]
    accuracy = report["accuracy_comparison"]["number"]
    assert (
        accuracy["updated"]
        == accuracy["candidate" if report["decision"]["improved"] else "previous"]
    )
    for entry in report["validation"].values():
        number = entry["scores"]["number"]
        assert number["correct"] + number["incorrect"] == run["test_rounds"]


def test_cli_import_runs_due_training(tmp_path, capsys):
    import json

    from wingo_ai_research.__main__ import main

    records = history(Random(8).choices(range(10), k=200))
    path = tmp_path / "history.csv"
    path.write_text(
        "period_id,number,colour,size,timestamp\n"
        + "".join(
            f"{row.period_id},{row.number},{row.colour},{row.size},{row.timestamp.isoformat()}\n"
            for row in records
        ),
        encoding="utf-8",
    )
    database = str(tmp_path / "history.sqlite3")
    assert main(["import-csv", str(path), "--db", database]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["import"]["inserted"] == 200
    assert report["scheduled_training"]["status"] == "retained"
    assert main(["self-learning", "--retrain-every", "75", "--db", database]) == 0
    assert json.loads(capsys.readouterr().out)["retrain_every"] == 75


def test_pause_survives_restart_and_resume_keeps_the_trial(tmp_path):
    from wingo_ai_research.learning_store import LearningStore

    repo = HistoryRepository(tmp_path / "pause.sqlite3")
    repo.initialize()
    repo.import_records(history(Random(42).choices(range(10), k=200)), source_name="test")
    controller = TrainingController(repo)
    action = None

    def stage(message):
        nonlocal action
        if "trial 2 " in message:
            action = "pause"

    paused = controller.run(stage=stage, control=lambda: action)
    assert paused.status == "paused"
    first = controller.worker.file.latest()
    assert first["state"] == "paused"
    trials = controller.worker.file.optimization_history()
    assert trials and trials[0]["number"] == 1
    assert LearningStore(repo).runs() == []

    reopened = TrainingController(repo)
    assert reopened.tick().status == "waiting"
    assert reopened.worker.file.latest()["id"] == first["id"]
    assert reopened.run(resume=True).status == "retained"
    assert reopened.worker.file.latest()["id"] != first["id"]
    matching = [
        row
        for row in reopened.worker.file.optimization_history()
        if row["search_key"] == trials[0]["search_key"] and row["number"] == 1
    ]
    assert len(matching) == 1


def test_recovery_honors_manual_origin_and_explicit_stop(tmp_path):
    from wingo_ai_research.learning_store import LearningStore

    repo = HistoryRepository(tmp_path / "restart.sqlite3")
    repo.initialize()
    repo.import_records(history(Random(42).choices(range(10), k=200)), source_name="test")
    store = LearningStore(repo)
    store.set_automatic(False)
    controller = TrainingController(repo)
    shutdown = controller.run(control=lambda: "shutdown")
    assert shutdown.status == "interrupted"
    assert controller.worker.file.latest()["state"] == "recoverable"
    assert TrainingController(repo).tick().status == "retained"
    assert TrainingController(repo).worker.file.latest()["recovery_of"] is not None

    stopped = controller.run(control=lambda: "pause")
    # The finished cycle is independent, so more data is needed before there is work to pause.
    assert stopped.status == "waiting"
    extra = history(Random(51).choices(range(10), k=100), periods=range(201, 301))
    repo.import_records(extra, source_name="test")
    assert controller.run(control=lambda: "pause").status == "paused"
    assert controller.control("stop")["state"] == "stopped"
    store.set_automatic(True)
    assert not TrainingController(repo).refresh().scheduled

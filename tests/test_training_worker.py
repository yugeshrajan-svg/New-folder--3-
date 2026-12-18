import json
import os
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest
from pattern_helpers import history

from wingo_ai_research import training_worker
from wingo_ai_research.__main__ import main
from wingo_ai_research.database import HistoryRepository
from wingo_ai_research.integration import HistoryBatch, collect, dashboard_state
from wingo_ai_research.learning_metrics import REFERENCE, TARGETS, chance_baselines
from wingo_ai_research.learning_models import CheckpointError, LearningError, expected_labels
from wingo_ai_research.learning_report import dashboard, render_learning_report
from wingo_ai_research.model_registry import ADVANCED
from wingo_ai_research.self_learning import SelfLearning
from wingo_ai_research.training_jobs import Resources, TrainingFile
from wingo_ai_research.training_worker import TrainingService

RANDOM = np.random.default_rng(8).integers(0, 10, 2400).tolist()
LIGHT = Resources("light")


def stored(path, numbers):
    repository = HistoryRepository(path)
    repository.initialize()
    repository.import_records(history(numbers), source_name="test")
    return repository


def test_small_histories_train_only_the_six_models_in_this_process(tmp_path):
    service = TrainingService(stored(tmp_path / "a.sqlite3", RANDOM[:200]))
    update = service.run()
    assert update.status == "retained"
    assert len(service.learning.store.models()) == 6
    job = service.jobs()[0]
    assert (job["state"], job["pid"], job["done"]) == ("finished", os.getpid(), job["total"])


@pytest.fixture(scope="module")
def trained(tmp_path_factory):
    repository = stored(tmp_path_factory.mktemp("worker") / "a.sqlite3", RANDOM[:1400])
    stages = []
    update = TrainingService(repository).run(resources=LIGHT, stage=stages.append)
    return repository, update, stages


def test_advanced_models_train_in_their_own_process(trained):
    repository, update, stages = trained
    assert update.status == "retained"
    service = TrainingService(repository)
    assert service.jobs()[0]["pid"] != os.getpid()
    assert stages and "Predicting rounds no model has seen" in stages
    names = {row["model_name"] for row in service.learning.store.models().values()}
    assert {"bayesian", "online"} < names
    assert not {"random_forest", "xgboost", "gru"} & names  # too few rounds for these
    run = service.learning.store.runs()[0]
    assert run["details"]["drift"]["changed"] is False
    assert run["details"]["failed_models"] == {}
    # Every model predicted every test round, and all of it is kept.
    counts = service.learning.store.counts()
    assert counts["evaluated"] == run["test_rounds"] * len(names)


def test_report_covers_advanced_models(trained):
    report = dashboard(trained[0])
    assert "Bayesian averaging" in {view["title"] for view in report["views"]}
    for analysis in report["latest_cycle"]["models"].values():
        assert len(analysis["findings"]) == 10
    text = render_learning_report(report)
    assert "## Model types" in text and "## What chance alone scores" in text
    json.dumps(report, allow_nan=False)


def test_ensembles_refuse_changed_members(trained, monkeypatch):
    store = SelfLearning(trained[0]).store
    models = store.models()
    ensemble = next((key for key in models if key.startswith("weighted_ensemble")), None)
    if ensemble is None:
        pytest.skip("too few model types are installed for an ensemble")
    members = store.load_model(ensemble).members
    assert len(members) >= 3
    changed = {key: {**row, "checkpoint_sha256": "0" * 64} for key, row in models.items()}
    monkeypatch.setattr(store, "models", lambda: changed)
    with pytest.raises(CheckpointError, match="changed since"):
        store.load_model(ensemble)


def test_a_stopped_search_continues_with_finished_model_types(tmp_path, monkeypatch):
    learning = SelfLearning(stored(tmp_path / "a.sqlite3", RANDOM[:1400]))
    seen = []

    def stage(text):
        seen.append(text)

    update = learning.train(
        resources=LIGHT, stage=stage, stop=lambda: any("Online" in text for text in seen)
    )
    assert update.status == "interrupted"
    assert learning.store.models() == {}
    tried = []
    original = ADVANCED["bayesian"].fit
    monkeypatch.setitem(
        ADVANCED,
        "bayesian",
        replace(ADVANCED["bayesian"], fit=lambda *args: tried.append(1) or original(*args)),
    )
    assert learning.train(resources=LIGHT).status == "retained"
    assert len(tried) == 1  # only the final fit; the search result was kept


def test_one_failing_library_does_not_end_the_cycle(tmp_path, monkeypatch):
    def broken(*_):
        raise RuntimeError("library fault")

    monkeypatch.setitem(ADVANCED, "online", replace(ADVANCED["online"], fit=broken))
    learning = SelfLearning(stored(tmp_path / "a.sqlite3", RANDOM[:1400]))
    assert learning.train(resources=LIGHT).status == "retained"
    details = learning.store.runs()[0]["details"]
    assert details["failed_models"] == {"online": "RuntimeError: library fault"}
    assert any(key.startswith("bayesian") for key in details["models"])


def test_a_killed_worker_is_reported_and_the_next_start_recovers(tmp_path, monkeypatch):
    service = TrainingService(stored(tmp_path / "a.sqlite3", RANDOM[:1400]))
    launch, processes = service._launch, []

    def remember(*args):
        processes.append(launch(*args))
        return processes[-1]

    monkeypatch.setattr(service, "_launch", remember)

    def kill(_):
        processes[0].kill()

    with pytest.raises(LearningError, match="ended unexpectedly"):
        service.run(resources=LIGHT, stage=kill)
    assert service.jobs()[0]["state"] == "failed"
    assert service.run(resources=LIGHT).status == "retained"


def test_stop_reaches_the_worker(tmp_path):
    service = TrainingService(stored(tmp_path / "a.sqlite3", RANDOM[:1400]))
    update = service.run(resources=LIGHT, stop=lambda: True)
    assert update.status == "interrupted"
    assert service.jobs()[0]["stop_requested"]


def test_a_second_start_follows_the_running_job(tmp_path):
    repository = stored(tmp_path / "a.sqlite3", RANDOM[:200])
    file = TrainingFile(repository.path)
    job, mine = file.claim(manual=True, resources=LIGHT)
    assert mine
    updates = []
    follower = threading.Thread(target=lambda: updates.append(TrainingService(repository).run()))
    follower.start()
    time.sleep(0.5)
    assert SelfLearning(repository).store.runs() == []
    training_worker.perform(SelfLearning(repository), file, job["id"], manual=True, resources=LIGHT)
    follower.join(30)
    assert updates[0].status == "retained"
    assert len(SelfLearning(repository).store.runs()) == 1


def test_a_silent_job_is_replaced(tmp_path, monkeypatch):
    file = TrainingFile(stored(tmp_path / "a.sqlite3", RANDOM[:60]).path)
    first, _ = file.claim(manual=True, resources=LIGHT)
    assert file.claim(manual=True, resources=LIGHT) == (file.job(first["id"]), False)
    monkeypatch.setattr("wingo_ai_research.training_jobs.HEARTBEAT_LIMIT", -timedelta(seconds=1))
    second, mine = file.claim(manual=True, resources=LIGHT)
    assert mine and second["id"] != first["id"]
    assert file.job(first["id"])["state"] == "lost"
    file.update(first["id"], state="finished")  # a late answer from the old process
    assert file.job(first["id"])["state"] == "lost"


def test_later_results_never_change_earlier_advanced_predictions(tmp_path):
    numbers = RANDOM[:1400]
    changed = numbers[:1360] + [(number + 5) % 10 for number in numbers[1360:]]
    results = []
    for name, values in (("a", numbers), ("b", changed)):
        learning = SelfLearning(stored(tmp_path / f"{name}.sqlite3", values))
        learning.train(resources=LIGHT)
        results.append(
            {
                (row["model_id"], int(row["period_id"])): row["number_probabilities"]
                for row in learning.store.evaluations()
            }
        )
    first, second = results
    assert first.keys() == second.keys()
    assert any(key[0].startswith("online") for key in first)
    assert all(second[key] == value for key, value in first.items() if key[1] <= 1361)


def test_larger_histories_wait_for_more_new_rounds(tmp_path):
    repository = stored(tmp_path / "a.sqlite3", RANDOM)
    learning = SelfLearning(repository)
    learning.train(resources=LIGHT)
    trained = learning.store.runs()[0]["details"]["training_rounds"]
    assert trained > 1000
    waiting = learning.observe()
    assert waiting.rounds_needed == int(0.1 * trained)


def test_chance_baselines_match_a_count_over_all_ten_numbers():
    labels = [(number, *expected_labels(number)) for number in range(10)]
    rows = {(row["definition"], row["naming"]): row for row in chance_baselines()}
    assert rows["Number", "any label"]["accuracy"] == pytest.approx(0.1)
    assert rows["Exact colour", "red or green"]["accuracy"] == pytest.approx(
        sum(colour == "red" for _, colour, _ in labels) / 10
    )
    assert rows["Exact colour", "red+violet"]["accuracy"] == pytest.approx(0.1)
    assert rows["Big/Small", "any label"]["accuracy"] == pytest.approx(0.5)
    for member, share in (("red", 0.5), ("green", 0.5), ("violet", 0.2)):
        counted = sum(member in colour for _, colour, _ in labels) / 10
        row = rows[f"Result includes {member}", f"yes to {member}"]
        assert row["accuracy"] == pytest.approx(counted) == pytest.approx(share)
    # Average score of the equal-chances forecast over the ten equally likely results.
    from wingo_ai_research.learning_metrics import LABELS

    names = {"number": "Number", "colour": "Exact colour", "size": "Big/Small"}
    for part, target in enumerate(TARGETS):
        shares = REFERENCE[target]
        actual = [LABELS[target].index(str(row[part])) for row in labels]
        loss = np.mean([-np.log(shares[code]) for code in actual])
        brier = np.mean([((shares - np.eye(len(shares))[code]) ** 2).sum() for code in actual])
        row = next(row for key, row in rows.items() if key[0] == names[target])
        assert row["log_loss"] == pytest.approx(loss)
        assert row["brier"] == pytest.approx(brier)


class Page:
    name = "https://example.test/history"

    def __init__(self, authorized, rows):
        self.authorized, self.rows = authorized, rows

    def read(self):
        return HistoryBatch(self.rows, datetime(2026, 12, 1, 10, tzinfo=UTC)) if self.rows else None


def test_history_sources_need_permission_and_use_the_normal_import(tmp_path):
    repository = HistoryRepository(tmp_path / "a.sqlite3")
    rows = [{"period": "7", "number": 7, "colour": "green", "size": "big"}]
    with pytest.raises(PermissionError):
        collect(Page(False, rows), repository)
    assert not repository.path.exists()
    assert collect(Page(True, []), repository) is None
    assert collect(Page(True, rows), repository).insertion.inserted == 1
    assert collect(Page(True, rows), repository).insertion.duplicates == 1


def test_dashboard_state_reports_research_status_without_a_forecast(trained):
    state = dashboard_state(trained[0])
    assert (state.record_count, state.latest_period) == (1400, "1400")
    assert state.champion == "Equal chances v1"
    assert state.training == "waiting"
    assert state.reliability.startswith("Reference")
    assert not any("predict" in name for name in state.__slots__)


def test_registry_command(trained, capsys):
    assert main(["model-registry", "--db", str(trained[0].path)]) == 0
    result = json.loads(capsys.readouterr().out)
    status = {row["name"]: row["status"] for row in result["models"]}
    assert status["markov_1"] == status["bayesian"] == "active"
    assert status["lstm"] == "waiting for data"
    assert result["jobs"][0]["state"] == "finished"
    assert len(result["chance_baselines"]) == 8


def test_custom_mode_round_trips_and_ram_guard_saves_checkpoint(tmp_path, monkeypatch):
    repository = stored(tmp_path / "resources.sqlite3", RANDOM[:200])
    file = TrainingFile(repository.path)
    resources = Resources(
        "custom", gpu=False, cpu_threads=1, trial_limit=7, time_limit=9, ram_mib=64
    )
    monkeypatch.setattr(training_worker, "_memory_mib", lambda: (82.0, 91.0))
    job, mine = file.claim(manual=True, resources=resources)
    assert mine and Resources.from_job(job) == resources
    update = training_worker.perform(
        SelfLearning(repository), file, job["id"], manual=True, resources=resources
    )
    assert update.status == "limited"
    saved = file.job(job["id"])
    assert saved["state"] == "limited"
    assert saved["usage"]["ram_mib"] == 82.0
    assert saved["resources"]["trials"] == 7
    assert Resources("full").profile == "advanced"


def test_gpu_failure_retries_once_on_cpu():
    from wingo_ai_research.advanced_models import Compute, _fit_with_device

    calls, devices = [], []

    def fit(kind):
        calls.append(kind)
        if kind == "cuda":
            raise RuntimeError("device unavailable")
        return kind

    machine = Compute(device="cuda", device_update=lambda kind, note: devices.append((kind, note)))
    assert _fit_with_device("XGBoost", fit, machine) == "cpu"
    assert _fit_with_device("XGBoost", fit, machine) == "cpu"
    assert calls == ["cuda", "cpu", "cpu"]
    assert devices[-1][0] == "cpu"

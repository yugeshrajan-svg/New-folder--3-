import json
import sqlite3
from datetime import timedelta

import numpy as np
import pytest
from pattern_helpers import history, sequence

from wingo_ai_research import dataset_governance as dg
from wingo_ai_research.__main__ import main
from wingo_ai_research.csv_import import parse_csv
from wingo_ai_research.database import HistoryRepository
from wingo_ai_research.feature_engine import CATALOGUE_VERSION
from wingo_ai_research.learning_models import (
    FAMILIES,
    LearningError,
    Model,
    build_rounds,
    design_columns,
    fit_model,
    select_features,
    tune,
)
from wingo_ai_research.learning_report import dashboard, export_learning
from wingo_ai_research.self_learning import SelfLearning
from wingo_ai_research.service import ImportService

RANDOM = np.random.default_rng(8).integers(0, 10, 700).tolist()


def patterned(count, seed=5, step=3, strength=0.6):
    """Mostly last number plus ``step``, otherwise random."""
    rng = np.random.default_rng(seed)
    numbers = [0]
    for _ in range(count - 1):
        follow, other = rng.random() < strength, int(rng.integers(0, 10))
        numbers.append((numbers[-1] + step) % 10 if follow else other)
    return numbers


def learning_on(path, numbers, periods=None):
    repository = HistoryRepository(path)
    repository.initialize()
    add(repository, numbers, periods)
    return SelfLearning(repository)


def add(repository, numbers, periods=None):
    repository.import_records(history(numbers, periods=periods), source_name="test")


def kinds(learning):
    return [event["kind"] for event in reversed(learning.store.events())]


def predicted(learning):
    return {
        (row["model_id"], row["period_id"]): row["number_probabilities"]
        for row in learning.store.evaluations()
    }


def test_later_results_never_change_earlier_predictions(tmp_path):
    changed = RANDOM[:180] + [(number + 5) % 10 for number in RANDOM[180:200]]
    first = learning_on(tmp_path / "a.sqlite3", RANDOM[:200])
    second = learning_on(tmp_path / "b.sqlite3", changed)
    first.train()
    second.train()
    a, b = predicted(first), predicted(second)
    assert a.keys() == b.keys()
    early = [key for key in a if int(key[1]) <= 181]
    assert len(early) > 400
    assert all(a[key] == b[key] for key in early)
    assert any(a[key] != b[key] for key in a if int(key[1]) > 181)


def test_nothing_crosses_a_missing_period(tmp_path):
    periods = [*range(1, 101), *range(111, 161)]
    learning = learning_on(tmp_path / "gap.sqlite3", RANDOM[:150], periods)
    learning.train()
    rows = learning.store.evaluations()
    tested = {int(row["period_id"]) for row in rows}
    needed = learning.store.runs()[0]["details"]["past_results"]
    assert needed == 10  # 20 past results would cost more than a tenth of the rounds
    assert not tested & set(range(101, 111 + needed))  # missing, or too soon after the gap
    after = next(row for row in rows if row["period_id"] == str(111 + needed))
    assert after["input_snapshot"]["latest_numbers"] == RANDOM[105:110][::-1]
    assert after["past_results"] == needed


def test_random_history_keeps_equal_chances_and_test_rounds_are_used_once(tmp_path):
    learning = learning_on(tmp_path / "random.sqlite3", RANDOM[:300])
    result = learning.train()
    assert result.status == "retained"
    assert learning.champion()["model_id"] == "equal_chances-v1"
    assert learning.train().status == "waiting"
    add(learning.repository, RANDOM[:360])
    assert learning.observe().scored_predictions == 60
    assert learning.observe().rounds_needed == 40  # nothing is scored twice
    add(learning.repository, RANDOM[:400])
    assert learning.observe().status == "due"
    learning.train(manual=False)
    first, second = learning.store.runs()
    assert int(second["test_first_period"]) > int(first["test_last_period"])
    assert second["details"]["error_allowance"] < first["details"]["error_allowance"]


def test_training_refuses_periods_inside_a_reserved_prospective_holdout(tmp_path):
    learning = learning_on(tmp_path / "holdout.sqlite3", RANDOM[:300])
    period_ids = sorted(
        (record.period_id for record in learning.repository.fetch_records()), key=int
    )
    store = dg.GovernanceStore(learning.repository)
    store.initialize()
    dg.reserve_prospective_holdout(
        store,
        learning.repository,
        dataset_version=dg.DEFAULT_DATASET_VERSION,
        cutoff_period=period_ids[len(period_ids) // 2],
        feature_catalogue_version=CATALOGUE_VERSION,
    )
    with pytest.raises(LearningError, match="holdout"):
        learning.train()

    # The same history trains normally when nothing has been reserved.
    unreserved = learning_on(tmp_path / "no_holdout.sqlite3", RANDOM[:300])
    assert unreserved.train().status in ("retained", "promoted")


def test_real_pattern_is_promoted_and_rolled_back_when_it_stops(tmp_path):
    numbers = patterned(400)
    learning = learning_on(tmp_path / "pattern.sqlite3", numbers)
    result = learning.train()
    assert result.status == "promoted", result.message
    champion = learning.champion()
    assert champion["model_id"] == result.decision["challenger_id"]
    assert champion["previous"] == "equal_chances-v1"

    add(learning.repository, numbers + RANDOM[:60])
    learning.observe()
    assert learning.champion()["model_id"] == "equal_chances-v1"
    assert kinds(learning)[-1] == "rolled_back"
    # The failed model and all its predictions stay stored.
    assert champion["model_id"] in learning.store.models()
    assert any(row["model_id"] == champion["model_id"] for row in learning.store.evaluations())


def test_interrupted_training_continues_after_a_restart(tmp_path):
    whole = learning_on(tmp_path / "whole.sqlite3", RANDOM[:200])
    whole.train()
    parts = learning_on(tmp_path / "parts.sqlite3", RANDOM[:200])
    done = []
    stopped = parts.train(
        stop=lambda: len(done) == 20, progress=lambda count, total: done.append(count)
    )
    assert stopped.status == "interrupted"
    assert parts.store.counts()["evaluated"] == 20 * 6

    restarted = SelfLearning(HistoryRepository(parts.repository.path))
    assert restarted.observe().causes == ("interrupted training",)
    assert restarted.train(manual=False).status == "retained"
    assert predicted(restarted) == predicted(whole)
    assert kinds(restarted)[-4:] == ["started", "interrupted", "resumed", "retained"]


def test_stopping_while_tuning_changes_nothing(tmp_path):
    learning = learning_on(tmp_path / "stop.sqlite3", RANDOM[:200])
    assert learning.train(stop=lambda: True).status == "interrupted"
    assert learning.store.runs() == [] and learning.store.models() == {}


def test_open_run_is_abandoned_when_earlier_history_changes(tmp_path):
    periods = [*range(1, 60), *range(61, 201)]
    learning = learning_on(tmp_path / "late.sqlite3", RANDOM[:199], periods)
    done = []
    learning.train(stop=lambda: len(done) == 5, progress=lambda *step: done.append(step))
    add(learning.repository, [4], [60])
    assert learning.train().status == "retained"
    assert "abandoned" in kinds(learning)
    assert len(learning.store.runs()) == 2


def test_damaged_champion_checkpoint_brings_the_previous_model_back(tmp_path):
    numbers = patterned(400)
    learning = learning_on(tmp_path / "damaged.sqlite3", numbers)
    learning.train()
    damaged = learning.champion()["model_id"]
    connection = sqlite3.connect(learning.repository.path)
    connection.execute("DROP TRIGGER learning_models_no_update")
    connection.execute(
        "UPDATE learning_models SET checkpoint=replace(checkpoint,'0.1','0.2') WHERE model_id=?",
        (damaged,),
    )
    connection.commit()
    connection.close()
    add(learning.repository, patterned(420))
    assert learning.observe().status != "failed"
    assert learning.champion()["model_id"] == "equal_chances-v1"
    rollback = next(event for event in learning.store.events() if event["kind"] == "rolled_back")
    assert "recorded hash" in rollback["details"]["reason"]


def test_checkpoints_restore_identical_models():
    rounds = build_rounds(sequence(RANDOM[:200]), latest=1000)
    for name, family in FAMILIES.items():
        model = fit_model(name, family.settings[-1], rounds, 10)
        chances = model.predict(rounds.inputs)
        np.testing.assert_allclose(chances.sum(axis=1), 1)
        assert (chances > 0).all()
        np.testing.assert_array_equal(
            Model.from_checkpoint(*model.to_checkpoint()).predict(rounds.inputs), chances
        )


def test_markov_shares_match_a_hand_count():
    rounds = build_rounds(sequence([1, 2, 1, 2, 1, 3]), latest=100)
    model = fit_model("markov_1", {"strength": 30}, rounds, 5)
    base = (np.bincount([1, 2, 1, 2, 1, 3], minlength=10) + 3) / 36
    after_one = (np.bincount([2, 2, 3], minlength=10) + 30 * base) / 33
    np.testing.assert_allclose(model.state["table"][1], after_one)
    np.testing.assert_allclose(model.predict(rounds.inputs)[0], base)  # nothing known yet


def test_feature_selection_sees_all_618_and_limits_itself_to_the_data():
    assert len({position for position, _ in design_columns(500)}) == 618
    rounds = build_rounds(sequence(patterned(600)), latest=1000)
    rows = rounds.take(rounds.inputs.past_results >= 10)
    columns, details = select_features(rows.inputs.features, rows.outcomes.numbers, 10, 3)
    assert len(columns) == 3 and details["best_adjusted_p"] < 1e-6
    small = rounds.take(slice(0, 70))
    state = fit_model("selected_features", {"features": 30, "penalty": 100}, small, 10).state
    assert len(state["columns"]) <= 3  # one per 20 rows
    noise = build_rounds(sequence(RANDOM[:300]), latest=1000)
    noisy = noise.take(noise.inputs.past_results >= 10)
    _, details = select_features(noisy.inputs.features, noisy.outcomes.numbers, 10, 3)
    assert details["best_adjusted_p"] > 0.05


def test_tuning_prefers_heavy_smoothing_on_noise_and_less_on_a_real_pattern():
    noise = build_rounds(sequence(RANDOM[:300]), latest=1000)
    real = build_rounds(sequence(patterned(400)), latest=1000)
    assert tune("markov_1", noise, 5).settings == {"strength": 1000}
    assert tune("markov_1", real, 5).settings["strength"] < 1000


def test_imports_score_new_rounds_and_survive_a_learning_failure(tmp_path, monkeypatch):
    learning = learning_on(tmp_path / "import.sqlite3", RANDOM[:200])
    learning.train()
    path = tmp_path / "more.csv"

    def write(first, last):
        rows = history(RANDOM[first - 1 : last], periods=range(first, last + 1))
        path.write_text(
            "period_id,number,colour,size,timestamp\n"
            + "".join(
                f"{row.period_id},{row.number},{row.colour},{row.size},"
                f"{(row.timestamp + timedelta(minutes=first - 1)).isoformat()}\n"
                for row in rows
            ),
            encoding="utf-8",
        )
        return parse_csv(path)

    service = ImportService(learning.repository)
    outcome = service.commit(write(201, 210))
    # Another source file starts a new run, so its first five rounds have too little history.
    assert outcome.learning_update.scored_predictions == 5
    assert outcome.learning_warning is None

    def broken(*_args, **_kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(SelfLearning, "_score_new_rounds", broken)
    outcome = service.commit(write(211, 220))
    assert outcome.insertion.inserted == 10
    assert outcome.learning_warning == "Import saved, but new rounds were not scored: disk full"


def test_dashboard_and_export_agree_with_the_stored_predictions(tmp_path):
    learning = learning_on(tmp_path / "view.sqlite3", RANDOM[:200])
    assert dashboard(learning.repository)["views"] == []
    learning.train()
    report = export_learning(learning.repository, tmp_path / "out")
    rows = learning.store.evaluations()
    for target in ("number", "colour", "size"):
        right = sum(row[f"{target}_correct"] for row in rows)
        assert report["totals"][target] == {"correct": right, "incorrect": len(rows) - right}
    assert len(report["views"]) == 13 and report["recommendations"]
    assert len(report["selector"]) == 26
    assert next((tmp_path / "out").glob("learning_*/model_streaks.csv")).is_file()
    assert all(len(view["errors"]["findings"]) == 10 for view in report["views"])
    lines = (tmp_path / "out").glob("learning_*/predictions.csv")
    assert len(next(lines).read_text(encoding="utf-8").splitlines()) == len(rows) + 1


def test_commands(tmp_path, capsys):
    learning = learning_on(tmp_path / "cli.sqlite3", RANDOM[:200])
    database = ["--db", str(learning.repository.path)]

    def run(*arguments):
        code = main([arguments[0], *database, *arguments[1:]])
        return code, json.loads(capsys.readouterr().out)

    code, result = run("self-learning")
    assert (code, result["status"]) == (0, "retained")
    assert run("learning-status")[1]["totals"]["rounds"] == 90
    code, result = run("error-analysis", "--output-dir", str(tmp_path / "out"))
    assert code == 0 and result["artifacts"]["report_md"].endswith("report.md")
    assert run("self-learning", "--automatic", "off")[1] == {"automatic_training": "off"}
    assert not learning.store.automatic()
    assert main(["learning-status", "--db", str(tmp_path / "none.sqlite3")]) == 2


@pytest.mark.parametrize("numbers", [[], RANDOM[:3], RANDOM[:60]])
def test_short_histories_wait(tmp_path, numbers):
    learning = learning_on(tmp_path / "short.sqlite3", numbers)
    assert learning.observe().status == "waiting"
    assert learning.train().status == "waiting"
    assert dashboard(learning.repository)["views"] == []


def test_manual_rollback_restores_verified_champion_and_preserves_history(tmp_path):
    learning = learning_on(tmp_path / "rollback.sqlite3", patterned(400))
    assert learning.train().status == "promoted"
    before = learning.champion()
    counts = learning.store.counts()
    restored = learning.rollback(before["model_id"])
    assert restored["model_id"] == "equal_chances-v1"
    assert learning.store.counts() == counts
    assert before["model_id"] in learning.store.models()
    assert kinds(learning)[-1] == "rolled_back"

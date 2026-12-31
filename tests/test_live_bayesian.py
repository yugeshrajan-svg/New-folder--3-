import json
import sqlite3

import numpy as np
import pytest
from test_research_preview import batch, preview  # noqa: F401

from wingo_ai_research import live_bayesian, method_comparison
from wingo_ai_research.advanced_models import fit_bayesian
from wingo_ai_research.learning_models import build_rounds
from wingo_ai_research.research_preview import MODEL_ID, read_snapshot, wait_for_background
from wingo_ai_research.self_learning import training_sequence
from wingo_ai_research.training_controller import TrainingController
from wingo_ai_research.ui.preview_details import PreviewDetails


@pytest.fixture
def live(preview, monkeypatch):  # noqa: F811
    repo, receiver, learning = preview
    monkeypatch.setattr(live_bayesian, "MIN_ROUNDS", 100)
    learning.store.set_preview_view("per_category")
    return repo, receiver, learning


def forecasts(store):
    with store.reader() as connection:
        return [dict(r) for r in connection.execute("SELECT * FROM live_bayesian ORDER BY id")]


def test_it_learns_exactly_what_the_trained_model_would_even_across_a_gap(preview):  # noqa: F811
    repo, receiver, _ = preview
    receiver.receive(
        batch(300, np.random.default_rng(3).integers(0, 10, 60).tolist()), desktop_schedules=True
    )
    records = repo.fetch_records()
    state, learned = live_bayesian.learn(records)
    rounds = build_rounds(training_sequence(records), latest=10**6)
    assert learned == len(records) == 180
    assert state == fit_bayesian(rounds, live_bayesian.SETTINGS, 0)


def test_the_shown_forecast_is_saved_before_the_slow_checks_and_learns_each_round(
    live, monkeypatch
):
    _, receiver, learning = live
    ready, refresh = [], TrainingController.refresh

    def slow(self, *args, **kwargs):
        ready.append([row["period_id"] for row in forecasts(learning.store)])
        return refresh(self, *args, **kwargs)

    monkeypatch.setattr(TrainingController, "refresh", slow)
    champion = learning.champion()
    for period, number in ((220, 7), (221, 3)):
        receiver.receive(batch(period, [number]), desktop_schedules=True)
        wait_for_background(learning.store)
    assert ready[0] == ["221"] and ready[-1] == ["221", "222"]
    rows = forecasts(learning.store)
    assert [row["learned_rounds"] for row in rows] == [121, 122]
    assert learning.champion() == champion
    with learning.store.reader() as connection:
        scored = live_bayesian.rows(connection, rows[0]["source_id"], rows[0]["game_id"])
    assert [row["actual_number"] for row in scored] == [3, None]
    assert scored[0]["number_correct"] == (rows[0]["predicted_number"] == 3)


@pytest.mark.parametrize("view", ["selected_features", "per_category", "both"])
def test_bayesian_and_selected_features_are_both_saved_before_the_slow_checks(
    preview,  # noqa: F811
    monkeypatch,
    view,
):
    """Whichever is shown, the other is ready at the same moment, so neither looks late
    beside the other. On 2026-12-22 the unshown one came 3-12 seconds after the shown one."""
    _, receiver, learning = preview
    monkeypatch.setattr(live_bayesian, "MIN_ROUNDS", 100)
    learning.store.set_preview_view(view)
    ready, refresh = [], TrainingController.refresh

    def slow(self, *args, **kwargs):
        with learning.store.reader() as connection:
            tables = {r[0] for r in connection.execute("SELECT name FROM sqlite_master")}
            ready.append(
                {
                    "bayesian": "live_bayesian" in tables
                    and bool(connection.execute("SELECT 1 FROM live_bayesian").fetchone()),
                    "v4": bool(
                        connection.execute(
                            "SELECT 1 FROM preview_forecasts WHERE model_id=?", (MODEL_ID,)
                        ).fetchone()
                    ),
                }
            )
        return refresh(self, *args, **kwargs)

    monkeypatch.setattr(TrainingController, "refresh", slow)
    receiver.receive(batch(220, [7]), desktop_schedules=True)
    wait_for_background(learning.store)
    assert ready[0] == {"bayesian": True, "v4": True}
    assert read_snapshot(learning.store, "220")["state"] == "ready"


def test_live_forecasts_are_permanent_and_never_made_after_the_result(live):
    _, receiver, learning = live
    receiver.receive(batch(220, [7]), desktop_schedules=True)
    wait_for_background(learning.store)
    with learning.store.writer() as connection:
        for statement in ("DELETE FROM live_bayesian", "UPDATE live_bayesian SET learned_rounds=1"):
            with pytest.raises(sqlite3.IntegrityError, match="permanent"):
                connection.execute(statement)
        names = [c[1] for c in connection.execute("PRAGMA table_info(live_bayesian)")][1:]
        chosen = ["'150'" if name == "period_id" else name for name in names]
        with pytest.raises(sqlite3.IntegrityError, match="already stored"):
            connection.execute(
                f"INSERT INTO live_bayesian ({','.join(names)}) "
                f"SELECT {','.join(chosen)} FROM live_bayesian"
            )


def test_a_short_history_says_how_many_rounds_are_missing(preview):  # noqa: F811
    _, receiver, learning = preview
    learning.store.set_preview_view("per_category")
    receiver.receive(batch(220, [7]), desktop_schedules=True)
    wait_for_background(learning.store)
    assert read_snapshot(learning.store, "220")["number"] is None


def comparison_data(monkeypatch, count):
    connection = sqlite3.connect(":memory:")
    connection.executescript(
        "CREATE TABLE learning_models (model_id, model_name);"
        "CREATE TABLE preview_forecasts (id INTEGER PRIMARY KEY, source_id, game_id, period_id, "
        "model_id, predicted_colour, predicted_size);"
    )
    names = ["bayesian", "equal_chances", *(f"m{i}" for i in range(6))]
    connection.executemany("INSERT INTO learning_models VALUES (?,?)", [(n, n) for n in names])
    rows = []
    for period in range(1, count + 1):
        rows.append(
            dict(
                period_id=str(period),
                actual_number=1,
                actual_colour="green",
                actual_size="small",
                predicted_colour="green",
                predicted_size="big",
                colour_probabilities=json.dumps([0.5 if period % 2 else 0.4, 0.1]),
                size_probabilities=json.dumps([0.5, 0.5]),
            )
        )
        for name in names:
            pick = "red" if name in ("bayesian", "equal_chances") else "green"
            connection.execute(
                "INSERT INTO preview_forecasts VALUES (NULL,'s','g',?,?,?,'small')",
                (str(period), name, pick),
            )
    monkeypatch.setattr(live_bayesian, "rows", lambda *_: rows)
    monkeypatch.setattr(method_comparison, "_CACHE", {})
    return connection


def test_the_comparison_scores_every_method_on_the_same_rounds_and_stops_at_the_end(
    monkeypatch, qtbot
):
    monkeypatch.setattr(method_comparison, "ROUNDS", 50)
    early = method_comparison.compare(comparison_data(monkeypatch, 40), "p", "s", "g", "40")
    assert (early["counted"], early["needed"]) == (40, 50)
    assert early["targets"]["colour"]["live"]["verdict"] == "Still counting"

    final = method_comparison.compare(comparison_data(monkeypatch, 60), "p", "s", "g", "60")
    colour, size = final["targets"]["colour"], final["targets"]["size"]
    assert final["counted"] == 50
    assert colour["live"]["accuracy"] == colour["vote"]["accuracy"] == 1
    assert colour["live"]["verdict"] == "Better than guessing"
    assert (colour["fixed"]["accuracy"], colour["fixed"]["longest_loss"]) == (0, 50)
    assert colour["fixed"]["verdict"] == "Not better than guessing"
    assert colour["confident"]["rounds"] == 25 and size["confident"]["rounds"] == 0

    details = PreviewDetails()
    qtbot.addWidget(details)
    details.render(dict(comparison=final))
    assert details.comparison.rowCount() == 8
    assert "50 of 50" in details.compared.text()
    details.render({})
    assert "not started" in details.compared.text()

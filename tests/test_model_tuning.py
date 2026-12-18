import numpy as np
import pytest
from pattern_helpers import sequence

from wingo_ai_research import model_tuning
from wingo_ai_research.advanced_models import Compute, sharpen
from wingo_ai_research.learning_models import EQUAL_CHANCES, Tuned, build_rounds, log_losses
from wingo_ai_research.model_registry import ADVANCED
from wingo_ai_research.model_tuning import (
    Budget,
    adaptive_weights,
    calibration_exponent,
    choose_members,
    drift_check,
    overfit_check,
    stacking_weights,
    tune_advanced,
    tune_ensemble,
)

RNG = np.random.default_rng(11)


def forecasts(count, sharpness):
    """Chances and results drawn from them; ``sharpness`` above 1 overstates the chances."""
    scores = RNG.normal(0, 0.8, (count, 10))
    honest = np.exp(scores) / np.exp(scores).sum(axis=1, keepdims=True)
    numbers = np.array([RNG.choice(10, p=row) for row in honest])
    return sharpen(honest, sharpness), numbers


def test_calibration_corrects_overconfident_and_worthless_forecasts():
    chances, numbers = forecasts(4000, 2.0)
    assert calibration_exponent(chances, numbers) == pytest.approx(0.5, abs=0.08)
    assert calibration_exponent(chances, RNG.permutation(numbers)) < 0.1
    flat = np.full((100, 10), 0.1)
    assert calibration_exponent(flat, numbers[:100]) == 1.0


def test_overfitting_needs_a_training_gain_and_a_later_loss():
    chance = np.log(10)
    better, worse = chance - 0.3, chance + 0.1
    noise = RNG.normal(0, 0.2, 500)
    assert overfit_check(np.full(500, better), worse + noise)["overfitted"]
    assert not overfit_check(np.full(500, better), better + noise)["overfitted"]
    assert not overfit_check(np.full(500, chance), worse + noise)["overfitted"]


def test_drift_is_found_where_it_happened_and_not_in_steady_data():
    steady = RNG.integers(0, 10, 900)
    assert not drift_check(steady)["changed"]
    changed = np.concatenate([steady[:600], RNG.integers(0, 6, 300)])
    result = drift_check(changed)
    assert result["changed"]
    assert abs(result["rounds_since_change"] - 300) < 40


def tuned(name, chances, numbers, overfitted=False):
    return Tuned(name, {}, log_losses(chances, numbers), (), {}, chances, 1.0, overfitted)


def test_ensembles_trust_the_useful_member_and_ignore_overfitted_ones():
    good, numbers = forecasts(1500, 1.0)
    noise, _ = forecasts(1500, 1.0)
    models = {
        "good": tuned("good", good, numbers),
        "noise": tuned("noise", noise, numbers),
        "overfitted": tuned("overfitted", good, numbers, overfitted=True),
    }
    assert choose_members(models) == [EQUAL_CHANCES, "good", "noise"]
    for name in ("weighted_ensemble", "stacking_ensemble"):
        found, members, weights = tune_ensemble(name, models, numbers, [500, 500, 500])
        assert members[int(np.argmax(weights))] == "good"
        assert found.losses.mean() < np.log(10)
        np.testing.assert_allclose(found.probabilities.sum(axis=1), 1)


def test_adaptive_weights_follow_recent_results():
    losses = np.array([[2.0] * 900 + [2.6] * 100, [2.3] * 1000])
    assert adaptive_weights(losses, {"rate": 1.0, "memory": 0})[0] > 0.99
    assert adaptive_weights(losses, {"rate": 1.0, "memory": 50})[0] < 0.01


def test_stacking_gives_noise_no_weight():
    noise, _ = forecasts(1500, 1.0)
    weights = stacking_weights(noise[None], RNG.integers(0, 10, 1500), {"penalty": 100})
    assert weights[0] < 0.1


@pytest.mark.parametrize("optuna", [True, False])
def test_search_keeps_the_simplest_settings_on_random_data(monkeypatch, optuna):
    if optuna:
        pytest.importorskip("optuna")
    else:
        monkeypatch.setattr(model_tuning, "installed", lambda library: False)
    numbers = np.random.default_rng(2).integers(0, 10, 900).tolist()
    rounds = build_rounds(sequence(numbers), latest=900)
    family = ADVANCED["bayesian"]
    with model_tuning.using(Compute()):
        result = tune_advanced(family, rounds, 10, Budget(5, 60))
    assert result.settings["strength"] == family.space(900)["strength"][0]
    assert result.scores[0]["search"].startswith("Optuna" if optuna else "random")
    assert not result.overfitted
    assert len(result.probabilities) == len(result.losses)


def test_optuna_resumes_after_committed_trials(tmp_path):
    from wingo_ai_research.learning_models import Interrupted
    from wingo_ai_research.training_jobs import TrainingFile

    pytest.importorskip("optuna")
    family = ADVANCED["bayesian"]
    numbers = np.random.default_rng(12).integers(0, 10, 700).tolist()
    data = build_rounds(sequence(numbers), latest=700)
    path = tmp_path / "history.sqlite3"
    work = TrainingFile(path)
    key = "resume-example"
    interrupted = False

    def report(message):
        nonlocal interrupted
        interrupted = "trial 3 " in message

    def stop():
        if interrupted:
            raise Interrupted

    def trial_log(file):
        return model_tuning.Trials(
            file.trial_records(key), lambda row: file.keep_trial(key, family.name, row)
        )

    with model_tuning.using(Compute(stop=stop)), pytest.raises(Interrupted):
        tune_advanced(family, data, 10, Budget(5, 60), report=report, trials=trial_log(work))
    assert [row["number"] for row in work.trial_records(key)] == [1, 2]

    restarted = TrainingFile(path)
    stages = []
    with model_tuning.using(Compute()):
        winner = tune_advanced(
            family, data, 10, Budget(5, 60), report=stages.append, trials=trial_log(restarted)
        )
    assert "trial 3 " in stages[0]
    assert sum(row["selected"] for row in winner.scores) == 1
    restarted.keep_tuned(key, winner)
    restarted.compact_search(key)
    assert [row["number"] for row in reversed(restarted.optimization_history())] == list(
        range(1, 6)
    )
    assert all(row["checkpoint"] is None for row in restarted.trial_records(key))


def test_ensemble_members_and_weights_use_only_earlier_validation():
    good, actual = forecasts(300, 1.0)
    models = {
        "good": tuned("good", good, actual),
        "copy": tuned("copy", good.copy(), actual),
        "uniform": tuned("uniform", np.full((len(actual), 10), 0.1), actual),
    }
    first, members, _ = tune_ensemble(
        "weighted_ensemble", models, actual, [100, 100, 100], budget=Budget(1, 60)
    )
    changed = actual.copy()
    changed[200:] = (changed[200:] + 2) % 10
    second, _, _ = tune_ensemble(
        "weighted_ensemble", models, changed, [100, 100, 100], budget=Budget(1, 60)
    )
    assert len(set(members) & {"good", "copy"}) == 1
    assert "uniform" not in members
    np.testing.assert_allclose(first.probabilities, second.probabilities)

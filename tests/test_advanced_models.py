import warnings

import numpy as np
import pytest
from pattern_helpers import sequence

from wingo_ai_research import advanced_models as advanced
from wingo_ai_research import recurrent
from wingo_ai_research.dataset_audit import expected_labels
from wingo_ai_research.feature_selection import ROWS_PER_INPUT, mutual_information, prepare
from wingo_ai_research.learning_models import Model, build_rounds, finished_model
from wingo_ai_research.model_registry import (
    ADVANCED,
    ENSEMBLES,
    active_families,
    registry_status,
)

LEVEL = 10
SINGLE = [name for name in ADVANCED if name not in ENSEMBLES]


def joint_pattern(count, seed=3):
    """Two earlier results together make small numbers likely."""
    rng = np.random.default_rng(seed)
    numbers = rng.integers(0, 10, count)
    for index in range(5, count):
        if numbers[index - 3] >= 5 and numbers[index - 5] % 2 == 0 and rng.random() < 0.6:
            numbers[index] = rng.integers(0, 3)
    return numbers.tolist()


@pytest.fixture(scope="module")
def rounds():
    return build_rounds(sequence(joint_pattern(1800)), latest=1800)


def needs(family):
    if family.library:
        pytest.importorskip(family.library)


@pytest.mark.parametrize("name", SINGLE)
@pytest.mark.parametrize("flexible", [False, True])
def test_every_family_trains_saves_and_predicts_coherently(rounds, name, flexible):
    family = ADVANCED[name]
    needs(family)
    settings = {
        key: choices[-1 if flexible and key != "window" else 0]
        for key, choices in family.space(len(rounds)).items()
    }
    training, later = rounds.take(slice(0, 1500)), rounds.inputs.take(slice(1500, None))
    with warnings.catch_warnings():
        warnings.simplefilter("error", FutureWarning)
        state = family.fit(training, settings, LEVEL)
    model = finished_model(name, settings, {**state, "exponent": 0.8}, training)
    chances = model.predict(later)
    assert chances.min() > 0
    np.testing.assert_allclose(chances.sum(axis=1), 1)

    text, digest = model.to_checkpoint()
    restored = Model.from_checkpoint(text, digest)
    np.testing.assert_array_equal(restored.predict(later), chances)
    np.testing.assert_allclose(restored.predict(later.take(slice(7, 8)))[0], chances[7], rtol=1e-6)

    # Colour and size are sums of the same number probabilities, so they cannot disagree.
    both = model.probabilities(later)
    for part, target in enumerate(("colour", "size")):
        labels = [expected_labels(number)[part] for number in range(10)]
        for label in set(labels):
            own = [number for number in range(10) if labels[number] == label]
            column = np.isclose(both[target].T, chances[:, own].sum(axis=1)).all(axis=1)
            assert column.any()


@pytest.mark.parametrize("kind", ["RandomForestClassifier", "ExtraTreesClassifier"])
def test_forest_predictions_match_scikit_learn(rounds, kind):
    ensemble = pytest.importorskip("sklearn.ensemble")
    values = rounds.inputs.features[20:, :12]
    values = np.nan_to_num(values.astype(float))
    numbers = rounds.outcomes.numbers[20:]
    state, _ = advanced.forest_trainer(kind)(
        values, numbers, {"trees": 30, "depth": 4, "leaf_share": 0.02}, advanced.Compute()
    )
    reference = getattr(ensemble, kind)(
        30, max_depth=4, min_samples_leaf=int(0.02 * len(values)), random_state=1729
    ).fit(values, numbers)
    np.testing.assert_allclose(
        advanced.forest_chances(state, values), reference.predict_proba(values), atol=1e-6
    )


def test_gradient_boosting_predictions_match_scikit_learn(rounds):
    ensemble = pytest.importorskip("sklearn.ensemble")
    values = np.nan_to_num(rounds.inputs.features[20:, :12].astype(float))
    numbers = rounds.outcomes.numbers[20:]
    state, _ = advanced.train_gradient_boosting(
        values,
        numbers,
        {"rounds": 10, "rate": 0.1, "depth": 2, "leaf_share": 0.02},
        advanced.Compute(),
    )
    reference = ensemble.GradientBoostingClassifier(
        n_estimators=10,
        learning_rate=0.1,
        max_depth=2,
        min_samples_leaf=int(0.02 * len(values)),
        subsample=0.5,
        max_features="sqrt",
        random_state=1729,
    ).fit(values, numbers)
    np.testing.assert_allclose(
        advanced.gradient_boosting_chances(state, values),
        reference.predict_proba(values),
        atol=1e-5,
    )


@pytest.mark.parametrize("cell", ["gru", "lstm"])
def test_recurrent_gradients_match_finite_differences(cell):
    rng = np.random.default_rng(0)
    weights = recurrent.start_weights(cell, 4, 3, 10, seed=0)
    weights["output"] = rng.normal(size=weights["output"].shape)
    steps, numbers = rng.normal(size=(6, 5, 4)), np.eye(10)[rng.integers(0, 10, 6)]
    _, gradient = recurrent.loss_and_gradient(cell, weights, steps, numbers, 0.1)
    for name, values in weights.items():
        place = tuple(rng.integers(size) for size in values.shape)
        kept, results = values[place], []
        for change in (1e-5, -1e-5):
            values[place] = kept + change
            results.append(recurrent.loss_and_gradient(cell, weights, steps, numbers, 0.1)[0])
        values[place] = kept
        assert gradient[name][place] == pytest.approx((results[0] - results[1]) / 2e-5, abs=1e-6)


def test_online_learning_continues_exactly_where_it_stopped(rounds):
    settings = {"memory": 2, "rate": 0.1}
    whole = advanced.fit_online(rounds, settings, LEVEL)
    part = advanced.fit_online(rounds.take(slice(0, 1200)), settings, LEVEL)
    assert part != whole
    assert advanced.update_online(part, rounds, LEVEL) == whole


@pytest.mark.parametrize(
    "method", ["f_test", "mutual_information", "importance", "components", "rfe"]
)
def test_feature_selection_learns_only_from_the_rows_it_is_given(rounds, method):
    if method in ("importance", "rfe"):
        pytest.importorskip("sklearn")
    training = rounds.take(slice(20, 1200))
    settings = {"selection": method, "features": 40}
    state, values = prepare(training, settings, LEVEL, seed=1, threads=1, cache={})
    # The number of inputs follows the number of rows, whatever the settings ask for.
    assert values.shape == (1180, 1180 // ROWS_PER_INPUT)
    changed = build_rounds(
        sequence(joint_pattern(1800)[:1200] + [(n + 5) % 10 for n in joint_pattern(1800)[1200:]]),
        latest=1800,
    ).take(slice(20, 1200))
    again, _ = prepare(changed, settings, LEVEL, seed=1, threads=1, cache={})
    assert again == state


def test_mutual_information_finds_links_and_corrects_for_luck():
    rng = np.random.default_rng(4)
    numbers = rng.integers(0, 10, 4000)
    values = np.column_stack([rng.normal(size=4000), (numbers > 4) + rng.normal(size=4000)])
    noise, linked = mutual_information(values, numbers)
    assert abs(noise) < 0.005
    assert linked > 0.05


def test_complex_models_wait_for_their_minimum_data():
    assert active_families(123) == []
    assert {family.name for family in active_families(300)} == {"bayesian"}
    for family in ADVANCED.values():
        names = {item.name for item in active_families(family.minimum_rounds - 1)}
        assert family.name not in names
        rows = {row["name"]: row for row in registry_status(family.minimum_rounds - 1)}
        assert rows[family.name]["status"] != "active"
        assert "1 more training rounds" in rows[family.name]["note"]
    # Fewer rounds also mean simpler settings.
    small, large = (ADVANCED["random_forest"].space(rows) for rows in (2000, 20000))
    assert max(small["features"]) <= 10 < max(large["features"])
    assert max(small["depth"]) < max(large["depth"])


def test_online_rebuilds_when_late_history_changes_earlier_inputs():
    numbers = joint_pattern(100)
    earlier = build_rounds(sequence(numbers[:80]), latest=80)
    settings = {"memory": 2, "rate": 0.1}
    state = advanced.fit_online(earlier, settings, LEVEL)

    numbers[8] = (numbers[8] + 1) % 10
    revised = build_rounds(sequence(numbers), latest=100)
    assert not advanced.can_continue_online(state, revised, LEVEL)
    assert advanced.update_online(state, revised, LEVEL) == advanced.fit_online(
        revised, settings, LEVEL
    )


def test_weighted_logistic_can_distinguish_two_present_classes():
    pytest.importorskip("sklearn")
    values = np.array([[-2.0], [-1.0], [1.0], [2.0]])
    fitted, _ = advanced.train_logistic(
        values,
        np.array([2, 2, 7, 7]),
        {"freedom": 1.0},
        advanced.Compute(),
        sample_weight=np.array([0.7, 0.7, 1.3, 1.3]),
    )
    chances = advanced.logistic_chances(fitted, values)
    assert chances[0, 2] > chances[0, 7]
    assert chances[-1, 7] > chances[-1, 2]

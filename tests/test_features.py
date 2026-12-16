from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from wingo_ai_research.domain import ResultRecord
from wingo_ai_research.features import build_features, walk_forward_folds
from wingo_ai_research.research_sequence import build_sequence


def records(periods=range(1, 11), *, kind="event"):
    return [
        ResultRecord(
            str(period),
            index % 10,
            "red" if index % 2 else "green",
            "small" if index < 5 else "big",
            datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=index),
            data_source="history.csv",
            timestamp_kind=kind,
        )
        for index, period in enumerate(periods)
    ]


def test_predictors_use_only_completed_past_context():
    history = records()
    features = build_features(build_sequence(history), lags=2, rolling_window=3)
    first = features.rows[0]
    assert first.target_period_id == "4"
    assert first.number == 3
    assert first.features["lag_1_number"] == 2
    assert first.features["lag_2_number"] == 1
    assert first.features["rolling_number_mean"] == 1
    assert first.features["rolling_number_3_count"] == 0
    assert sum(first.features[f"rolling_number_{number}_count"] for number in range(10)) == 3
    assert sum(first.features[f"rolling_number_{number}_frequency"] for number in range(10)) == 1
    assert features.excluded_warmup_rows == 3
    assert set(first.features) == set(features.feature_names)


def test_changing_target_does_not_change_its_own_predictors():
    history = records()
    before = build_features(build_sequence(history))
    history[5] = replace(history[5], number=9, colour="violet", size="small")
    after = build_features(build_sequence(history))
    assert before.rows[0].target_period_id == after.rows[0].target_period_id == "6"
    assert before.rows[0].features == after.rows[0].features
    assert before.rows[0].number != after.rows[0].number


def test_future_target_changes_never_modify_earlier_features_or_labels():
    history = records()
    before = build_features(build_sequence(history), lags=2, rolling_window=3)
    history[-1] = replace(history[-1], number=3, colour="violet", size="small")
    after = build_features(build_sequence(history), lags=2, rolling_window=3)
    assert before.rows[:-1] == after.rows[:-1]
    assert before.rows[-1].features == after.rows[-1].features


def test_missing_period_resets_warmup_and_never_becomes_lagged_round():
    history = records([1, 2, 3, 5, 6, 7, 8])
    features = build_features(build_sequence(history), lags=2, rolling_window=2)
    assert [row.target_period_id for row in features.rows] == ["3", "7", "8"]
    assert features.excluded_warmup_rows == 4
    assert features.rows[1].features["lag_2_number"] == history[3].number
    assert features.rows[1].segment_id == 1


def test_source_change_resets_warmup():
    history = records(range(1, 7))
    history[3:] = [replace(row, data_source="other.csv") for row in history[3:]]
    features = build_features(build_sequence(history), lags=1, rolling_window=2)
    assert [row.target_period_id for row in features.rows] == ["3", "6"]


def test_collection_timestamps_are_not_exported_as_event_metadata():
    features = build_features(build_sequence(records(kind="collection"), order="period"))
    assert not features.chronology_verified
    assert all(row.target_timestamp is None for row in features.rows)
    assert not any(row.event_timestamp_available for row in features.rows)


def test_predictor_frame_excludes_labels_ids_and_timestamps():
    dataset = build_features(build_sequence(records()))
    predictors = dataset.to_frame()
    targets = dataset.targets_frame()
    assert list(predictors.columns) == list(dataset.feature_names)
    assert "target_number" not in predictors
    assert "target_period_id" not in predictors
    assert "target_timestamp" not in predictors
    assert targets.target_period_id.tolist() == [row.target_period_id for row in dataset.rows]
    assert targets.target_number.tolist() == [row.number for row in dataset.rows]


def test_walk_forward_never_trains_on_current_or_future_test_rows():
    dataset = build_features(build_sequence(records(range(1, 20))))
    folds = walk_forward_folds(dataset, min_train_size=4, test_size=3)
    seen_test = []
    for fold in folds:
        assert max(fold.train_indices) < min(fold.test_indices)
        assert set(fold.train_indices).isdisjoint(fold.test_indices)
        seen_test.extend(fold.test_indices)
    assert seen_test == list(range(4, len(dataset.rows)))
    assert len(folds[-1].test_indices) <= 3


def test_rolling_train_window_remains_past_only():
    dataset = build_features(build_sequence(records(range(1, 20))))
    folds = walk_forward_folds(dataset, min_train_size=3, test_size=2, max_train_size=5)
    assert len(folds[-1].train_indices) == 5
    assert max(folds[-1].train_indices) < min(folds[-1].test_indices)


def test_large_expanding_folds_use_compact_ranges():
    small = build_features(build_sequence(records()))
    larger = replace(small, rows=small.rows * 2000)
    folds = walk_forward_folds(larger, min_train_size=10)
    assert len(folds) == len(larger.rows) - 10
    assert isinstance(folds[-1].train_indices, range)
    assert folds[-1].train_start == 0
    assert folds[-1].train_stop == folds[-1].test_start
    assert folds[-1].test_stop == len(larger.rows)


def test_insufficient_history_yields_no_features_or_folds():
    dataset = build_features(build_sequence(records(range(1, 4))))
    assert dataset.rows == ()
    assert dataset.excluded_warmup_rows == 3
    assert walk_forward_folds(dataset, min_train_size=2) == ()
    assert list(dataset.to_frame().columns) == list(dataset.feature_names)


@pytest.mark.parametrize("options", [{"lags": 0}, {"rolling_window": -1}, {"lags": True}])
def test_invalid_feature_windows_rejected(options):
    with pytest.raises(ValueError, match="positive integer"):
        build_features(build_sequence([]), **options)


@pytest.mark.parametrize(
    "options",
    [
        {"min_train_size": 0},
        {"min_train_size": 2, "test_size": True},
        {"min_train_size": 2, "step": 0},
        {"min_train_size": 3, "max_train_size": 2},
    ],
)
def test_invalid_walk_forward_configuration_rejected(options):
    dataset = build_features(build_sequence([]))
    with pytest.raises(ValueError):
        walk_forward_folds(dataset, **options)

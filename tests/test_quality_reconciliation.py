import numpy as np
from pattern_helpers import history

from wingo_ai_research import quality_reconciliation as qr
from wingo_ai_research.database import HistoryRepository
from wingo_ai_research.model_streaks import SIMULATION
from wingo_ai_research.self_learning import SelfLearning

RANDOM = np.random.default_rng(8).integers(0, 10, 260).tolist()


def learning_on(path, numbers):
    repository = HistoryRepository(path)
    repository.initialize()
    repository.import_records(history(numbers), source_name="test")
    return SelfLearning(repository)


def add(learning, numbers):
    learning.repository.import_records(history(numbers), source_name="test")


def learned(learning):
    return next(
        model_id
        for model_id, row in learning.store.models().items()
        if row["model_name"] != "equal_chances"
    )


# ---------------------------------------------------------------------------
# _reconcile_rows: pure aggregation logic, exercised directly with synthetic rows
# ---------------------------------------------------------------------------


def _row(**overrides):
    base = {
        "evidence": "Historical simulation",
        "period_id": "1",
        "model_id": "frequency-v3",
        "training_cutoff": False,
        "timing": False,
        "issued_before_checkpoint": False,
        "feature_outcome": None,
        "feature_diagnosis": None,
        "feature_difference_kind": None,
        "reasons": (),
        "comparable": True,
    }
    base.update(overrides)
    return base


def test_a_row_with_two_flags_is_counted_once_per_flag_not_as_two_rows():
    rows = [
        _row(
            timing=True,
            feature_outcome="differs",
            feature_diagnosis="value_mismatch",
            feature_difference_kind="context_retraction",
            reasons=("historical timing", "archived inputs differs"),
            comparable=False,
        ),
    ]
    result = qr._reconcile_rows(rows)
    assert result["total_rows"] == 1
    assert result["flagged_rows"] == 1
    assert result["unique_flag_counts"] == {"timing": 1, "archived_inputs_differs": 1}
    assert result["flag_co_occurrence"] == {"archived_inputs_differs & timing": 1}
    assert result["differs_root_cause"] == {"context_retraction": 1}


def test_unique_flag_counts_do_not_double_count_a_row_flagged_by_both_streams():
    # Two separate rows, each flagged by a different single reason: the totals
    # must not be summed as if they were the same evidence of 2 problems on
    # 1 row, nor must the co-occurrence matrix invent an overlap that does not
    # exist in the data.
    rows = [
        _row(period_id="1", timing=True, reasons=("historical timing",), comparable=False),
        _row(
            period_id="2",
            feature_outcome="differs",
            feature_diagnosis="value_mismatch",
            feature_difference_kind="warmup_extension",
            reasons=("archived inputs differs",),
            comparable=False,
        ),
    ]
    result = qr._reconcile_rows(rows)
    assert result["unique_flag_counts"] == {"timing": 1, "archived_inputs_differs": 1}
    assert result["flag_co_occurrence"] == {}
    assert result["comparable_rows"] == 0


def test_comparable_rows_are_excluded_from_every_flag_count():
    rows = [_row(period_id=str(i)) for i in range(5)]  # all comparable, no reasons
    result = qr._reconcile_rows(rows)
    assert result["total_rows"] == 5
    assert result["flagged_rows"] == 0
    assert result["comparable_rows"] == 5
    assert result["unique_flag_counts"] == {}


# ---------------------------------------------------------------------------
# reconcile() / cross_check() against a real, trained store
# ---------------------------------------------------------------------------


def test_reconcile_reports_every_evidence_stream_present_in_the_database(tmp_path):
    learning = learning_on(tmp_path / "rec.sqlite3", RANDOM[:200])
    learning.train()
    add(learning, RANDOM)
    learning.observe()

    with learning.store.reader() as connection:
        report = qr.reconcile(connection)

    assert SIMULATION in report
    stream = report[SIMULATION]
    assert stream["total_rows"] > 0
    assert stream["flagged_rows"] + stream["comparable_rows"] == stream["total_rows"]


def test_cross_check_agrees_when_every_snapshot_is_untouched(tmp_path):
    learning = learning_on(tmp_path / "cross.sqlite3", RANDOM[:200])
    learning.train()
    add(learning, RANDOM)
    learning.observe()

    result = qr.cross_check(learning.store)
    assert result["sql_grouped"] == result["per_row"]
    assert result["agrees"] is True


def _duplicate_with_timestamp(store, source_model_id, period_id, predicted_at):
    """Add a second, newly-versioned model whose prediction for ``period_id`` copies
    an existing one's archived snapshot verbatim but is issued at ``predicted_at``,
    then score it against the real stored outcome exactly as a live evaluation would.

    This is exactly the shape that caused the 451-prediction SQL-grouping
    discrepancy in production: every active model predicts the same period
    from the same stored history, so they archive an identical feature
    snapshot even though each is its own (model_id, period_id) row (that pair
    is UNIQUE) created at its own real moment — which, across training
    cycles created hours or days apart, can differ enormously. The duplicate
    must be scored (a ``learning_results`` row) or ``model_streaks._streams``,
    which only ever walks evaluated predictions, would never see it at all,
    making the two verification paths incomparable for a reason that has
    nothing to do with the bug this is meant to catch.
    """
    from wingo_ai_research.learning_errors import result_row
    from wingo_ai_research.learning_store import _decode

    new_model_id = f"duplicate_test-{predicted_at}"
    with store.writer() as connection, connection:
        connection.execute(
            "INSERT INTO learning_models SELECT ?, 'duplicate_test', "
            "(SELECT COALESCE(MAX(model_version), 0) + 1 FROM learning_models "
            "WHERE model_name='duplicate_test'), "
            "created_at, settings, training_dataset_version, training_records, "
            "training_last_period, training_scores, checkpoint, checkpoint_sha256 "
            "FROM learning_models WHERE model_id=?",
            (new_model_id, source_model_id),
        )
        prediction_id = connection.execute(
            "INSERT INTO learning_predictions SELECT NULL, NULL, role, ?, period_id, past_results, "
            "input_snapshot, number_probabilities, colour_probabilities, size_probabilities, "
            "predicted_number, predicted_colour, predicted_size, ? "
            "FROM learning_predictions WHERE model_id=? AND period_id=?",
            (new_model_id, predicted_at, source_model_id, period_id),
        ).lastrowid
        prediction = _decode(
            connection.execute(
                "SELECT * FROM learning_predictions WHERE id=?", (prediction_id,)
            ).fetchone()
        )
        actual = dict(
            connection.execute(
                "SELECT number, colour, size FROM results WHERE period_id=?", (period_id,)
            ).fetchone()
        )
        store.append(
            connection, [("learning_results", result_row(prediction, actual, predicted_at))]
        )


def test_feature_snapshots_groups_by_issuance_time_not_only_by_snapshot(tmp_path):
    """The historical bug: feature_snapshots() grouped only by the archived snapshot,
    folding every distinct predicted_at sharing it into one json_group_array and
    grading the whole group by its single worst member. Confirm each distinct
    (snapshot, predicted_at) pair is now its own row."""
    learning = learning_on(tmp_path / "group.sqlite3", RANDOM[:200])
    learning.train()
    model_id = learned(learning)
    period_id = learning.repository.fetch_records()[-1].period_id

    before = learning.store.feature_snapshots()
    _duplicate_with_timestamp(
        learning.store, model_id, period_id, "2000-01-01T00:00:00.000000+00:00"
    )
    after = learning.store.feature_snapshots()

    assert len(after) == len(before) + 1
    before_timestamps = {row["predicted_at"] for row in before if row["period_id"] == period_id}
    rows_for_period = [row for row in after if row["period_id"] == period_id]
    new_rows = [row for row in rows_for_period if row["predicted_at"] not in before_timestamps]
    # Several models naturally predict the same period from an identical snapshot
    # already; only the duplicate's own (snapshot, predicted_at) pair is new, and
    # it must be its own one-prediction row, not folded into any existing group.
    assert len(new_rows) == 1
    assert new_rows[0]["predicted_at"] == "2000-01-01T00:00:00.000000+00:00"
    assert new_rows[0]["predictions"] == 1
    assert all(row["predictions"] == 1 for row in rows_for_period if row is not new_rows[0])


def test_grouped_and_per_prediction_verification_agree_on_a_shared_snapshot(tmp_path):
    """The actual regression test for the 451-prediction discrepancy: a snapshot
    shared by two predictions issued at different times, one of which the strict
    point-in-time reconstruction can verify and one it legitimately cannot, must
    be reported as exactly one reproduced and one differs by both the SQL-grouped
    path (verify_features) and the per-row path (model_streaks._streams) — never
    as two of either, and the two paths must never disagree."""
    learning = learning_on(tmp_path / "shared.sqlite3", RANDOM[:200])
    learning.train()
    model_id = learned(learning)
    period_id = learning.repository.fetch_records()[-1].period_id

    before = qr.cross_check(learning.store)
    assert before["agrees"] is True

    # Far in the past: every period in this round's context window was imported
    # after this moment, so the strict reconstruction excludes all of them.
    _duplicate_with_timestamp(
        learning.store, model_id, period_id, "2000-01-01T00:00:00.000000+00:00"
    )

    after = qr.cross_check(learning.store)
    assert after["agrees"] is True
    # Exactly one new prediction (the duplicate) and exactly one new "differs" —
    # never two, which is what grading the whole shared-snapshot group by its
    # single worst member would have produced.
    total_before = sum(before["sql_grouped"].values())
    total_after = sum(after["sql_grouped"].values())
    assert total_after == total_before + 1
    assert after["sql_grouped"]["differs"] == before["sql_grouped"]["differs"] + 1
    assert after["sql_grouped"]["reproduced"] == before["sql_grouped"]["reproduced"]
    assert after["per_row"] == after["sql_grouped"]

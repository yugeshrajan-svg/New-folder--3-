from datetime import UTC, datetime, timedelta

import numpy as np
import pytest
from pattern_helpers import history

from wingo_ai_research import sessions as se
from wingo_ai_research.database import DatabaseError, HistoryRepository

NUMBERS = np.random.default_rng(13).integers(0, 10, 20).tolist()
T0 = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
def repository(tmp_path):
    repository = HistoryRepository(tmp_path / "history.sqlite3")
    repository.initialize()
    return repository


@pytest.fixture
def store(repository):
    store = se.SessionStore(repository)
    store.initialize()
    return store


def test_store_not_ready_before_initialize(repository):
    store = se.SessionStore(repository)
    assert not store.exists()
    with pytest.raises(DatabaseError):
        with store.reader():
            pass


def test_session_is_active_once_opened_and_inactive_once_closed(store):
    session_id = se.open_session(store, "chrome", "WinGo_30S", when=T0)
    assert se.is_active(store, "chrome", "WinGo_30S", when=T0) is True
    assert se.current_session_id(store, "chrome", "WinGo_30S") == session_id

    se.close_session(store, session_id, "chrome", "WinGo_30S", when=T0 + timedelta(minutes=1))
    assert se.is_active(store, "chrome", "WinGo_30S", when=T0 + timedelta(minutes=1)) is False
    assert se.current_session_id(store, "chrome", "WinGo_30S") is None


def test_heartbeat_timeout_is_configurable_not_hardcoded(store):
    se.open_session(store, "chrome", "WinGo_30S", when=T0)
    threshold = timedelta(minutes=2)
    # Still within a short custom threshold.
    assert se.is_active(store, "chrome", "WinGo_30S", threshold=threshold, when=T0 + timedelta(minutes=1)) is True
    # Past the short custom threshold, though well within the 10-minute default.
    assert se.is_active(store, "chrome", "WinGo_30S", threshold=threshold, when=T0 + timedelta(minutes=3)) is False
    # The same moment against the (longer) default threshold is still active.
    assert se.is_active(store, "chrome", "WinGo_30S", when=T0 + timedelta(minutes=3)) is True


def test_batch_events_are_idempotent_on_retry(store):
    session_id = se.open_session(store, "chrome", "WinGo_30S", when=T0)
    se.record_batch(
        store, session_id, "chrome", "WinGo_30S",
        period_id="1", counts={"inserted": 5}, idempotency_key="batch-1", when=T0,
    )
    # A retried delivery of the exact same batch must not create a second row.
    se.record_batch(
        store, session_id, "chrome", "WinGo_30S",
        period_id="1", counts={"inserted": 5}, idempotency_key="batch-1", when=T0,
    )
    with store.reader() as connection:
        count = connection.execute(
            "SELECT COUNT(*) FROM research_sessions WHERE event='batch'"
        ).fetchone()[0]
    assert count == 1


def test_reconcile_interruptions_is_idempotent_and_detects_staleness(store):
    se.open_session(store, "chrome", "WinGo_30S", when=T0)
    threshold = timedelta(minutes=10)
    # Fresh session: no interruption yet.
    assert se.reconcile_interruptions(store, "chrome", "WinGo_30S", threshold=threshold, when=T0 + timedelta(minutes=1)) is False

    stale_moment = T0 + timedelta(hours=1)
    first = se.reconcile_interruptions(store, "chrome", "WinGo_30S", threshold=threshold, when=stale_moment)
    second = se.reconcile_interruptions(store, "chrome", "WinGo_30S", threshold=threshold, when=stale_moment)
    assert first is True
    assert second is True  # already recorded; reports true but does not duplicate
    with store.reader() as connection:
        count = connection.execute(
            "SELECT COUNT(*) FROM research_sessions WHERE event='interruption_detected'"
        ).fetchone()[0]
    assert count == 1


def test_app_restart_recovers_a_crashed_session_without_an_explicit_close(store):
    """A session left open with no close() call (simulating a crash) is detected
    as inactive on restart, and reconciliation marks it interrupted exactly once."""
    se.open_session(store, "chrome", "WinGo_30S", when=T0)
    restart_moment = T0 + timedelta(hours=2)
    # Already stale by the default threshold, even before reconciliation persists it.
    assert se.is_active(store, "chrome", "WinGo_30S", when=restart_moment) is False
    se.reconcile_interruptions(store, "chrome", "WinGo_30S", when=restart_moment)
    assert se.is_active(store, "chrome", "WinGo_30S", when=restart_moment) is False
    # Idempotent: reconciling again on next restart does not add a second event.
    se.reconcile_interruptions(store, "chrome", "WinGo_30S", when=restart_moment + timedelta(minutes=1))
    with store.reader() as connection:
        count = connection.execute(
            "SELECT COUNT(*) FROM research_sessions WHERE event='interruption_detected'"
        ).fetchone()[0]
    assert count == 1


def test_midnight_rollover_does_not_by_itself_make_a_session_stale(store):
    """Staleness is purely elapsed wall-clock time against the heartbeat
    threshold, never a calendar-date comparison: a heartbeat just before
    midnight is still active moments after, across the date boundary."""
    before_midnight = datetime(2026, 1, 1, 23, 59, 50, tzinfo=UTC)
    after_midnight = datetime(2026, 1, 2, 0, 0, 5, tzinfo=UTC)
    session_id = se.open_session(store, "chrome", "WinGo_30S", when=before_midnight)
    se.record_heartbeat(
        store,
        session_id,
        "chrome",
        "WinGo_30S",
        idempotency_key="hb-1",
        when=before_midnight,
    )
    assert se.is_active(store, "chrome", "WinGo_30S", when=after_midnight) is True
    # A gap of the same size that instead crosses no date boundary is judged
    # identically: only the elapsed seconds matter, not the calendar dates.
    same_gap_same_day = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
    same_gap_later = datetime(2026, 1, 1, 12, 0, 15, tzinfo=UTC)
    other_session = se.open_session(store, "chrome", "WinGo_1M", when=same_gap_same_day)
    se.record_heartbeat(
        store,
        other_session,
        "chrome",
        "WinGo_1M",
        idempotency_key="hb-2",
        when=same_gap_same_day,
    )
    assert se.is_active(store, "chrome", "WinGo_1M", when=same_gap_later) is True


def test_list_sessions_returns_every_distinct_session_oldest_first(store):
    first = se.open_session(store, "chrome", "WinGo_30S", when=T0)
    second = se.open_session(store, "chrome", "WinGo_1M", when=T0 + timedelta(minutes=5))
    sessions = se.list_sessions(store)
    assert [session_id for session_id, _, _ in sessions] == [first, second]


def test_summarize_reports_missing_periods_and_counts(repository, store):
    add_periods = [str(i) for i in range(1, 11)]
    repository.import_records(
        history(NUMBERS[:10], periods=add_periods, source="chrome"), source_name="chrome"
    )
    session_id = se.open_session(store, "chrome", None, when=T0)
    se.record_batch(
        store, session_id, "chrome", None,
        period_id="1", counts={"inserted": 5, "duplicates": 1, "conflicts": 0},
        idempotency_key="b1", when=T0,
    )
    se.record_batch(
        store, session_id, "chrome", None,
        period_id="20", counts={"inserted": 5, "duplicates": 0, "conflicts": 0},
        idempotency_key="b2", when=T0 + timedelta(minutes=1),
    )
    se.close_session(store, session_id, "chrome", None, when=T0 + timedelta(minutes=2))

    summary = se.summarize(store, session_id)
    assert summary.collected_records == 10
    assert summary.duplicate_records == 1
    assert summary.first_period == "1"
    assert summary.last_period == "20"
    assert summary.ended_at is not None

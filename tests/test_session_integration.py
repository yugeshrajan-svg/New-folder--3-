"""Session lifecycle wiring, driven through the real app and its local simulator.

Unit-level behaviour of sessions.py itself (idempotency, configurable heartbeat
timeout, staleness math) is covered by test_sessions.py. This file instead
drives the actual MainWindow/CollectionBridge wiring added in Phase 2B:
Start Session, Stop Session, window close, and transport interruption.
"""

import sqlite3
from datetime import timedelta
from time import monotonic

import pytest
from pattern_helpers import history
from PySide6.QtCore import QSettings
from test_research_workflow import idle, send, simulator  # noqa: E402

from wingo_ai_research import sessions as se
from wingo_ai_research.database import HistoryRepository
from wingo_ai_research.simulation import GAME, SOURCE
from wingo_ai_research.ui.main_window import MainWindow


@pytest.fixture
def settings(tmp_path):
    return QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)


def test_starting_and_stopping_opens_and_closes_one_session(qtbot, tmp_path, settings):
    window = simulator(qtbot, tmp_path, settings)
    store = window._sessions
    assert se.is_active(store, SOURCE, GAME) is True
    session_id = se.current_session_id(store, SOURCE, GAME)
    assert session_id == window._session_id

    window.session_panel.stop_button.click()
    idle(qtbot, window)
    assert se.is_active(store, SOURCE, GAME) is False
    with store.reader() as connection:
        reason = connection.execute(
            "SELECT reason FROM research_sessions WHERE session_id=? AND event='closed'",
            (session_id,),
        ).fetchone()
    assert reason[0] == "stopped"


def test_repeated_sessions_each_get_their_own_distinct_session_id(qtbot, tmp_path, settings):
    window = simulator(qtbot, tmp_path, settings)
    store = window._sessions
    first_id = window._session_id

    window.session_panel.stop_button.click()
    idle(qtbot, window)
    assert window._session_id is None

    window.collection_port.setText("0")
    window.start_when_ready()
    qtbot.waitUntil(lambda: window._bridge is not None, timeout=10_000)
    idle(qtbot, window)
    second_id = window._session_id

    assert first_id is not None and second_id is not None
    assert first_id != second_id
    with store.reader() as connection:
        closed = {
            row[0]
            for row in connection.execute(
                "SELECT session_id FROM research_sessions WHERE event='closed'"
            )
        }
    assert first_id in closed
    assert second_id not in closed


def test_closing_the_window_closes_the_session_with_a_different_reason_than_stop(
    qtbot, tmp_path, settings
):
    window = simulator(qtbot, tmp_path, settings)
    store = window._sessions
    session_id = window._session_id
    assert session_id is not None

    window.close()
    with store.reader() as connection:
        reason = connection.execute(
            "SELECT reason FROM research_sessions WHERE session_id=? AND event='closed'",
            (session_id,),
        ).fetchone()
    assert reason[0] == "window_closed"
    assert se.is_active(store, SOURCE, GAME) is False


def test_a_transport_interruption_and_reconnection_leaves_the_session_open(
    qtbot, tmp_path, settings
):
    """A network interruption is not a stop: the browser keeps its queue and
    reconnects to the same pairing, and the research session stays open
    throughout — only an explicit Stop Session or window close ends it."""
    window = simulator(qtbot, tmp_path, settings)
    store, session_id = window._sessions, window._session_id
    bridge, rows = window._bridge, history([1, 2, 3])
    assert send(bridge, "one", rows[:2])[0] == 200

    bridge._server.shutdown()
    qtbot.waitUntil(lambda: not bridge.status["listening"], timeout=5_000)
    window._poll_collection()
    assert send(bridge, "two", rows[1:])[1]["counts"]["inserted"] == 1
    idle(qtbot, window)

    assert window._session_id == session_id
    assert se.is_active(store, SOURCE, GAME) is True
    with store.reader() as connection:
        closed = connection.execute(
            "SELECT 1 FROM research_sessions WHERE session_id=? AND event='closed'",
            (session_id,),
        ).fetchone()
    assert closed is None


def test_a_crashed_session_with_no_close_event_is_reclassified_on_the_next_start(
    qtbot, tmp_path, settings
):
    """Simulates an unexpected application closure: a prior session's last
    event is an old heartbeat, with no 'closed' event at all, far past the
    heartbeat timeout. Starting fresh must flush it as an interruption before
    opening the new session, so it is never mistaken for the one starting now."""
    path = tmp_path / "crash.sqlite3"
    store = se.SessionStore(HistoryRepository(path))
    store.repository.initialize()
    store.initialize()
    stale_session = se.open_session(store, SOURCE, GAME, when=se._now() - timedelta(hours=2))
    assert se.is_active(store, SOURCE, GAME) is False

    window = MainWindow(path, simulation=True, settings=settings)
    qtbot.addWidget(window)
    window.collection_port.setText("0")
    window.start_when_ready()
    qtbot.waitUntil(lambda: window._bridge is not None, timeout=10_000)
    idle(qtbot, window)

    with store.reader() as connection:
        flushed = connection.execute(
            "SELECT event FROM research_sessions WHERE session_id=? ORDER BY id DESC LIMIT 1",
            (stale_session,),
        ).fetchone()
    assert flushed[0] == "interruption_detected"
    assert window._session_id != stale_session
    assert se.is_active(store, SOURCE, GAME) is True


def test_a_busy_database_neither_blocks_the_window_nor_loses_the_heartbeat(
    qtbot, tmp_path, settings
):
    window = simulator(qtbot, tmp_path, settings)
    window.collection_timer.stop()
    qtbot.waitUntil(lambda: window._heartbeat_job is None, timeout=10_000)
    store, session_id = window._sessions, window._session_id
    contact = "2026-12-21T00:00:00+00:00"

    def saved():
        with store.reader() as connection:
            return connection.execute(
                "SELECT COUNT(*) FROM research_sessions WHERE idempotency_key=?",
                (f"{session_id}:{contact}",),
            ).fetchone()[0]

    lock = sqlite3.connect(store.repository.path, isolation_level=None)
    lock.execute("BEGIN IMMEDIATE")
    started = monotonic()
    window._record_session_activity(contact)
    assert monotonic() - started < 0.5
    qtbot.waitUntil(lambda: window._heartbeat_job is None, timeout=15_000)
    assert saved() == 0 and window._last_heartbeat_contact != contact
    # An unchanged session needs no write lock at all.
    assert se.reconcile_interruptions(store, *window._session_scope) is False
    lock.execute("ROLLBACK")
    lock.close()

    window._record_session_activity(contact)
    qtbot.waitUntil(lambda: window._heartbeat_job is None, timeout=15_000)
    assert saved() == 1 and window._last_heartbeat_contact == contact
    window.session_panel.stop_button.click()
    idle(qtbot, window)
    assert se.is_active(store, SOURCE, GAME) is False

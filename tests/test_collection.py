import http.client
import json
import threading
import time
from contextlib import closing
from urllib.parse import urlsplit

import pytest

from wingo_ai_research.collection import (
    CollectionBridge,
    normalized_page_url,
    sanitize_source_url,
)

ORIGIN = "chrome-extension://" + "a" * 32
PAGE = "https://example.test/history?mode=completed#/history"
ROW = {"period_id": "000123", "number": "5", "colour": "green+violet", "size": "big"}
TOKEN = "t" * 43


@pytest.fixture
def bridge():
    calls = []

    def collect(source_url, rows, collected_at):
        calls.append((source_url, rows, collected_at))
        return {"inserted": len(rows), "duplicates": 0, "private": "must not leak"}

    instance = CollectionBridge(collect, PAGE, token=TOKEN, port=0).start()
    instance.calls = calls
    try:
        yield instance
    finally:
        instance.stop()


def request(bridge, *, payload=None, method="POST", path="/collect", headers=None, body=None):
    address = urlsplit(bridge.address)
    connection = http.client.HTTPConnection(address.hostname, address.port, timeout=5)
    request_headers = {
        "Origin": ORIGIN,
        "Authorization": f"Bearer {bridge.token}",
        "Content-Type": "application/json",
        **(headers or {}),
    }
    if body is None and method == "POST":
        body = json.dumps(
            payload
            if payload is not None
            else {
                "source_url": PAGE,
                "collected_at": "2026-12-16T09:00:00+05:30",
                "rows": [ROW],
            }
        )
    try:
        connection.request(method, path, body=body, headers=request_headers)
        response = connection.getresponse()
        content = response.read()
        return (
            response.status,
            dict(response.getheaders()),
            json.loads(content) if content else None,
        )
    finally:
        connection.close()


def test_authenticated_batch_is_sanitized_and_normalized(bridge):
    code, headers, data = request(bridge)
    assert code == 200
    assert headers["Access-Control-Allow-Origin"] == ORIGIN
    assert data == {"ok": True, "counts": {"inserted": 1, "duplicates": 0}}
    assert bridge.calls == [
        (
            "https://example.test/history",
            [ROW],
            "2026-12-16T03:30:00.000000+00:00",
        )
    ]
    assert bridge.status["batches"] == 1
    assert bridge.status["rows_received"] == 1
    assert TOKEN not in json.dumps(bridge.status)
    assert "mode=completed" not in json.dumps(bridge.status)


@pytest.mark.parametrize(
    "headers,expected",
    [
        ({"Authorization": "Bearer bad-token"}, 401),
        ({"Authorization": "Bearer é"}, 401),
        ({"Origin": "https://example.test"}, 403),
        ({"Origin": "null"}, 403),
        ({"Origin": "chrome-extension://not-an-extension-id"}, 403),
        ({"Host": "localhost:8765"}, 403),
        ({"Host": "attacker.test"}, 403),
        ({"Content-Type": "text/plain"}, 415),
        ({"Transfer-Encoding": "chunked"}, 400),
    ],
)
def test_transport_and_authentication_reject_untrusted_requests(bridge, headers, expected):
    assert request(bridge, headers=headers)[0] == expected
    assert not bridge.calls


@pytest.mark.parametrize(
    "url",
    [
        "https://example.test/another",
        "https://example.test/history?mode=active#/history",
        "https://example.test/history?mode=completed#/deposit",
        "https://another.test/history",
        "http://example.test/history",
        "https://user:pass@example.test/history",
    ],
)
def test_exact_page_scope_includes_query_and_hash(bridge, url):
    assert (
        request(
            bridge,
            payload={
                "source_url": url,
                "collected_at": "2026-12-16T00:00:00Z",
                "rows": [ROW],
            },
        )[0]
        == 400
    )
    assert not bridge.calls


@pytest.mark.parametrize(
    "payload",
    [
        [],
        {},
        {"source_url": PAGE, "rows": [], "collected_at": "2026-12-16T00:00:00Z"},
        {"source_url": PAGE, "rows": [ROW], "collected_at": "2026-12-16T00:00:00"},
        {
            "source_url": PAGE,
            "rows": [{**ROW, "number": True}],
            "collected_at": "2026-12-16T00:00:00Z",
        },
        {
            "source_url": PAGE,
            "rows": [{**ROW, "data_source": "spoofed"}],
            "collected_at": "2026-12-16T00:00:00Z",
        },
    ],
)
def test_bad_payloads_never_reach_importer(bridge, payload):
    assert request(bridge, payload=payload)[0] == 400
    assert not bridge.calls


@pytest.mark.parametrize("body", ['{"source_url":"a","source_url":"b"}', "{bad", "[NaN]"])
def test_malformed_json(bridge, body):
    assert request(bridge, body=body)[0] == 400


def test_limits_and_unknown_paths(bridge):
    bridge.max_rows = 1
    assert (
        request(
            bridge,
            payload={
                "source_url": PAGE,
                "rows": [ROW, ROW],
                "collected_at": "2026-12-16T00:00:00Z",
            },
        )[0]
        == 400
    )
    # No body is needed: the oversized declared length must be rejected first.
    assert request(bridge, headers={"Content-Length": str(bridge.max_bytes + 1)}, body="")[0] == 413
    assert request(bridge, path="/other")[0] == 404
    assert request(bridge, method="GET", path="/health")[0] == 200


def test_preflight_is_extension_origin_only(bridge):
    code, headers, _ = request(
        bridge,
        method="OPTIONS",
        headers={
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization, content-type",
            "Access-Control-Request-Private-Network": "true",
        },
    )
    assert code == 204
    assert headers["Access-Control-Allow-Origin"] == ORIGIN
    assert headers["Access-Control-Allow-Private-Network"] == "true"
    assert (
        request(
            bridge,
            method="OPTIONS",
            headers={
                "Origin": "https://example.test",
                "Access-Control-Request-Method": "POST",
            },
        )[0]
        == 403
    )


def test_callback_failure_is_graceful_without_leaking_details(bridge):
    def broken(*_):
        raise ValueError(f"bad data, token={TOKEN}, query=?secret=123")

    bridge._on_batch = broken
    code, _, data = request(bridge)
    assert code == 422
    assert TOKEN not in json.dumps(data)
    assert "secret" not in json.dumps(bridge.status)
    assert bridge.status["failures"] == 1
    bridge._on_batch = lambda *_: {"inserted": 1}
    assert request(bridge)[0] == 200
    assert bridge.status["last_error"] is None


def test_stop_is_bounded_while_an_accepted_import_finishes(bridge):
    started = threading.Event()
    release = threading.Event()
    results = []

    def slow_import(*_):
        started.set()
        release.wait(5)
        return {"inserted": 1}

    bridge._on_batch = slow_import
    worker = threading.Thread(target=lambda: results.append(request(bridge)[0]))
    worker.start()
    assert started.wait(2)
    assert request(bridge)[0] == 503  # The callback is serialized.
    start = time.monotonic()
    bridge.stop()
    assert time.monotonic() - start < 1.5
    assert not bridge.status["running"]
    release.set()
    worker.join(3)
    assert results == [200]


def test_bind_only_loopback_and_random_token():
    bridge = CollectionBridge(lambda *_: {}, "https://example.test/", port=0).start()
    try:
        assert bridge._server.server_address[0] == "127.0.0.1"
        assert len(bridge.token) >= 32
        assert bridge.start() is bridge
    finally:
        bridge.stop()


@pytest.mark.parametrize(
    "url", ["http://example.test/", "file:///history", "https://a:bad/", "https://a/ bad"]
)
def test_invalid_authorized_page_rejected(url):
    with pytest.raises(ValueError):
        CollectionBridge(lambda *_: {}, url)


def test_url_normalization_and_provenance():
    assert normalized_page_url("https://EXAMPLE.test:443") == "https://example.test/"
    assert sanitize_source_url(PAGE) == "https://example.test/history"


@pytest.mark.parametrize(
    "stamp",
    [
        "2026-12-16T00:00:00+05:99",
        "2026-12-16T00:00:00+24:00",
        "2026-12-16T00:00:00+05:30:00",
        "0001-01-01T00:00:00+23:59",
    ],
)
def test_illegal_or_out_of_range_collection_timestamps_rejected(bridge, stamp):
    assert (
        request(
            bridge,
            payload={
                "source_url": PAGE,
                "rows": [ROW],
                "collected_at": stamp,
            },
        )[0]
        == 400
    )
    assert not bridge.calls


def test_versioned_batch_is_replayed_after_a_new_pairing_without_duplicate_imports(tmp_path):
    from datetime import datetime

    from wingo_ai_research.database import HistoryRepository
    from wingo_ai_research.integration import HistoryBatch, HistoryReceiver, SourceAuthorization

    path = tmp_path / "history.sqlite3"
    payload = {
        "version": 1,
        "game_id": "game-1",
        "source_id": "chrome-table",
        "batch_id": "sync-0001",
        "source_url": PAGE,
        "collected_at": "2026-12-16T09:00:00+05:30",
        "rows": [ROW, {**ROW, "period_id": "000124", "completed": False}],
    }

    def start():
        repo = HistoryRepository(path)
        receiver = HistoryReceiver(
            repo, SourceAuthorization("chrome-table", sanitize_source_url(PAGE), True, "game-1")
        )
        receiver.check_connection()

        def receive(_page, rows, collected_at, envelope):
            outcome = receiver.receive(
                HistoryBatch(
                    rows,
                    datetime.fromisoformat(collected_at),
                    envelope["game_id"],
                    envelope["source_id"],
                    envelope["batch_id"],
                )
            )
            return {
                "inserted": outcome.insertion.inserted,
                "invalid_rows": outcome.validation.invalid_rows,
                "replayed": outcome.replayed,
            }

        return CollectionBridge(
            lambda *_: {},
            PAGE,
            port=0,
            on_envelope=receive,
            game_id="game-1",
            source_id="chrome-table",
            status_provider=receiver.sync_status,
        ).start(), repo

    first, repository = start()
    try:
        code, _, health = request(first, method="GET", path="/health")
        assert code == 200 and health["database_count"] == 0
        assert health["latest_completed_period"] is None
        assert health["last_successful_sync"] is None
        code, _, data = request(first, payload=payload)
        assert code == 200 and not data["replayed"]
        assert data["counts"] == {"inserted": 1, "invalid_rows": 1}
        saved_sync = repository.integration_status("000123")
        assert saved_sync["latest_origin"] == {"source_id": "chrome-table", "game_id": "game-1"}
        assert saved_sync["last_error"]["kind"] == "partial"
        code, _, health = request(first, path="/health", payload={"version": 1})
        assert code == 200 and health["database_count"] == 1
        assert health["latest_completed_period"] == "000123"
        assert health["last_successful_sync"] == saved_sync["last_sync"]["synchronized_at"]
        assert health["missing_periods"] == 0
        assert health["sync_error"] == saved_sync["last_error"]["message"]
        assert (
            request(first, payload=payload, headers={"Origin": "chrome-extension://" + "b" * 32})[0]
            == 403
        )
    finally:
        first.stop()

    resumed, repository = start()
    try:
        assert first.token != resumed.token
        code, _, health = request(resumed, path="/health", payload={"version": 1})
        assert code == 200 and health["database_count"] == 1
        assert health["last_successful_sync"] == saved_sync["last_sync"]["synchronized_at"]
        assert (
            request(resumed, payload=payload, headers={"Authorization": f"Bearer {first.token}"})[0]
            == 401
        )
        code, _, data = request(resumed, payload=payload)
        assert code == 200 and data["replayed"]
        assert repository.count_records() == 1 and repository.metrics().import_runs == 1
        assert repository.integration_status()["last_sync"] == saved_sync["last_sync"]
        backup_path = next((path.parent / "backups").glob("*__post-import__*.sqlite3"))
        backup = HistoryRepository(backup_path)
        assert backup.count_records() == 1
        assert backup.integration_status()["last_sync"] == saved_sync["last_sync"]
        altered = {**payload, "rows": [{**ROW, "number": "7"}]}
        assert request(resumed, payload=altered)[0] == 409
        assert repository.fetch_records()[0].number == 5
        assert repository.integration_status()["last_error"]["kind"] == "identity"
    finally:
        resumed.stop()


def test_sync_status_uses_exact_period_strings_and_paired_source_errors(tmp_path, monkeypatch):
    from datetime import UTC, datetime

    from wingo_ai_research.database import HistoryRepository
    from wingo_ai_research.integration import HistoryBatch, HistoryReceiver, SourceAuthorization

    repository = HistoryRepository(tmp_path / "history.sqlite3")
    receiver = HistoryReceiver(
        repository, SourceAuthorization("paired", "Paired source", True, "game-a")
    )
    other = HistoryReceiver(
        repository, SourceAuthorization("other", "Other source", True, "game-a")
    )
    receiver.check_connection()
    final = "10000000000000000001"
    other.receive(
        HistoryBatch(
            [{**ROW, "period_id": "00001"}, {**ROW, "period_id": final}],
            datetime(2026, 12, 17, tzinfo=UTC),
        )
    )
    other.record_error("transport")
    status = receiver.sync_status()
    assert status == {
        "database_count": 2,
        "latest_completed_period": final,
        "last_successful_sync": None,
        "missing_periods": "9999999999999999999",
        "sync_error": None,
    }

    def unexpected_rescan():
        pytest.fail("An error without new history should not rescan period gaps")

    monkeypatch.setattr(repository, "status", unexpected_rescan)
    receiver.record_error("transport")
    assert receiver.sync_status()["sync_error"] == (
        "A local connection request was rejected. Check the pairing and payload."
    )


def test_health_provider_is_called_only_after_authorization_and_filters_private_fields():
    calls = []

    def health():
        calls.append(True)
        return {"database_count": 7, "private_path": "/local-only", "running": False}

    instance = CollectionBridge(lambda *_: {}, PAGE, port=0, status_provider=health).start()
    try:
        assert "database_count" not in instance.status
        code, _, _ = request(instance, method="GET", path="/health", headers={"Authorization": ""})
        assert code == 401
        assert request(instance, method="GET", path="/health", headers={"Origin": "null"})[0] == 403
        assert not calls
        code, _, data = request(instance, method="GET", path="/health")
        assert code == 200 and data["running"] and data["database_count"] == 7
        assert "private_path" not in data
        assert calls == [True]
    finally:
        instance.stop()


def test_live_prediction_feed_is_authenticated_and_excludes_private_fields():
    calls = []

    def prediction():
        calls.append(True)
        return {
            "period_id": "000124",
            "number": 0,
            "colour": "red+violet",
            "size": "small",
            "state": "ready",
            "private_path": "local-only",
            "source_token": TOKEN,
        }

    instance = CollectionBridge(lambda *_: {}, PAGE, port=0, prediction_provider=prediction).start()
    try:
        assert (
            request(instance, method="GET", path="/health", headers={"Authorization": ""})[0] == 401
        )
        assert not calls
        code, _, data = request(instance, method="GET", path="/health")
        assert code == 200
        assert data["prediction"]["number"] == 0
        assert "private_path" not in data["prediction"]
        assert "source_token" not in data["prediction"]
    finally:
        instance.stop()


def test_retryable_collection_errors_clear_on_success(bridge):
    def fail(*_):
        raise ConnectionError("temporary local storage interruption")

    bridge._on_batch = fail
    assert request(bridge)[0] == 503
    code, _, health = request(bridge, path="/health", payload={"version": 1})
    assert code == 200 and health["retryable_error"]
    bridge._on_batch = lambda *_: {"inserted": 1}
    assert request(bridge)[0] == 200
    assert bridge.status["last_error"] is None
    assert not bridge.status["retryable_error"]


def test_receiver_updates_gap_conflict_and_research_counts_from_multiple_sources(tmp_path):
    from datetime import UTC, datetime

    from wingo_ai_research.database import HistoryRepository
    from wingo_ai_research.feature_store import FeatureStore
    from wingo_ai_research.integration import (
        HistoryBatch,
        HistoryReceiver,
        SourceAuthorization,
        dashboard_state,
    )

    repo = HistoryRepository(tmp_path / "research.sqlite3")
    stamp = datetime(2026, 12, 16, tzinfo=UTC)
    receiver = HistoryReceiver(repo, SourceAuthorization("a", "First source", True, "game-1"))
    result = receiver.receive(
        HistoryBatch(
            [{**ROW, "period_id": "0001"}, {**ROW, "period_id": "0003"}],
            stamp,
        )
    )
    assert result.feature_update.feature_count == 618
    assert repo.detect_missing_periods().total_missing == 1
    second = HistoryReceiver(repo, SourceAuthorization("b", "Second source", True, "game-1"))
    result = second.receive(
        HistoryBatch(
            [
                {**ROW, "period_id": "0002"},
                {**ROW, "period_id": "0001"},
                {**ROW, "period_id": "0003", "number": "8"},
            ],
            stamp,
        )
    )
    assert (result.insertion.inserted, result.insertion.duplicates, result.insertion.conflicts) == (
        1,
        1,
        1,
    )
    status = dashboard_state(repo)
    assert (status.record_count, status.latest_period, status.missing_periods) == (3, "0003", 0)
    assert status.latest_result["number"] == 5
    assert (status.duplicates_rejected, status.conflicting_records) == (1, 1)
    assert FeatureStore(repo).log()[0]["distributions"]["number"]["5"] == 3
    assert repo.fetch_conflicts()[0]["period_id"] == "0003"

    wrong_game = HistoryReceiver(repo, SourceAuthorization("c", "Other game", True, "game-2"))
    with pytest.raises(ValueError, match="different game"):
        wrong_game.receive(HistoryBatch([{**ROW, "period_id": "0004"}], stamp))
    assert repo.count_records() == 3


def test_receiver_starts_eligible_training_with_collected_history(tmp_path):
    from datetime import UTC, datetime
    from random import Random

    from pattern_helpers import history

    from wingo_ai_research.database import HistoryRepository
    from wingo_ai_research.integration import HistoryBatch, HistoryReceiver, SourceAuthorization
    from wingo_ai_research.learning_store import LearningStore
    from wingo_ai_research.training_jobs import TrainingFile

    repo = HistoryRepository(tmp_path / "training.sqlite3")
    rows = [
        {"period_id": row.period_id, "number": row.number, "colour": row.colour, "size": row.size}
        for row in history(Random(42).choices(range(10), k=200))
    ]
    receiver = HistoryReceiver(repo, SourceAuthorization("test-feed", "Test feed", True, "game-1"))
    accepted = receiver.receive(HistoryBatch(rows, datetime(2026, 12, 16, tzinfo=UTC)))
    assert accepted.insertion.inserted == 200 and accepted.feature_update.feature_count == 618
    assert accepted.learning_update.status == "retained"
    assert len(LearningStore(repo).reports()) == 1
    assert TrainingFile(repo.path).latest()["state"] == "finished"


def test_session_gate_rejects_a_batch_before_any_row_is_parsed_or_written(tmp_path):
    from datetime import UTC, datetime

    from pattern_helpers import history

    from wingo_ai_research.database import HistoryRepository
    from wingo_ai_research.integration import HistoryBatch, HistoryReceiver, SourceAuthorization

    repo = HistoryRepository(tmp_path / "gated.sqlite3")
    rows = [
        {"period_id": row.period_id, "number": row.number, "colour": row.colour, "size": row.size}
        for row in history([1, 2, 3])
    ]
    receiver = HistoryReceiver(
        repo,
        SourceAuthorization("test-feed", "Test feed", True, "game-1"),
        session_gate=lambda: False,
    )
    with pytest.raises(PermissionError):
        receiver.receive(HistoryBatch(rows, datetime(2026, 12, 16, tzinfo=UTC)))
    assert not repo.path.is_file()  # nothing was written: rejected before any processing

    # An absent gate, and one that allows, behave exactly as before: additive, off by default.
    allowed = HistoryReceiver(
        repo,
        SourceAuthorization("test-feed", "Test feed", True, "game-1"),
        session_gate=lambda: True,
    )
    accepted = allowed.receive(HistoryBatch(rows, datetime(2026, 12, 16, tzinfo=UTC)))
    assert accepted.insertion.inserted == 3


def test_retry_recovers_features_after_interrupted_post_commit_refresh(tmp_path, monkeypatch):
    from datetime import UTC, datetime

    from wingo_ai_research.database import HistoryRepository
    from wingo_ai_research.feature_store import FeatureStore
    from wingo_ai_research.integration import HistoryBatch, HistoryReceiver, SourceAuthorization
    from wingo_ai_research.training_controller import TrainingController

    repo = HistoryRepository(tmp_path / "recover.sqlite3")
    authorization = SourceAuthorization("test-feed", "Test feed", True, "game-1")
    batch = HistoryBatch([ROW], datetime(2026, 12, 16, tzinfo=UTC), batch_id="batch-1")

    def interrupted(*args, **kwargs):
        raise RuntimeError("Derived refresh interrupted")

    with monkeypatch.context() as patched:
        patched.setattr(TrainingController, "refresh", interrupted)
        first = HistoryReceiver(repo, authorization).receive(batch)
    assert first.insertion.inserted == 1 and "Import saved" in first.feature_warning
    assert repo.integration_status()["last_error"]["kind"] == "analysis"

    recovered = HistoryReceiver(HistoryRepository(repo.path), authorization).receive(batch)
    assert recovered.replayed and recovered.feature_update.feature_count == 618
    assert FeatureStore(repo).is_current()
    assert repo.metrics().import_runs == 1


def test_sync_counters_do_not_wait_for_a_blocked_prediction_report(tmp_path):
    from threading import Event, Thread
    from types import SimpleNamespace

    from wingo_ai_research.database import HistoryRepository
    from wingo_ai_research.integration import HistoryReceiver, SourceAuthorization

    repo = HistoryRepository(tmp_path / "independent-health.sqlite3")
    repo.initialize()
    receiver = HistoryReceiver(repo, SourceAuthorization("test-feed", "Test feed", True))
    entered, release, completed = Event(), Event(), Event()

    def blocked_report():
        entered.set()
        release.wait(10)
        raise RuntimeError("Controlled report interruption")

    receiver._prediction_reader = SimpleNamespace(read=blocked_report)

    def prediction():
        try:
            receiver.prediction_status()
        except RuntimeError:
            pass

    def counters():
        assert receiver.sync_status()["database_count"] == 0
        completed.set()

    forecast = Thread(target=prediction, daemon=True)
    status = Thread(target=counters, daemon=True)
    forecast.start()
    try:
        assert entered.wait(5)
        status.start()
        assert completed.wait(3), "Sync counters waited for unrelated prediction work"
    finally:
        release.set()
        forecast.join(5)
        if status.ident is not None:
            status.join(5)


def test_receiver_detects_missing_provenance_before_listening(tmp_path):
    import sqlite3

    from wingo_ai_research.database import DatabaseError, HistoryRepository
    from wingo_ai_research.integration import HistoryReceiver, SourceAuthorization

    repo = HistoryRepository(tmp_path / "integrity.sqlite3")
    repo.initialize()
    with sqlite3.connect(repo.path) as connection:
        connection.execute(
            "INSERT INTO results VALUES ('1', 5, 'green+violet', 'big', "
            "'2026-12-16T00:00:00+00:00', '2026-12-16T00:00:00+00:00', 'test')"
        )
    receiver = HistoryReceiver(repo, SourceAuthorization("test-feed", "Test feed", True))
    with pytest.raises(DatabaseError, match="integrity check"):
        receiver.check_connection()
    assert repo.integration_status()["last_error"]["kind"] == "integrity"
    assert repo.count_records() == 1


def test_demo_page_and_health_are_scoped_to_the_synthetic_loopback_listener():
    import hashlib

    with pytest.raises(ValueError, match="external page"):
        CollectionBridge(
            lambda *_: {},
            allowed_url=PAGE,
            demo_html=b"<p>Simulated history</p>",
            game_id="fixture",
            source_id="demo",
        )
    instance = CollectionBridge(
        lambda *_: {},
        allowed_url=None,
        port=0,
        demo_html=b"<p>Simulated history</p>",
        game_id="fixture",
        source_id="demo",
    ).start()
    try:
        assert instance.allowed_url == instance.address + "/phase5a-demo.html"
        address = urlsplit(instance.address)
        with closing(
            http.client.HTTPConnection(address.hostname, address.port, timeout=5)
        ) as connection:
            connection.request("GET", "/phase5a-demo.html")
            result = connection.getresponse()
            assert result.status == 200
            assert result.read() == b"<p>Simulated history</p>"
            assert "default-src 'none'" in result.getheader("Content-Security-Policy")
        code, _, health = request(instance, method="GET", path="/health")
        assert code == 200 and health["demo"]
        assert health["page_sha256"] == hashlib.sha256(instance.allowed_url.encode()).hexdigest()
        code, _, probe = request(instance, path="/health", payload={"version": 1})
        assert code == 200 and probe["batches"] == 0 and probe["protocol_version"] == 1
        assert (
            request(
                instance,
                path="/health",
                payload={"version": 1},
                headers={"Origin": "http://127.0.0.1"},
            )[0]
            == 403
        )
        assert (
            request(instance, method="GET", path="/health", headers={"Authorization": ""})[0] == 401
        )
    finally:
        instance.stop()


def test_repeated_health_probes_do_not_claim_collection_success(bridge):
    for _ in range(3):
        code, _, status = request(bridge, path="/health", payload={"version": 1})
        assert code == 200
        assert status["last_contact"] is not None
        assert status["batches"] == status["rows_received"] == status["collection_requests"] == 0
        assert status["last_collection"] is status["last_batch_at"] is None
        assert status["collection_state"] == "waiting"
    assert request(bridge)[0] == 200
    assert bridge.status["collection_state"] == "recent"
    from datetime import UTC, datetime, timedelta

    with bridge._lock:
        bridge._state["last_batch_at"] = (datetime.now(UTC) - timedelta(minutes=12)).isoformat()
    code, _, status = request(bridge, path="/health", payload={"version": 1})
    assert code == 200 and status["collection_state"] == "stale"
    assert status["batches"] == status["collection_requests"] == 1


def test_invalid_collection_attempt_is_visible_without_success_counters(bridge, caplog):
    assert request(bridge, payload={"bad": "payload"})[0] == 400
    status = bridge.status
    assert status["collection_requests"] == 1 and status["batches"] == 0
    assert status["collection_state"] == "waiting"
    assert "HTTP 400" in caplog.text
    assert bridge.token not in caplog.text


def test_local_simulator_health_then_collection_and_exact_replay(tmp_path):
    from datetime import UTC, datetime

    from wingo_ai_research.database import HistoryRepository
    from wingo_ai_research.integration import HistoryBatch, HistoryReceiver, SourceAuthorization
    from wingo_ai_research.simulation import GAME, NAME, SOURCE, SyntheticHistory, simulated_page

    recorded = HistoryRepository(tmp_path / "recorded.sqlite3")
    recorded.initialize()
    repository = HistoryRepository(tmp_path / "isolated.simulation.sqlite3")
    receiver = HistoryReceiver(repository, SourceAuthorization(SOURCE, NAME, True, GAME))
    receiver.check_connection()
    now = [0]
    feed = SyntheticHistory(repository, clock=lambda: now[0])

    def receive(_page, rows, collected_at, envelope):
        outcome = receiver.receive(
            HistoryBatch(
                rows, datetime.fromisoformat(collected_at), GAME, SOURCE, envelope["batch_id"]
            ),
            desktop_schedules=True,
        )
        return {
            "inserted": outcome.insertion.inserted,
            "duplicates": outcome.insertion.duplicates,
            "replayed": outcome.replayed,
        }

    instance = CollectionBridge(
        lambda *_: {},
        None,
        port=0,
        on_envelope=receive,
        game_id=GAME,
        source_id=SOURCE,
        demo_html=simulated_page(),
        status_provider=receiver.sync_status,
    ).start()
    try:
        assert request(instance, path="/health", payload={"version": 1})[2]["batches"] == 0
        fields = ("period_id", "number", "colour", "size", "completed", "game_id")
        payload = {
            "version": 1,
            "source_url": instance.allowed_url,
            "game_id": GAME,
            "source_id": SOURCE,
            "batch_id": "simulator-first",
            "collected_at": datetime.now(UTC).isoformat(),
            "rows": [dict(zip(fields, row, strict=True)) for row in feed.snapshot()["rows"]],
        }
        code, _, first = request(instance, payload=payload)
        assert code == 200 and first["counts"]["inserted"] == 8
        code, _, replay = request(instance, payload=payload)
        assert code == 200 and replay["replayed"]
        now[0] = 31
        payload = {
            **payload,
            "batch_id": "simulator-next",
            "rows": [dict(zip(fields, row, strict=True)) for row in feed.snapshot()["rows"]],
        }
        assert request(instance, payload=payload)[0] == 200
        code, _, health = request(instance, path="/health", payload={"version": 1})
        assert code == 200 and health["collection_state"] == "recent"
        assert health["batches"] == 3 and health["database_count"] == 10
        assert health["latest_completed_period"] == "000110"
        assert health["missing_periods"] == 0 and health["last_successful_sync"]
        assert recorded.count_records() == 0
        assert repository.metrics().import_runs == 2
    finally:
        instance.stop()


def test_receiver_ingestion_continues_across_structured_date_rollover(tmp_path):
    """Isolated synthetic outcomes on recorded period-boundary identifiers."""
    from datetime import UTC, datetime

    from wingo_ai_research.database import HistoryRepository
    from wingo_ai_research.integration import HistoryBatch, HistoryReceiver, SourceAuthorization

    repository = HistoryRepository(tmp_path / "date-rollover.sqlite3")
    receiver = HistoryReceiver(
        repository, SourceAuthorization("rollover", "Local fixture", True, "test")
    )
    receiver.check_connection()

    def receive(_url, rows, collected_at, envelope):
        outcome = receiver.receive(
            HistoryBatch(
                rows, datetime.fromisoformat(collected_at), "test", "rollover", envelope["batch_id"]
            ),
            desktop_schedules=True,
        )
        return {"inserted": outcome.insertion.inserted, "duplicates": outcome.insertion.duplicates}

    instance = CollectionBridge(
        lambda *_: {},
        PAGE,
        port=0,
        on_envelope=receive,
        game_id="test",
        source_id="rollover",
        status_provider=receiver.sync_status,
    ).start()
    try:
        for identity, periods in [
            ("before", ["20261218100052878", "20261218100052880"]),
            ("after", ["20261219100050001", "20261219100050004"]),
        ]:
            code, _, result = request(
                instance,
                payload={
                    "version": 1,
                    "game_id": "test",
                    "source_id": "rollover",
                    "batch_id": identity,
                    "source_url": PAGE,
                    "collected_at": datetime.now(UTC).isoformat(),
                    "rows": [{**ROW, "period_id": period} for period in periods],
                },
            )
            assert code == 200 and result["counts"]["inserted"] == 2
        code, _, health = request(instance, path="/health", payload={"version": 1})
        assert code == 200 and health["batches"] == 2 and health["database_count"] == 4
        assert health["missing_periods"] == 3
        assert health["latest_completed_period"] == "20261219100050004"
        assert health["last_error"] is health["sync_error"] is None
        assert repository.detect_missing_periods().unquantified_boundaries == 1
    finally:
        instance.stop()

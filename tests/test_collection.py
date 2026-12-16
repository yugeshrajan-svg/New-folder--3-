import http.client
import json
import threading
import time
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
        "Authorization": f"Bearer {TOKEN}",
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

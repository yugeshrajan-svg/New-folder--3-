"""Authenticated loopback bridge for explicitly authorized displayed history.

This module never opens a website, reads browser cookies, or navigates a tab.
The Chrome extension supplies visible results; the application callback validates
and persists them. Stopping closes the listener. An already accepted transaction
may finish, which avoids interrupting a durable SQLite write halfway through.
"""

from __future__ import annotations

import hmac
import json
import re
import secrets
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit, urlunsplit

_EXTENSION_ORIGIN = re.compile(r"chrome-extension://[a-p]{32}\Z")
_COLLECTION_TIME = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])\Z"
)
_COUNTS = {"inserted", "duplicates", "conflicts", "invalid_rows", "total_rows"}


def normalized_page_url(value: str) -> str:
    """Match the exact HTTPS page, including query/hash routes, without network access."""
    if not isinstance(value, str) or len(value) > 8192 or any(ord(c) < 33 for c in value):
        raise ValueError("Enter a valid HTTPS history page URL without whitespace.")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Invalid authorized history page URL.") from exc
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Only HTTPS history pages without embedded credentials are supported.")
    hostname = parsed.hostname.encode("idna").decode("ascii").lower()
    if ":" in hostname:
        hostname = f"[{hostname}]"
    authority = hostname + (f":{port}" if port is not None and port != 443 else "")
    return urlunsplit(("https", authority, parsed.path or "/", parsed.query, parsed.fragment))


def sanitize_source_url(value: str) -> str:
    """Omit URL query/fragment values from stored provenance and status output."""
    parsed = urlsplit(normalized_page_url(value))
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON keys are not supported.")
        result[key] = value
    return result


def _reject_nonfinite(_):
    raise ValueError("Nonfinite JSON values are not supported.")


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False
    allow_reuse_address = True

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(3)
        return connection, address


class CollectionBridge:
    """Receive one authorized page's history on IPv4 loopback only.

    ``on_batch(source_url, rows, collected_at)`` runs on a request thread,
    serially. ``source_url`` excludes query and fragment values; the incoming
    URL is nevertheless checked against the complete authorized URL. The
    callback should return nonnegative import counts and may raise ValueError
    to reject invalid data. ``port=0`` selects a free port for tests.
    """

    def __init__(
        self,
        on_batch: Callable[[str, list[dict[str, Any]], str], dict[str, int]],
        allowed_url: str,
        token: str | None = None,
        port: int = 8765,
        *,
        max_rows: int = 5000,
        max_bytes: int = 2 * 1024 * 1024,
    ):
        if not callable(on_batch):
            raise TypeError("on_batch must be callable")
        if type(port) is not int or not 0 <= port <= 65535:
            raise ValueError("Port must be between 0 and 65535.")
        if any(type(v) is not int or v < 1 for v in (max_rows, max_bytes)):
            raise ValueError("Collection limits must be positive integers.")
        self.allowed_url = normalized_page_url(allowed_url)
        self.token = token or secrets.token_urlsafe(32)
        if not isinstance(self.token, str) or not re.fullmatch(
            r"[A-Za-z0-9_-]{32,256}", self.token
        ):
            raise ValueError("Collection token must be 32–256 URL-safe characters.")
        self.port = port
        self.max_rows = max_rows
        self.max_bytes = max_bytes
        self._on_batch = on_batch
        self._server: _Server | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._import_lock = threading.Lock()
        self._stopping = threading.Event()
        self._state: dict[str, Any] = {
            "running": False,
            "address": "",
            "batches": 0,
            "rows_received": 0,
            "last_counts": {},
            "last_collection": None,
            "last_error": None,
            "failures": 0,
        }

    @property
    def address(self) -> str:
        return self.status["address"]

    @property
    def status(self) -> dict[str, Any]:
        with self._lock:
            return {**self._state, "last_counts": dict(self._state["last_counts"])}

    def start(self) -> CollectionBridge:
        if self._server is not None:
            return self
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *_):
                # Requests contain a session token; never log headers or URLs.
                return

            def _origin(self):
                origin = self.headers.get("Origin", "")
                return origin if _EXTENSION_ORIGIN.fullmatch(origin) else None

            def _respond(self, status: int, payload: dict):
                encoded = json.dumps(payload, ensure_ascii=True).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(encoded)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                origin = self._origin()
                if origin:
                    self.send_header("Access-Control-Allow-Origin", origin)
                    self.send_header("Vary", "Origin")
                self.end_headers()
                try:
                    self.wfile.write(encoded)
                except OSError:
                    pass  # A disconnected client must not undo a committed import.

            def _transport_valid(self) -> bool:
                expected = f"127.0.0.1:{self.server.server_port}"
                if self.headers.get("Host") != expected or self.client_address[0] != "127.0.0.1":
                    self._respond(403, {"error": "Loopback host required."})
                    return False
                if not self._origin():
                    self._respond(403, {"error": "Chrome extension origin required."})
                    return False
                if bridge._stopping.is_set():
                    self._respond(503, {"error": "Collection is stopped."})
                    return False
                return True

            def _authenticated(self) -> bool:
                if not self._transport_valid():
                    return False
                supplied = self.headers.get("Authorization", "")
                if not hmac.compare_digest(
                    supplied.encode("utf-8"), f"Bearer {bridge.token}".encode("ascii")
                ):
                    self._respond(401, {"error": "Invalid collection session token."})
                    return False
                return True

            def do_OPTIONS(self):
                if not self._transport_valid():
                    return
                requested_headers = {
                    value.strip().lower()
                    for value in self.headers.get("Access-Control-Request-Headers", "").split(",")
                    if value.strip()
                }
                if (
                    self.path not in {"/collect", "/health"}
                    or self.headers.get("Access-Control-Request-Method") not in {"POST", "GET"}
                    or not requested_headers <= {"authorization", "content-type"}
                ):
                    self._respond(403, {"error": "Unsupported collection preflight."})
                    return
                self.send_response(204)
                self.send_header("Access-Control-Allow-Origin", self._origin())
                self.send_header("Vary", "Origin")
                self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
                self.send_header("Access-Control-Max-Age", "60")
                if self.headers.get("Access-Control-Request-Private-Network") == "true":
                    self.send_header("Access-Control-Allow-Private-Network", "true")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self):
                if self._authenticated():
                    if self.path != "/health":
                        self._respond(404, {"error": "Unknown collection endpoint."})
                    else:
                        self._respond(200, bridge.status)

            def do_POST(self):
                if not self._authenticated():
                    return
                if self.path != "/collect":
                    self._respond(404, {"error": "Unknown collection endpoint."})
                    return
                if self.headers.get("Transfer-Encoding"):
                    self._respond(400, {"error": "Chunked uploads are not supported."})
                    return
                if self.headers.get_content_type() != "application/json":
                    self._respond(415, {"error": "Use application/json."})
                    return
                try:
                    length = int(self.headers.get("Content-Length", "-1"))
                except ValueError:
                    length = -1
                if not 0 < length <= bridge.max_bytes:
                    self._respond(413, {"error": "Collection payload is missing or too large."})
                    return
                try:
                    content = self.rfile.read(length)
                    if len(content) != length:
                        raise ValueError("Incomplete payload")
                    payload = json.loads(
                        content.decode("utf-8"),
                        object_pairs_hook=_unique_object,
                        parse_constant=_reject_nonfinite,
                    )
                    source_url, rows, collected_at = bridge._validate_payload(payload)
                except (UnicodeError, ValueError, OverflowError, RecursionError, TimeoutError):
                    self._respond(
                        400, {"error": "Invalid collection payload or unauthorized page."}
                    )
                    return
                if not bridge._import_lock.acquire(blocking=False):
                    self._respond(
                        503, {"error": "Another collection import is running; retry later."}
                    )
                    return
                try:
                    if bridge._stopping.is_set():
                        self._respond(503, {"error": "Collection is stopped."})
                        return
                    result = bridge._on_batch(source_url, rows, collected_at)
                    counts = {
                        key: value
                        for key, value in (result or {}).items()
                        if key in _COUNTS and type(value) is int and value >= 0
                    }
                    with bridge._lock:
                        bridge._state["batches"] += 1
                        bridge._state["rows_received"] += len(rows)
                        bridge._state["last_counts"] = counts
                        bridge._state["last_collection"] = collected_at
                        bridge._state["last_error"] = None
                    self._respond(200, {"ok": True, "counts": counts})
                except Exception as exc:
                    message = (
                        "Records rejected by the importer; check the desktop validation details."
                        if isinstance(exc, ValueError)
                        else "Local import failed; check the desktop database status and retry."
                    )
                    with bridge._lock:
                        bridge._state["failures"] += 1
                        bridge._state["last_error"] = message
                    self._respond(422 if isinstance(exc, ValueError) else 503, {"error": message})
                finally:
                    bridge._import_lock.release()

        self._stopping.clear()
        server = _Server(("127.0.0.1", self.port), Handler)
        self._server = server
        with self._lock:
            self._state["running"] = True
            self._state["address"] = f"http://127.0.0.1:{server.server_port}"
        self._thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.1},
            daemon=True,
            name="wingo-collection-bridge",
        )
        self._thread.start()
        return self

    def _validate_payload(self, payload):
        if not isinstance(payload, dict) or set(payload) != {"source_url", "rows", "collected_at"}:
            raise ValueError("Unexpected collection fields")
        if normalized_page_url(payload["source_url"]) != self.allowed_url:
            raise ValueError("Page was not authorized")
        rows = payload["rows"]
        if not isinstance(rows, list) or not 1 <= len(rows) <= self.max_rows:
            raise ValueError("Invalid row count")
        for row in rows:
            if (
                not isinstance(row, dict)
                or not {"period_id", "number", "colour", "size"} <= set(row)
                or not set(row) <= {"period_id", "number", "colour", "size", "timestamp"}
                or any(
                    not isinstance(value, (str, int)) or type(value) is bool
                    for value in row.values()
                )
            ):
                raise ValueError("Invalid row shape")
        collected_at = payload["collected_at"]
        if not isinstance(collected_at, str) or not _COLLECTION_TIME.fullmatch(collected_at):
            raise ValueError("Invalid collection timestamp")
        stamp = datetime.fromisoformat(collected_at.replace("Z", "+00:00"))
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            raise ValueError("Collection timestamp must contain an offset")
        return (
            sanitize_source_url(self.allowed_url),
            rows,
            stamp.astimezone(UTC).isoformat(timespec="microseconds"),
        )

    def stop(self) -> None:
        self._stopping.set()
        with self._lock:
            self._state["running"] = False
        server, self._server = self._server, None
        if server is not None:
            server.shutdown()
            server.server_close()
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1)

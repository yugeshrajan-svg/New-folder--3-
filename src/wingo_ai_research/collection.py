"""Authenticated loopback bridge for explicitly authorized displayed history.

This module never opens a website, reads browser cookies, or navigates a tab.
The Chrome extension supplies visible results; the application callback validates
and persists them. Stopping closes the listener. An already accepted transaction
may finish, which avoids interrupting a durable SQLite write halfway through.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
from collections import deque
from collections.abc import Callable, Mapping
from contextlib import suppress
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from time import monotonic
from typing import Any
from urllib.parse import parse_qsl, urlsplit, urlunsplit

from .database import BatchIdentityConflict
from .domain import history_identifier

_EXTENSION_ORIGIN = re.compile(r"chrome-extension://[a-p]{32}\Z")
_COLLECTION_TIME = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])\Z"
)
_VERSION = 1
_LOGGER = logging.getLogger(__name__)
DEMO_PATH = "/phase5a-demo.html"
_DEMO_SCRIPT = "/phase5a-demo.js"
_DEMO_HISTORY = "/phase5a-demo-history"
_COUNTS = {"inserted", "duplicates", "conflicts", "invalid_rows", "total_rows"}
_HEALTH_FIELDS = {
    "database_count",
    "latest_completed_period",
    "last_successful_sync",
    "missing_periods",
    "sync_error",
}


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


_SECRET_PARTS = (
    "token",
    "session",
    "secret",
    "passw",
    "auth",
    "signature",
    "apikey",
    "api_key",
    "jwt",
    "credential",
    "cookie",
    "ticket",
)
_SECRET_NAMES = {"sid", "sig", "key", "code", "state", "nonce", "otp", "pin", "pwd"}


def _secret_name(name: str) -> bool:
    name = name.lower()
    return name in _SECRET_NAMES or any(part in name for part in _SECRET_PARTS)


def _has_secret(query: str) -> bool:
    return any(_secret_name(name) for name, _ in parse_qsl(query, keep_blank_values=True))


def storable_page_url(value: str) -> tuple[str, bool]:
    """The address worth remembering between sessions, and whether it is complete.

    Query and route parameters are kept unless one looks like a credential
    (token, session, key and the like); then only the page without them is
    kept, so a restart asks for the full address again.
    """
    page = normalized_page_url(value)
    parsed = urlsplit(page)
    if _has_secret(parsed.query) or _has_secret(parsed.fragment.partition("?")[2]):
        return sanitize_source_url(page), False
    return page, True


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON keys are not supported.")
        result[key] = value
    return result


def _reject_nonfinite(_):
    raise ValueError("Nonfinite JSON values are not supported.")


class ContactMonitor:
    """Notice when a paired browser goes quiet.

    The browser checks in at every sync interval, which the user may set up to 300
    seconds, so the accepted silence follows the recent rhythm. Times are monotonic.
    """

    SILENCE = 90.0
    LONGEST_INTERVAL = 330.0

    def __init__(self):
        self._contact: str | None = None
        self._at = 0.0
        self._gaps: deque[float] = deque(maxlen=5)

    def silent_for(self, contact: str | None, now: float) -> float | None:
        """Seconds without contact once the browser counts as interrupted, else None."""
        if contact != self._contact:
            if self._contact is not None and now - self._at <= self.LONGEST_INTERVAL:
                self._gaps.append(now - self._at)
            self._contact, self._at = contact, now
        silence = now - self._at
        limit = max(self.SILENCE, 2 * max(self._gaps, default=0.0))
        return silence if contact is not None and silence > limit else None


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False
    # On Windows this option would let two running apps listen on the same port.
    allow_reuse_address = os.name != "nt"

    def __init__(self, *args, **kwargs):
        self._connections = threading.BoundedSemaphore(8)
        self._last_capacity_warning = float("-inf")
        super().__init__(*args, **kwargs)

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(3)
        return connection, address

    def process_request(self, request, client_address):
        if not self._connections.acquire(blocking=False):
            now = monotonic()
            if now - self._last_capacity_warning >= 15:
                _LOGGER.warning("Receiver request capacity reached (8); new connection closed.")
                self._last_capacity_warning = now
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._connections.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._connections.release()


class CollectionBridge:
    """Receive one authorized page's history on IPv4 loopback only.

    ``on_batch(source_url, rows, collected_at)`` runs on a request thread,
    serially. ``source_url`` excludes query and fragment values; the incoming
    URL is nevertheless checked against the complete authorized URL. The
    callback should return nonnegative import counts and may raise ValueError
    to reject invalid data. ``port=0`` selects a free port for tests.
    ``status_provider`` supplies a local summary after health request authentication.
    """

    def __init__(
        self,
        on_batch: Callable[[str, list[dict[str, Any]], str], dict[str, int]],
        allowed_url: str | None,
        token: str | None = None,
        port: int = 8765,
        *,
        max_rows: int = 5000,
        max_bytes: int = 2 * 1024 * 1024,
        on_envelope: Callable | None = None,
        on_error: Callable[[], None] | None = None,
        game_id: str | None = None,
        source_id: str | None = None,
        extension_id: str | None = None,
        demo_html: bytes | None = None,
        demo_script: bytes | None = None,
        demo_history: Callable[[], dict] | None = None,
        status_provider: Callable[[], Mapping[str, Any]] | None = None,
        prediction_provider: Callable[[], Mapping[str, Any]] | None = None,
    ):
        for name, callback in (
            ("on_batch", on_batch),
            ("on_envelope", on_envelope),
            ("on_error", on_error),
            ("demo_history", demo_history),
            ("status_provider", status_provider),
            ("prediction_provider", prediction_provider),
        ):
            if (name == "on_batch" or callback is not None) and not callable(callback):
                raise TypeError(f"{name} must be callable")
        if type(port) is not int or not 0 <= port <= 65535:
            raise ValueError("Port must be between 0 and 65535.")
        if any(type(v) is not int or v < 1 for v in (max_rows, max_bytes)):
            raise ValueError("Collection limits must be positive integers.")
        if demo_html is not None and (allowed_url is not None or not isinstance(demo_html, bytes)):
            raise ValueError("A local demo cannot be paired with an external page.")
        if (demo_script is not None or demo_history is not None) and (
            demo_html is None or not isinstance(demo_script, bytes) or demo_history is None
        ):
            raise ValueError("Continuous history requires a local demonstration and its script.")
        self._demo_html = demo_html
        self._demo_script = demo_script
        self._demo_history = demo_history
        self.allowed_url = normalized_page_url(allowed_url) if demo_html is None else None
        self.token = token or secrets.token_urlsafe(32)
        if not isinstance(self.token, str) or not re.fullmatch(
            r"[A-Za-z0-9_-]{32,256}", self.token
        ):
            raise ValueError("Collection token must be 32–256 URL-safe characters.")
        self._durable_demo = token is not None and demo_html is not None
        self.port = port
        self.max_rows = max_rows
        self.max_bytes = max_bytes
        self._on_batch = on_batch
        self._on_envelope = on_envelope
        self._on_error = on_error
        self._status_provider = status_provider
        self._prediction_provider = prediction_provider
        self.game_id = history_identifier(game_id, "Game ID") if game_id is not None else None
        self.source_id = (
            history_identifier(source_id, "Source ID") if source_id is not None else None
        )
        self._paired_origin = f"chrome-extension://{extension_id}" if extension_id else None
        if self._paired_origin and not _EXTENSION_ORIGIN.fullmatch(self._paired_origin):
            raise ValueError("Chrome extension ID must contain 32 letters from a through p.")
        self._server: _Server | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._import_lock = threading.Lock()
        self._stopping = threading.Event()
        if demo_html is not None and (self.game_id is None or self.source_id is None):
            raise ValueError("The local demo requires a paired game and source.")
        self._state: dict[str, Any] = {
            "running": False,
            "address": "",
            "batches": 0,
            "rows_received": 0,
            "last_counts": {},
            "last_collection": None,
            "last_batch_at": None,
            "collection_requests": 0,
            "last_contact": None,
            "protocol_version": _VERSION,
            "game_id": self.game_id,
            "source_id": self.source_id,
            "demo": demo_html is not None,
            "page_sha256": None,
            "last_error": None,
            "retryable_error": False,
            "failures": 0,
        }

    @property
    def address(self) -> str:
        return self.status["address"]

    @property
    def status(self) -> dict[str, Any]:
        thread = self._thread
        with self._lock:
            last_batch = self._state["last_batch_at"]
            age = (
                (datetime.now(UTC) - datetime.fromisoformat(last_batch)).total_seconds()
                if last_batch
                else None
            )
            activity = "waiting" if age is None else "stale" if age > 660 else "recent"
            return {
                **self._state,
                "last_counts": dict(self._state["last_counts"]),
                "listening": thread is not None and thread.is_alive(),
                "collection_state": activity if self._state["running"] else "stopped",
            }

    def _health_status(self) -> dict[str, Any]:
        status = self.status
        if self._status_provider is not None:
            try:
                summary = self._status_provider()
                status.update({key: summary[key] for key in _HEALTH_FIELDS if key in summary})
            except Exception:
                # The listener is paired even when its history database is unavailable.
                status["sync_error"] = "Could not read the local synchronization status."
        if self._prediction_provider is not None:
            try:
                prediction = self._prediction_provider()
                status["prediction"] = {
                    key: prediction[key]
                    for key in (
                        "period_id",
                        "number",
                        "colour",
                        "size",
                        "expires_at",
                        "state",
                        "reason",
                        "mode",
                        "model_name",
                        "model_version",
                        "validation",
                        "notice",
                        "probabilities",
                        "probability_text",
                        "tied",
                        "snapshot_id",
                        "after_period",
                        "estimated_at",
                        "results",
                        "last_result",
                        "wrong_streaks",
                    )
                    if key in prediction
                }
            except Exception:
                status["prediction"] = None
        return status

    def start(self) -> CollectionBridge:
        if self._server is not None:
            return self
        bridge = self
        generation = secrets.token_hex(16)

        def proof(label: str, value: str) -> str:
            message = f"{label}:{value}".encode()
            return hmac.digest(bridge.token.encode("ascii"), message, "sha256").hex()

        browser_token = proof("wingo-simulator-bearer", generation)

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"
            authenticated = False

            def log_message(self, *_):
                # Requests contain a session token; never log headers or URLs.
                return

            def _origin(self):
                origins = self.headers.get_all("Origin", [])
                if len(origins) != 1 or not _EXTENSION_ORIGIN.fullmatch(origins[0]):
                    return None
                return origins[0] if bridge._paired_origin in (None, origins[0]) else None

            def _respond(self, status: int, payload: dict, *, log_issue: bool = True):
                if self.authenticated and status >= 400:
                    _LOGGER.warning("Receiver rejected authenticated request: HTTP %d", status)
                    with bridge._lock:
                        bridge._state["failures"] += 1
                        bridge._state["last_error"] = payload["error"]
                        bridge._state["retryable_error"] = status >= 500
                        bridge._state["last_error_at"] = datetime.now(UTC).isoformat()
                    if log_issue and bridge._on_error:
                        bridge._on_error()
                encoded = json.dumps(payload, ensure_ascii=True).encode("utf-8")
                try:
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
                    self.wfile.write(encoded)
                except OSError:
                    pass  # A disconnected client must not undo a committed import.

            def _transport_valid(self) -> bool:
                expected = f"127.0.0.1:{self.server.server_port}"
                if (
                    self.headers.get_all("Host") != [expected]
                    or self.client_address[0] != "127.0.0.1"
                ):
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
                supplied = self.headers.get_all("Authorization", [])
                tokens = (bridge.token, browser_token) if bridge._durable_demo else (bridge.token,)
                if len(supplied) != 1 or not any(
                    hmac.compare_digest(
                        supplied[0].encode("utf-8"), f"Bearer {token}".encode("ascii")
                    )
                    for token in tokens
                ):
                    self._respond(401, {"error": "Invalid collection session token."})
                    return False
                with bridge._lock:
                    origin = self._origin()
                    if origin is not None:
                        bridge._paired_origin = origin
                        bridge._state["last_contact"] = datetime.now(UTC).isoformat()
                if origin is None:
                    self._respond(403, {"error": "This session is paired to another extension."})
                    return False
                self.authenticated = True
                return True

            def do_OPTIONS(self):
                if not self._transport_valid():
                    return
                requested_headers = {
                    value.strip().lower()
                    for value in self.headers.get("Access-Control-Request-Headers", "").split(",")
                    if value.strip()
                }
                known_path = self.path in {"/collect", "/health"} or (
                    bridge._durable_demo and self.path.startswith("/simulator-proof/")
                )
                if (
                    not known_path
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

            def _serve_demo(self, payload: bytes, content_type: str):
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                policy = "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'"
                if bridge._demo_script is not None:
                    policy += "; script-src 'self'; connect-src 'self'"
                self.send_header("Content-Security-Policy", policy)
                self.end_headers()
                with suppress(OSError):
                    self.wfile.write(payload)

            def do_GET(self):
                if bridge._demo_html is not None and self.path in {
                    DEMO_PATH,
                    _DEMO_SCRIPT,
                    _DEMO_HISTORY,
                }:
                    if self.headers.get_all("Host") != [f"127.0.0.1:{self.server.server_port}"]:
                        self._respond(403, {"error": "Loopback host required."})
                        return
                    if self.path == DEMO_PATH:
                        self._serve_demo(bridge._demo_html, "text/html; charset=utf-8")
                        return
                    if self.path == _DEMO_SCRIPT and bridge._demo_script is not None:
                        self._serve_demo(bridge._demo_script, "text/javascript; charset=utf-8")
                        return
                    if self.path == _DEMO_HISTORY and bridge._demo_history is not None:
                        try:
                            state = bridge._demo_history()
                        except Exception:
                            self._respond(
                                503, {"error": "Simulator history is temporarily unavailable."}
                            )
                        else:
                            self._respond(200, state)
                        return
                if bridge._durable_demo and self.path.startswith("/simulator-proof/"):
                    if self._transport_valid():
                        nonce = self.path.removeprefix("/simulator-proof/")
                        if not re.fullmatch(r"[0-9a-f]{32}", nonce):
                            self._respond(400, {"error": "Invalid simulator challenge."})
                            return
                        address = f"127.0.0.1:{self.server.server_port}"
                        self._respond(
                            200,
                            {
                                "generation": generation,
                                "proof": proof(
                                    "wingo-simulator-proof", f"{address}:{nonce}:{generation}"
                                ),
                            },
                        )
                    return
                if self._authenticated():
                    if self.path != "/health":
                        self._respond(404, {"error": "Unknown collection endpoint."})
                    else:
                        self._respond(200, bridge._health_status())

            def do_POST(self):
                if bridge._durable_demo and self.path.startswith("/simulator-proof/"):
                    self.do_GET()
                    return
                if not self._authenticated():
                    return
                if self.path == "/health":
                    # Chrome may omit Origin on an extension's GET. The POST probe
                    # keeps the same Origin and bearer checks while remaining read-only.
                    self._respond(200, bridge._health_status())
                    return
                if self.path != "/collect":
                    self._respond(404, {"error": "Unknown collection endpoint."})
                    return
                with bridge._lock:
                    bridge._state["collection_requests"] += 1
                if self.headers.get("Transfer-Encoding"):
                    self._respond(400, {"error": "Chunked uploads are not supported."})
                    return
                if self.headers.get_content_type() != "application/json":
                    self._respond(415, {"error": "Use application/json."})
                    return
                try:
                    lengths = self.headers.get_all("Content-Length", [])
                    length = (
                        int(lengths[0])
                        if len(lengths) == 1 and lengths[0].isascii() and lengths[0].isdigit()
                        else -1
                    )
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
                    source_url, rows, collected_at, envelope = bridge._validate_payload(payload)
                except (UnicodeError, ValueError, OverflowError, RecursionError, OSError):
                    self._respond(
                        400, {"error": "Invalid collection payload or unauthorized page."}
                    )
                    return
                if not bridge._import_lock.acquire(blocking=False):
                    self._respond(
                        503,
                        {"error": "Another collection import is running; retry later."},
                        log_issue=False,
                    )
                    return
                try:
                    if bridge._stopping.is_set():
                        self._respond(503, {"error": "Collection is stopped."})
                        return
                    if envelope is not None:
                        result = bridge._on_envelope(source_url, rows, collected_at, envelope)
                    else:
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
                        bridge._state["last_batch_at"] = datetime.now(UTC).isoformat()
                        bridge._state["last_error"] = None
                        bridge._state["retryable_error"] = False
                    _LOGGER.info("Collection acknowledged: rows=%d counts=%s", len(rows), counts)
                    response = {"ok": True, "counts": counts}
                    if envelope is not None:
                        response.update(
                            version=_VERSION,
                            batch_id=envelope["batch_id"],
                            replayed=bool((result or {}).get("replayed")),
                        )
                    self._respond(200, response)
                except BatchIdentityConflict:
                    self._respond(
                        409,
                        {"error": "This batch ID has already been used."},
                        log_issue=False,
                    )
                except Exception as exc:
                    message = (
                        "Records rejected by the importer; check the desktop validation details."
                        if isinstance(exc, ValueError)
                        else "Local import failed; check the desktop database status and retry."
                    )
                    self._respond(
                        422 if isinstance(exc, ValueError) else 503,
                        {"error": message},
                        log_issue=False,
                    )
                finally:
                    bridge._import_lock.release()

        self._stopping.clear()
        server = _Server(("127.0.0.1", self.port), Handler)
        self._server = server
        with self._lock:
            self._state["running"] = True
            self._state["address"] = f"http://127.0.0.1:{server.server_port}"
            if self._demo_html is not None:
                self.allowed_url = self._state["address"] + DEMO_PATH
            scope = self.allowed_url.encode("utf-8")
            self._state["page_sha256"] = hashlib.sha256(scope).hexdigest()
        self._thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.1},
            daemon=True,
            name="wingo-collection-bridge",
        )
        self._thread.start()
        return self

    def _validate_payload(self, payload):
        legacy = {"source_url", "rows", "collected_at"}
        additional = {"version", "game_id", "source_id", "batch_id"}
        if not isinstance(payload, dict) or set(payload) not in (legacy, legacy | additional):
            raise ValueError("Unexpected collection fields")
        envelope = None
        if set(payload) == legacy | additional:
            if (
                type(payload["version"]) is not int
                or payload["version"] != _VERSION
                or self._on_envelope is None
                or self.game_id is None
                or self.source_id is None
                or payload["game_id"] != self.game_id
                or payload["source_id"] != self.source_id
            ):
                raise ValueError("Unsupported version or unpaired source")
            envelope = {key: payload[key] for key in additional}
            history_identifier(envelope["batch_id"], "Batch ID")
        source_url = payload["source_url"]
        if self._demo_html is None:
            source_url = normalized_page_url(source_url)
        if source_url != self.allowed_url:
            raise ValueError("Page was not authorized")
        rows = payload["rows"]
        if not isinstance(rows, list) or not 1 <= len(rows) <= self.max_rows:
            raise ValueError("Invalid row count")
        core = {"period_id", "number", "colour", "size"}
        permitted = core | {"timestamp", "completed"}
        if envelope is not None:
            permitted |= {"collection_timestamp", "game_id", "source_id"}
        for row in rows:
            if (
                not isinstance(row, dict)
                or not set(row) <= permitted
                or (envelope is None and not core <= set(row))
                or any(
                    type(value) not in (str, int)
                    and not (key == "completed" and type(value) is bool)
                    for key, value in row.items()
                )
            ):
                raise ValueError("Invalid row shape")
        collected_at = payload["collected_at"]
        if not isinstance(collected_at, str) or not _COLLECTION_TIME.fullmatch(collected_at):
            raise ValueError("Invalid collection timestamp")
        stamp = datetime.fromisoformat(collected_at.replace("Z", "+00:00"))
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            raise ValueError("Collection timestamp must contain an offset")
        provenance = (
            self.allowed_url
            if self._demo_html is not None
            else sanitize_source_url(self.allowed_url)
        )
        return (
            provenance,
            rows,
            stamp.astimezone(UTC).isoformat(timespec="microseconds"),
            envelope,
        )

    def restart(self) -> CollectionBridge:
        """Resume this authorized pairing on the same address if its listener ended."""
        if self.address:
            self.port = int(self.address.rsplit(":", 1)[1])
        self.stop()
        return self.start()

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

"""The local simulator: synthetic results on a localhost page, kept in their own database."""

from __future__ import annotations

import os
import re
import secrets
import stat
import sys
import tempfile
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from threading import Lock
from time import monotonic

from .database import HistoryRepository

GAME = "demo-wingo-30s"
SOURCE = "simulated-history-table"
NAME = "Simulated WinGo history"
NORMAL_INTERVAL = 30
ACCELERATED_INTERVAL = 1
SYNC_SECONDS = 10
DISCOVERY_PORTS = range(8765, 8769)
_INTERVALS = (NORMAL_INTERVAL, ACCELERATED_INTERVAL)
_FIRST_PERIOD = 101
# Match the completed results from the manual demonstration, including their original IDs.
_FIXTURE_NUMBERS = (7, 4, 3, 2, 5, 8, 9, 0, 1)
_LAST_FIXTURE = _FIRST_PERIOD + len(_FIXTURE_NUMBERS) - 1
_VISIBLE_ROWS = 8


def _period_id(period: int) -> str:
    return f"{period:06d}"


def _number(period: int) -> int:
    if period <= _LAST_FIXTURE:
        return _FIXTURE_NUMBERS[period - _FIRST_PERIOD]
    digest = sha256(f"{SOURCE}:{period}".encode()).digest()
    return int.from_bytes(digest, "big") * 10 // (1 << 256)


def _display_row(period: int) -> list[str]:
    number = _number(period)
    colour = "Green" if number % 2 else "Red"
    if number in (0, 5):
        colour += " + Violet"
    return [
        _period_id(period),
        str(number),
        colour,
        "Big" if number >= 5 else "Small",
        "Completed",
        GAME,
    ]


def simulation_database(history: str | Path) -> Path:
    """Synthetic results never share a file with recorded history."""
    path = Path(history)
    return path.with_name(path.name.removesuffix(".sqlite3") + ".simulation.sqlite3")


def pairing_token(database: Path) -> str:
    """Keep the simulator credential outside settings in an owner-only file."""
    target = database.with_suffix(".pairing")
    if not target.exists():
        fd, temporary = tempfile.mkstemp(prefix=".wingo-pairing-", dir=target.parent)
        try:
            with os.fdopen(fd, "w", encoding="ascii") as stream:
                stream.write(secrets.token_urlsafe(32))
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.link(temporary, target)
            except FileExistsError:
                pass  # Another instance created the same workspace's credential.
        finally:
            os.unlink(temporary)
    fd = os.open(
        target,
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0),
    )
    with os.fdopen(fd, encoding="ascii") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or (
            os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077)
        ):
            raise PermissionError("The simulator pairing file must be private to its owner.")
        token = stream.read(257)
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        raise ValueError("The simulator pairing credential is invalid.")
    return token


def _asset(name: str) -> bytes:
    root = (
        Path(sys._MEIPASS) if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[2]
    )
    return (root / "examples" / name).read_bytes()


def simulated_page(*, continuous: bool = False) -> bytes:
    page = _asset("phase5a-demo.html")
    if continuous:
        return page.replace(b"</head>", b'<script src="/phase5a-demo.js" defer></script>\n</head>')
    return page


def simulated_script() -> bytes:
    return _asset("phase5a-demo.js")


class SyntheticHistory:
    """A local clock and durable period cursor, independent of collected result writes."""

    def __init__(
        self, repository: HistoryRepository, interval: int = NORMAL_INTERVAL, *, clock=monotonic
    ):
        self.repository = repository
        self._clock = clock
        self._lock = Lock()
        self._interval = self._requested_interval = self._validate_interval(interval)
        self._due = clock() + interval
        self._completed: int | None = None
        self._first_pending = _FIRST_PERIOD

    @staticmethod
    def _validate_interval(interval: int) -> int:
        if type(interval) is not int or interval not in _INTERVALS:
            raise ValueError("Use the normal or accelerated simulation interval.")
        return interval

    def set_interval(self, interval: int) -> None:
        with self._lock:
            self._requested_interval = self._validate_interval(interval)

    def _restore(self, connection) -> int:
        with connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS simulation_clock "
                "(id INTEGER PRIMARY KEY CHECK (id=1), last_completed INTEGER NOT NULL)"
            )
            row = connection.execute(
                "SELECT last_completed FROM simulation_clock WHERE id=1"
            ).fetchone()
        return row[0] if row else _LAST_FIXTURE

    def _advance(self, connection) -> int:
        completed = self._completed if self._completed is not None else self._restore(connection)
        now = self._clock()
        if now >= self._due:
            elapsed = int((now - self._due) // self._interval) + 1
            with connection:
                saved = connection.execute(
                    "INSERT INTO simulation_clock VALUES (1, ?) "
                    "ON CONFLICT(id) DO UPDATE SET "
                    "last_completed=MAX(last_completed, excluded.last_completed) "
                    "RETURNING last_completed",
                    (completed + elapsed,),
                ).fetchone()
            completed = saved[0]
            self._due += elapsed * self._interval
        if self._requested_interval != self._interval:
            self._interval = self._requested_interval
            self._due = now + self._interval
        self._completed = completed
        return completed

    def _find_pending(self, connection, completed: int) -> int:
        first = self._first_pending
        while first <= completed:
            periods = [
                _period_id(period) for period in range(first, min(first + 128, completed + 1))
            ]
            placeholders = ",".join("?" for _ in periods)
            saved = {
                row[0]
                for row in connection.execute(
                    f"SELECT period_id FROM results WHERE period_id IN ({placeholders})", periods
                )
            }
            missing = next((period for period in periods if period not in saved), None)
            if missing is not None:
                return int(missing)
            first += len(periods)
        return first

    def snapshot(self, *, limit: int = _VISIBLE_ROWS) -> dict:
        """Offer the oldest unsynced rounds first so fast generation cannot hide them."""
        with self._lock, closing(self.repository._connect()) as connection:
            completed = self._advance(connection)
            pending = self._first_pending = self._find_pending(connection, completed)
            first = (
                pending
                if pending <= completed
                else max(_FIRST_PERIOD, completed - _VISIBLE_ROWS + 1)
            )
            return {
                "interval": self._interval,
                "latest": _period_id(completed),
                "backlog": pending <= completed,
                "rows": [
                    _display_row(period)
                    for period in range(first, min(first + limit, completed + 1))
                ],
            }

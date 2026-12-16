"""Consistent, verified local SQLite snapshots with bounded retention."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import tempfile
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import RLock
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .database import HistoryRepository

_LOCKS_GUARD = RLock()
_LOCKS: dict[tuple[str, str], RLock] = {}


class BackupError(RuntimeError):
    """A consistent database backup could not be completed."""


class BackupManager:
    """Own only generated snapshots in a dedicated local backup directory.

    SQLite's online backup API copies committed state, including active journals.
    A temporary backup is integrity-checked and flushed before atomic publication.
    This manager never copies a live database with filesystem copy commands.
    """

    def __init__(
        self,
        repository: HistoryRepository,
        directory: str | Path | None = None,
        *,
        keep: int = 10,
        timeout: float = 15,
    ):
        if type(keep) is not int or keep < 1:
            raise ValueError("Backup retention must be a positive integer.")
        if timeout <= 0:
            raise ValueError("Backup timeout must be positive.")
        self.repository = repository
        self.directory = (
            Path(directory).expanduser().resolve()
            if directory is not None
            else repository.path.parent / "backups"
        )
        self.keep = keep
        self.timeout = timeout
        digest = hashlib.sha256(str(repository.path).encode("utf-8")).hexdigest()[:8]
        stem = re.sub(r"[^A-Za-z0-9_-]", "_", repository.path.stem)[:40] or "history"
        self.prefix = f"{stem}__{digest}__"
        with _LOCKS_GUARD:
            self._lock = _LOCKS.setdefault((str(repository.path), str(self.directory)), RLock())

    def _backups(self) -> list[Path]:
        if not self.directory.is_dir():
            return []
        # No recursion and no arbitrary files: pruning is scoped to our own prefix.
        return sorted(
            (
                path
                for path in self.directory.glob(f"{self.prefix}*.sqlite3")
                if path.is_file() and not path.is_symlink()
            ),
            key=lambda path: path.name,
            reverse=True,
        )

    def latest_backup(self) -> Path | None:
        backups = self._backups()
        return backups[0] if backups else None

    def ensure_backup(
        self, *, reason: str = "daily", max_age: timedelta = timedelta(days=1)
    ) -> Path | None:
        """Create a backup when none exists or the newest is older than max_age.

        max_age=timedelta(0) forces a new pre-import backup. A nonexistent database
        has no state to protect and returns None without creating directories.
        """
        if max_age < timedelta(0):
            raise ValueError("Backup age must not be negative.")
        if not self.repository.path.is_file():
            return None
        latest = self.latest_backup()
        if latest is not None and max_age > timedelta(0):
            modified = datetime.fromtimestamp(latest.stat().st_mtime, UTC)
            if datetime.now(UTC) - modified < max_age:
                return None
        return self.create_backup(reason=reason)

    def create_backup(self, *, reason: str = "manual") -> Path:
        with self._lock:
            return self._create_backup(reason=reason)

    def _create_backup(self, *, reason: str) -> Path:
        if not self.repository.path.is_file():
            raise BackupError("The database does not exist; there is nothing to back up.")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("Backup reason must be nonempty text.")
        safe_reason = re.sub(r"[^A-Za-z0-9_-]", "_", reason)[:32]
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        target = self.directory / f"{self.prefix}{stamp}__{safe_reason}__{uuid.uuid4().hex}.sqlite3"
        temporary: Path | None = None
        source = destination = None
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            descriptor, name = tempfile.mkstemp(
                prefix=".wingo-backup-", suffix=".tmp", dir=self.directory
            )
            os.close(descriptor)
            temporary = Path(name)
            source = sqlite3.connect(
                f"{self.repository.path.as_uri()}?mode=ro", uri=True, timeout=self.timeout
            )
            destination = sqlite3.connect(temporary, timeout=self.timeout)
            deadline = time.monotonic() + self.timeout

            def progress(_status: int, _remaining: int, _total: int) -> None:
                if time.monotonic() > deadline:
                    raise BackupError("Database backup timed out; no snapshot was published.")

            source.backup(destination, pages=256, progress=progress, sleep=0.05)
            if destination.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise BackupError("The new database backup failed its integrity check.")
            destination.close()
            destination = None
            source.close()
            source = None
            with temporary.open("r+b") as handle:
                os.fsync(handle.fileno())
            os.replace(temporary, target)
            temporary = None
            regular = [path for path in self._backups() if "__pre-migration__" not in path.name]
            for obsolete in regular[self.keep :]:
                try:
                    obsolete.unlink()
                except OSError:
                    # A locked old snapshot must not invalidate a verified new one.
                    continue
            return target
        except (OSError, sqlite3.Error) as exc:
            raise BackupError(f"Cannot back up the local database: {exc}") from exc
        finally:
            if destination is not None:
                destination.close()
            if source is not None:
                source.close()
            if temporary is not None:
                temporary.unlink(missing_ok=True)

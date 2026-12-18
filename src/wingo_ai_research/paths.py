"""Writable application paths, independent of the executable location."""

import os
import shutil
import sys
import uuid
from pathlib import Path


def default_database_path() -> Path:
    """Keep user data outside the installation/PyInstaller extraction directory."""
    local_app_data = os.environ.get("LOCALAPPDATA")
    root = Path(local_app_data) if local_app_data else Path.home() / ".local" / "share"
    preferred = root / "WinGo AI Research" / "history.sqlite3"
    if preferred.is_file():
        return preferred
    if os.name == "nt" and local_app_data:
        # Microsoft Store Python redirects writes into its package LocalCache.
        # A frozen Win32 executable must reuse that existing history, rather
        # than silently opening an empty database in native LocalAppData.
        legacy = sorted(
            (root / "Packages").glob(
                "PythonSoftwareFoundation.Python.*/LocalCache/Local/"
                "WinGo AI Research/history.sqlite3"
            )
        )
        legacy = [path for path in legacy if path.is_file()]
        if len(legacy) == 1:
            return legacy[0]
        if len(legacy) > 1:
            raise ValueError(
                "Multiple existing Microsoft Store Python databases were found. "
                "Choose one explicitly with gui --db PATH to avoid splitting history."
            )
    return preferred


def bundled_root() -> Path:
    """Where the read-only files shipped with the app live: the package or the source tree."""
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parents[2]


def _extension_files(root: Path) -> dict[Path, bytes]:
    return {
        path.relative_to(root): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and "tests" not in path.relative_to(root).parts
    }


def install_chrome_extension(data_folder: Path) -> Path:
    """Copy the bundled Chrome extension where Chrome's "Load unpacked" can reach it.

    An identical copy is left alone, so Chrome keeps it loaded. A different one,
    left by another app version, is replaced as a whole.
    """
    bundled = _extension_files(bundled_root() / "chrome_extension")
    if not bundled:
        raise FileNotFoundError("The Chrome extension is missing from this installation.")
    target = Path(data_folder) / "chrome_extension"
    if target.is_dir() and _extension_files(target) == bundled:
        return target
    staging = target.with_name(f".chrome_extension.{uuid.uuid4().hex}.partial")
    for relative, content in bundled.items():
        (staging / relative).parent.mkdir(parents=True, exist_ok=True)
        (staging / relative).write_bytes(content)
    if target.exists():
        shutil.rmtree(target)
    staging.rename(target)
    return target

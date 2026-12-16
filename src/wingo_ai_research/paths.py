"""Writable application paths, independent of the executable location."""

import os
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

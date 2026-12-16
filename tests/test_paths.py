import os

import pytest

from wingo_ai_research.paths import default_database_path


def test_default_path_lookup_does_not_create_directories(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    path = default_database_path()
    assert path == tmp_path / "WinGo AI Research" / "history.sqlite3"
    assert not path.parent.exists()


@pytest.mark.skipif(
    os.name != "nt", reason="Microsoft Store path compatibility is Windows-specific"
)
def test_existing_store_history_is_reused_by_frozen_app(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    legacy = (
        tmp_path
        / "Packages"
        / "PythonSoftwareFoundation.Python.3.13_test"
        / "LocalCache"
        / "Local"
        / "WinGo AI Research"
        / "history.sqlite3"
    )
    legacy.parent.mkdir(parents=True)
    legacy.touch()
    assert default_database_path() == legacy
    native = tmp_path / "WinGo AI Research" / "history.sqlite3"
    native.parent.mkdir()
    native.touch()
    assert default_database_path() == native


@pytest.mark.skipif(
    os.name != "nt", reason="Microsoft Store path compatibility is Windows-specific"
)
def test_multiple_legacy_databases_require_explicit_choice(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    for version in ("3.12", "3.13"):
        path = (
            tmp_path
            / "Packages"
            / f"PythonSoftwareFoundation.Python.{version}_test"
            / "LocalCache"
            / "Local"
            / "WinGo AI Research"
            / "history.sqlite3"
        )
        path.parent.mkdir(parents=True)
        path.touch()
    with pytest.raises(ValueError, match="Multiple"):
        default_database_path()

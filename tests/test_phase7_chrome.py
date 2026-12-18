"""Phase 7A: the bundled Chrome extension is easy to install from the desktop app."""

import json
from pathlib import Path

from wingo_ai_research.paths import bundled_root, install_chrome_extension
from wingo_ai_research.ui.main_window import MainWindow


def test_extension_is_copied_without_tests_and_kept_current(tmp_path):
    source = bundled_root() / "chrome_extension"
    target = install_chrome_extension(tmp_path / "data")
    assert target == tmp_path / "data" / "chrome_extension"
    manifest = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
    assert manifest == json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    assert not (target / "tests").exists()
    expected = {
        path.relative_to(source)
        for path in source.rglob("*")
        if path.is_file() and "tests" not in path.relative_to(source).parts
    }
    assert {path.relative_to(target) for path in target.rglob("*") if path.is_file()} == expected

    # A changed or outdated copy is replaced; an identical one is left alone.
    (target / "popup.js").write_text("// old", encoding="utf-8")
    (target / "stale.js").write_text("// removed file", encoding="utf-8")
    install_chrome_extension(tmp_path / "data")
    assert (target / "popup.js").read_bytes() == (source / "popup.js").read_bytes()
    assert not (target / "stale.js").exists()
    stamp = (target / "manifest.json").stat().st_mtime_ns
    install_chrome_extension(tmp_path / "data")
    assert (target / "manifest.json").stat().st_mtime_ns == stamp


def test_desktop_button_installs_and_opens_the_extension_folder(qtbot, tmp_path, monkeypatch):
    from wingo_ai_research.ui import main_window

    opened = []
    monkeypatch.setattr(
        main_window.QDesktopServices, "openUrl", lambda url: opened.append(url) or True
    )
    window = MainWindow(tmp_path / "history.sqlite3")
    qtbot.addWidget(window)
    qtbot.waitUntil(lambda: not window._busy, timeout=30_000)
    window.extension_button.click()
    folder = tmp_path / "chrome_extension"
    assert (folder / "manifest.json").is_file()
    assert Path(opened[0].toLocalFile()) == folder
    assert str(folder) in window.extension_folder.text()

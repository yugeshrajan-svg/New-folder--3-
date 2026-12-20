"""Recorded visible DOM through Chrome worker, HTTP ingestion, and dashboard refresh."""

import json
import os
import subprocess
from pathlib import Path

import pytest

from wingo_ai_research.ui.main_window import MainWindow

ROOT = Path(__file__).resolve().parents[1]
NODE = ROOT / "local-simulation/tools/node.exe"
CHROME = Path("C:/Program Files/Google/Chrome/Application/chrome.exe")


@pytest.mark.skipif(not CHROME.is_file() or not NODE.is_file(), reason="Local Chrome/Node required")
@pytest.mark.parametrize("slow_response", [False, True], ids=["normal", "past-old-deadline"])
def test_recorded_visible_rows_reach_worker_receiver_and_dashboard(
    qtbot, tmp_path, caplog, slow_response
):
    fixture = json.loads((ROOT / "tests/fixtures/visible-history-v071.json").read_text())
    page = "https://example.test/controlled-history"
    window = MainWindow(tmp_path / "controlled.sqlite3")
    qtbot.addWidget(window)
    qtbot.waitUntil(lambda: not window._busy, timeout=30_000)
    window.authorized_url.setText(page)
    window.collection_game.setText("controlled-game")
    window.collection_source.setText("recorded-visible-fixture")
    window.collection_port.setText("0")
    window.permission.setChecked(True)
    window.start_collection()
    qtbot.waitUntil(lambda: not window._busy, timeout=30_000)
    window.show_dashboard()
    bridge = window._bridge
    if slow_response:
        # Reproduce real responses beyond the old 5s deadline, including a
        # durable commit whose acknowledgement reaches Chrome later.
        import time

        original_status = bridge._status_provider
        original_receive = bridge._on_envelope
        probes = []

        def delayed_status():
            if not probes:
                probes.append(True)
                time.sleep(5.2)
            return original_status()

        def delayed_receive(*args):
            result = original_receive(*args)
            time.sleep(5.2)
            return result

        bridge._status_provider = delayed_status
        bridge._on_envelope = delayed_receive
    try:
        config = {
            "endpoint": bridge.address,
            "token": bridge.token,
            "page": page,
            "layout": fixture["layout"],
            "temp": str(tmp_path),
            "chrome": str(CHROME),
        }
        with caplog.at_level("INFO", logger="wingo_ai_research.collection"):
            result = subprocess.run(
                [
                    str(NODE),
                    str(ROOT / "chrome_extension/tests/fixtures/browser-worker-upload.cjs"),
                ],
                input=json.dumps(config),
                capture_output=True,
                text=True,
                timeout=90,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        assert result.returncode == 0, result.stderr
        actual = json.loads(result.stdout)
        assert actual["rows"] == fixture["rows"]
        assert [row["inserted"] for row in actual["deliveries"]] == [9, 1]
        assert actual["outbox_empty"]
        assert bridge.status["batches"] == 2 and bridge.status["rows_received"] == 10
        assert bridge.status["collection_requests"] == 2  # No timeout/replay storm.
        assert bridge.status["collection_state"] == "recent"
        assert window.repository.count_records() == 10
        latest = max((row["period_id"] for row in fixture["rows"]), key=int)
        qtbot.waitUntil(
            lambda: (
                window.dashboard.count.text() == "Stored records  10"
                and window.dashboard.history.rowCount() == 10
                and window.dashboard.history.item(0, 0).text() == latest
            ),
            timeout=30_000,
        )
        assert "Collection acknowledged" in caplog.text
        assert bridge.token not in caplog.text
    finally:
        window.stop_collection()
        qtbot.waitUntil(lambda: not window._busy and window._floating_job is None, timeout=30_000)

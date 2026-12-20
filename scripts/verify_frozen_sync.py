"""Verify a Windows package with isolated simulator data and read-only source snapshots."""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import sqlite3
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path

from PySide6.QtCore import QSettings


def request(port, token, path, payload=None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        connection.request(
            "GET" if payload is None else "POST",
            path,
            body=None if payload is None else json.dumps(payload),
            headers={
                "Origin": "chrome-extension://" + "a" * 32,
                "Authorization": "Bearer " + token,
                "Content-Type": "application/json",
            },
        )
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--recorded-snapshots", type=Path)
    parser.add_argument("--expected-version", default="0.7.1")
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    base = output / "LOCAL-SIMULATION.sqlite3"
    simulation = base.with_name("LOCAL-SIMULATION.simulation.sqlite3")
    token_path = simulation.with_suffix(".pairing")
    settings = QSettings("WinGo AI Research", "WinGo AI Research")
    settings_before = {key: settings.value(key) for key in settings.allKeys()}
    process = None
    environment = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

    def launch():
        nonlocal process
        process = subprocess.Popen(
            [str(args.executable.resolve()), "gui", "--db", str(base), "--start-simulator"],
            env=environment,
            creationflags=flags,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError(f"Packaged simulator exited: {process.returncode}")
            if token_path.is_file():
                token = token_path.read_text().strip()
                for port in range(8765, 8769):
                    try:
                        code, health = request(port, token, "/health", {"version": 1})
                        if (
                            code == 200
                            and health.get("demo")
                            and health.get("database_count", 0) >= 8
                        ):
                            return port, token, health
                    except (OSError, ValueError, http.client.HTTPException):
                        pass
            time.sleep(0.2)
        raise TimeoutError("Packaged simulator did not become ready")

    def stop():
        if process is not None and process.poll() is None:
            process.terminate()  # Deliberate crash recovery test, synthetic workspace only.
            process.wait(timeout=15)

    try:
        port, token, initial = launch()
        assert initial["batches"] == 0 and initial["collection_state"] == "waiting"
        code, displayed = request(port, token, "/phase5a-demo-history")
        assert code == 200 and displayed["rows"]
        fields = ("period_id", "number", "colour", "size", "completed", "game_id")
        payload = {
            "version": 1,
            "source_url": f"http://127.0.0.1:{port}/phase5a-demo.html",
            "game_id": initial["game_id"],
            "source_id": initial["source_id"],
            "batch_id": "installed-package-simulator-verification",
            "collected_at": datetime.now(UTC).isoformat(),
            "rows": [dict(zip(fields, row, strict=True)) for row in displayed["rows"]],
        }
        code, acknowledgement = request(port, token, "/collect", payload)
        assert code == 200 and acknowledgement["ok"]
        code, collected = request(port, token, "/health", {"version": 1})
        assert code == 200 and collected["batches"] == 1
        assert collected["collection_state"] == "recent" and collected["last_batch_at"]
        assert collected["database_count"] >= initial["database_count"]
        assert collected["missing_periods"] == 0
        stop()
        disconnected = False
        try:
            request(port, token, "/health", {"version": 1})
        except (OSError, http.client.HTTPException):
            disconnected = True
        assert disconnected
        restarted_port, restarted_token, resumed = launch()
        assert (
            token == restarted_token
        )  # Durable simulator pairing survives a receiver process restart.
        payload["source_url"] = f"http://127.0.0.1:{restarted_port}/phase5a-demo.html"
        # Same endpoint preserves exact payload identity and exercises receiver replay receipts.
        assert restarted_port == port
        code, replay = request(restarted_port, token, "/collect", payload)
        assert code == 200 and replay["replayed"]
        assert resumed["database_count"] >= collected["database_count"]
        stop()
        with sqlite3.connect(simulation) as connection:
            assert connection.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        report = {
            "executable": str(args.executable.resolve()),
            "synthetic_workspace_only": str(output),
            "initial_records": initial["database_count"],
            "collection_counts": acknowledgement["counts"],
            "health_after_collection": collected,
            "receiver_disconnection_detected": disconnected,
            "receiver_process_restart_recovered": True,
            "simulator_pairing_preserved": True,
            "exact_batch_replay_confirmed": True,
        }
        if args.recorded_snapshots:
            for source_name, target in (
                ("history.sqlite3", output / "recorded-copy.sqlite3"),
                ("history.features.sqlite3", output / "recorded-copy.features.sqlite3"),
                ("history.training.sqlite3", output / "recorded-copy.training.sqlite3"),
            ):
                source = (args.recorded_snapshots / source_name).resolve()
                with sqlite3.connect(source.as_uri() + "?mode=ro", uri=True) as src:
                    with sqlite3.connect(target) as dst:
                        src.backup(dst)
            result = subprocess.run(
                [
                    str(args.executable.resolve()),
                    "diagnostics",
                    "--db",
                    str(output / "recorded-copy.sqlite3"),
                    "--output-dir",
                    str(output / "recorded-diagnostics"),
                ],
                env=environment,
                creationflags=flags,
                timeout=120,
                capture_output=True,
            )
            files = list((output / "recorded-diagnostics").glob("*/diagnostics.json"))
            assert len(files) == 1, f"Packaged diagnostics did not finish: {result.returncode}"
            recorded = json.loads(files[0].read_text())
            assert recorded["application"]["version"] == args.expected_version
            assert recorded["database"]["records"] == 1561
            assert recorded["database"]["missing_periods"] == 1717
            report["recorded_package_diagnostics"] = {
                "version": recorded["application"]["version"],
                "records": 1561,
                "known_missing_periods": 1717,
                "champion": recorded["champion"],
                "report": str(files[0]),
            }
        (output / "verification.json").write_text(json.dumps(report, indent=2))
        print(
            json.dumps(
                {key: value for key, value in report.items() if key != "health_after_collection"}
            )
        )
    finally:
        stop()
        # Remove only settings created for these two new isolated workspace paths.
        for path in (base, simulation):
            prefix = "research-session/" + hashlib.sha256(str(path).encode()).hexdigest() + "/"
            for key in settings.allKeys():
                if key.startswith(prefix) and key not in settings_before:
                    settings.remove(key)
        settings.sync()
        assert all(settings.value(key) == value for key, value in settings_before.items())


if __name__ == "__main__":
    main()

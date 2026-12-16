"""Exercise the actual packaged entry point using only temporary local data."""

import argparse
import csv
import json
import os
import sqlite3
import subprocess
import tempfile
import time
from pathlib import Path


def _record_count(path: Path) -> int | None:
    if not path.is_file():
        return None
    connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=1)
    try:
        return connection.execute("SELECT COUNT(*) FROM results").fetchone()[0]
    except sqlite3.OperationalError:
        return None
    finally:
        connection.close()


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "executable",
        nargs="?",
        type=Path,
        default=root / "dist" / "phase2" / "WinGoAIResearch" / "WinGoAIResearch.exe",
    )
    executable = parser.parse_args().executable.resolve()
    if not executable.is_file():
        raise SystemExit(f"Build the executable first: {executable}")
    environment = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    creation_flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    sample = root / "examples" / "history_sample.csv"
    with tempfile.TemporaryDirectory(prefix="wingo-frozen-") as temp:
        database = Path(temp) / "import.sqlite3"
        completed = subprocess.run(
            [str(executable), "import-csv", str(sample), "--db", str(database)],
            env=environment,
            capture_output=True,
            timeout=30,
            creationflags=creation_flags,
        )
        if completed.returncode != 0 or _record_count(database) != 3:
            raise RuntimeError(f"Frozen CSV import failed: exit {completed.returncode}")
        # Named timezones must also resolve from the packaged tzdata resources.
        completed = subprocess.run(
            [str(executable), "validate-csv", str(sample), "--timezone", "Asia/Kolkata"],
            env=environment,
            capture_output=True,
            timeout=30,
            creationflags=creation_flags,
        )
        if completed.returncode != 0:
            raise RuntimeError("Frozen named timezone validation failed")
        json_source = Path(temp) / "history.json"
        json_source.write_text(
            json.dumps([{"period": "7", "number": 7, "colour": "green", "size": "big"}]),
            encoding="utf-8",
        )
        for arguments in (
            ["import-data", str(json_source), "--db", str(database)],
            ["export-csv", str(Path(temp) / "export.csv"), "--db", str(database)],
            ["backup", "--db", str(database)],
        ):
            result = subprocess.run(
                [str(executable), *arguments],
                env=environment,
                capture_output=True,
                timeout=30,
                creationflags=creation_flags,
            )
            if result.returncode:
                raise RuntimeError(f"Frozen Phase 2 command failed: {arguments[0]}")
        with (Path(temp) / "export.csv").open(encoding="utf-8", newline="") as handle:
            exported = list(csv.DictReader(handle))
        if len(exported) != 4 or not any(r["timestamp_kind"] == "collection" for r in exported):
            raise RuntimeError("Frozen JSON/export metadata check failed")
        extension = executable.parent / "_internal" / "chrome_extension" / "manifest.json"
        if not extension.is_file():
            raise RuntimeError("Packaged Chrome extension is missing")
        research_source = Path(temp) / "research.csv"
        with research_source.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["period", "number", "colour", "size"])
            for period in range(60):
                number = period % 10
                colour = (
                    "red+violet"
                    if number == 0
                    else "green+violet"
                    if number == 5
                    else "red"
                    if number % 2 == 0
                    else "green"
                )
                writer.writerow(
                    [str(1000 + period), number, colour, "small" if number < 5 else "big"]
                )
        research_db = Path(temp) / "research.sqlite3"
        research_output = Path(temp) / "reports"
        result = subprocess.run(
            [
                str(executable),
                "research-csv",
                str(research_source),
                "--db",
                str(research_db),
                "--order",
                "period",
                "--output-dir",
                str(research_output),
            ],
            env=environment,
            capture_output=True,
            timeout=45,
            creationflags=creation_flags,
        )
        reports = list(research_output.glob("run_*/report.json"))
        if result.returncode or len(reports) != 1:
            raise RuntimeError("Frozen research workflow failed")
        research_report = json.loads(reports[0].read_text(encoding="utf-8"))
        if research_report["actual_database_records"] != 60:
            raise RuntimeError("Frozen research count is incorrect")
        if research_report["random_baseline"]["stored_predictions"] != 165:
            raise RuntimeError("Frozen prediction ledger count is incorrect")
        if not all(
            test["status"] == "performed"
            for test in research_report["statistics"]["randomness_tests"]["tests"]
        ):
            raise RuntimeError("Frozen statistical tests unavailable; verify SciPy/NumPy packaging")
        gui_database = Path(temp) / "gui.sqlite3"
        process = subprocess.Popen(
            [str(executable), "gui", "--db", str(gui_database)],
            env=environment,
            creationflags=creation_flags,
        )
        try:
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError(f"Frozen GUI exited during startup: {process.returncode}")
                if _record_count(gui_database) == 0:
                    print(
                        "PASS: frozen CSV/JSON import, export, backup, "
                        "timezone, extension, statistical research, prediction ledger, GUI startup"
                    )
                    return 0
                time.sleep(0.1)
            raise RuntimeError("Frozen GUI did not initialize its database within 20 seconds")
        finally:
            process.terminate()
            process.wait(timeout=10)


if __name__ == "__main__":
    raise SystemExit(main())

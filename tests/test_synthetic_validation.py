import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_random_data_validation_script(tmp_path):
    output = tmp_path / "validation.json"
    completed = subprocess.run(
        [
            *(sys.executable, str(ROOT / "scripts" / "validate_random_data.py")),
            *("--noise-histories", "12", "--planted-histories", "4", "--import-histories", "3"),
            *("--reorderings", "59", "--workers", "2", "--output", str(output)),
        ],
        capture_output=True,
        text=True,
        timeout=120,
        cwd=tmp_path,
    )
    assert completed.returncode == 0, completed.stderr
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["passed"] is True
    assert report["features_per_record"] == 618
    assert report["random_import_order"] == {
        "histories": 3,
        "same_as_full_calculation": 3,
        "unchanged_by_future_results": 3,
    }
    # Testing pairs one at a time would raise dozens of false alarms on pure noise.
    assert report["noise"]["unadjusted_false_alarms_per_history"] > 20

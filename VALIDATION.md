# Phase 1 and Phase 2 validation

## Phase 2

Validated on Windows 11 x64, Python 3.13.14, 2026-12-16. Package version: 0.2.0. Phase 1's original 121 tests are retained and pass.

| Check | Result |
| --- | --- |
| `python -m pytest -q` | **257 passed**, 11.31 seconds. |
| `node --test chrome_extension\tests\*.test.js` | **14 passed**. Includes all shipped JS syntax checks, extension worker/popup authorization, scope, retries, Stop, extraction, and manifest restrictions. |
| `python -m ruff check .` | Passed. |
| `python -m ruff format --check .` | 38 files formatted. |
| `python -m pip check` | No broken requirements. |
| Phase 2 PyInstaller build | Passed; separate directory preserves the Phase 1 executable. |
| `python scripts/check_frozen.py` | Passed: actual frozen CSV/JSON import, export metadata, backup, named timezone, bundled extension, GUI/database startup. |
| Frozen default database check | Passed: packaged app exported the same 123 existing records using its default path, including collection-time/source provenance. Temporary export removed automatically. |

Added coverage includes non-destructive schema migration and verified backup, metadata roundtrips, repeated collection-time deduplication, durable conflict audits, malformed JSON/HTML, optional OCR timeout/output limits, manual screenshot review, backup retention/failures, atomic CSV replacement, database overwrite protection, live temporary loopback HTTP requests, paired desktop collection, Stop/inflight lifecycle, and Microsoft Store database path compatibility.

The supplied file `C:\Users\acer\Downloads\wingo_history.csv` contains 123 valid rows. It was imported into:

```text
C:\Users\acer\AppData\Local\Packages\PythonSoftwareFoundation.Python.3.13_qbz5n2kfra8p0\LocalCache\Local\WinGo AI Research\history.sqlite3
```

Result: **123 inserted, 0 duplicate rejections, 0 conflicts**, 35 missing interior numeric positions, first period `20261216100050916`, latest stored period `20261216100051073`. Source event times are unavailable, so all 123 are labeled `timestamp_kind=collection`, with separate collection timestamps and `data_source=wingo_history.csv`. Source result fields were checked against every stored record. A local backup was verified with `PRAGMA integrity_check` and its record count. See [dataset-import-report.json](docs/dataset-import-report.json) for paths, source hash, counters, and backup evidence.

Build: `dist/phase2/WinGoAIResearch/WinGoAIResearch.exe`. The original `dist/WinGoAIResearch` Phase 1 distribution remains present. The new executable includes the unpacked extension under `_internal/chrome_extension`; its installation instructions are in [chrome_extension/README.md](chrome_extension/README.md).

Desktop layout was rendered and inspected using a temporary copy of the supplied data: [workspace preview](docs/phase2-desktop.png), [collection preview](docs/phase2-collection.png). Session counters correctly start at zero for a new application session; persistent counters retain the imported total. These preview capture times belong to the temporary demonstration database.

No live website or Chrome profile was accessed, and no website URL was supplied for a live integration test. Chrome behavior was verified with mocked extension APIs and a real loopback HTTP server; site-specific visible-table compatibility still needs testing on the user's permitted page. Tesseract is not installed on this machine or bundled: engine invocation/failure handling was tested with mocks, and manual screenshot review was tested with an actual image. Visible-window behavior on a separate clean Windows machine remains untested. No modeling functionality is claimed.

## Original Phase 1 results

Validated on **Windows 11 x64**, Python **3.13.14**, on 2026-12-16.

| Check | Result |
| --- | --- |
| `python -m pytest -q` | **121 passed**, 4.47 seconds; includes offscreen Qt integration tests. |
| `python -m ruff check .` | Passed. |
| `python -m ruff format --check .` | Passed after formatting. |
| `python -m pip check` | No broken requirements. |
| `python -m PyInstaller --noconfirm WinGoAIResearch.spec` | Built the Windows directory distribution successfully. |
| `python scripts/check_frozen.py` | Passed: real frozen executable CSV import, named timezone resolution, and GUI/database initialization. |

The full suite covers canonical field validation, UTC normalization, DST folds/gaps, malformed and oversized CSV input, duplicate header aliases, leading-zero and very long period IDs, compact missing ranges, duplicate/conflict handling, schema/corruption protection, concurrent initialization, atomic transaction rollback, CLI commands, and the desktop preview/import/dashboard flow. A GUI regression check confirms that a committed import is still reported as saved if its subsequent refresh fails.

The synthetic sample imported into an empty temporary database yielded **3 inserted records, 1 duplicate skipped, 0 conflicts, and 1 potential missing period**. All automated checks used temporary databases. The packaged startup process was terminated by its smoke-test helper after successful initialization. No production history was imported or altered.

The storage agent additionally ran 120 concurrent initializations across 20 temporary databases successfully. A rendered desktop view was inspected with synthetic data; see [phase1-desktop.png](docs/phase1-desktop.png).

Key installed versions: PySide6 6.12.1, PyInstaller 6.22.3, pytest 9.2.0, pytest-qt 4.5.0, Ruff 0.17.7, NumPy 2.5.5, Pandas 3.1.2, Scikit-learn 1.10.0, XGBoost 3.4.1. The exact environment is recorded in [requirements-lock.txt](requirements-lock.txt). Modeling dependencies were installed, but no model-training or prediction behavior is claimed for Phase 1.

The executable is `dist/WinGoAIResearch/WinGoAIResearch.exe`; its accompanying `_internal` directory is required. Frozen startup was tested on this development machine using Qt's offscreen platform. Visible-window behavior on a separate clean Windows installation remains untested. PyInstaller's warning report contains platform-conditional standard-library imports and a `collections.abc` module-graph warning; the exercised frozen paths, including code that imports `collections.abc`, ran successfully.

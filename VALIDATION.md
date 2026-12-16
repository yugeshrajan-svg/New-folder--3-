# Phase 1 and Phase 2 validation

## Phase 2 research completion — version 0.2.1

Completed on Windows 11 x64, Python 3.13.14, 2026-12-16. **Phase 2 is complete; Phase 3 has not started.** Existing Phase 1/2 interfaces and their tests remain intact.

| Check | Actual result |
| --- | --- |
| `python -m pytest -q` | **359 passed**, 28.35 seconds. |
| `node --test chrome_extension\tests\*.test.js` | **14 passed**. |
| Ruff lint / format | Passed; 52 Python files formatted. |
| `python -m pip check` | No broken requirements. |
| Windows PyInstaller build | Passed with NumPy/SciPy statistical runtime included. |
| `python scripts/check_frozen.py` | Passed: CSV/JSON, export, backup, timezone, extension, full statistical research, prediction ledger, and GUI startup. |

The expanded frozen test uses a separate temporary 60-row synthetic dataset: all three statistical tests actually execute, 55 eligible targets produce 165 saved random-reference predictions, and reports/features are written. It does not touch production history. PyInstaller emitted a hidden-import warning for `scipy.special._cdflib`, which is absent in this installed SciPy version; the tested chi-square, exact binomial, and exact runs paths all completed successfully in the frozen executable.

The source temporarily disappeared from Downloads during this task. After the user re-downloaded it, it was copied with native PowerShell into [data/wingo_history.csv](data/wingo_history.csv). The Downloads original, project copy, and preserved backup have identical SHA-256 **`ef3d983b7f12cf8374b4416341ca20bf720bd8944f1d04be9c819ed152f299b4`** and size **4,039 bytes**. The original was not deleted or rewritten. Paths and checksum are recorded in [data/source_manifest.json](data/source_manifest.json).

Validation found 123 valid rows, no malformed period IDs/numbers, no in-file duplicate or conflicting rows, and no colour/size mismatch under the declared `standard-0-9` profile. Comparison to SQLite found all 123 results identical. This completion import inserted **0 new rows**, rejected **123 existing rows as duplicates**, and preserved the actual database count **123**. This is separate from the initial import's 123 insertions recorded below.

The database remains at the Store-Python path documented below. It has 35 missing interior numeric periods in four ranges, yielding five segments of lengths **20, 30, 23, 11, 39**. Only **118 observed consecutive pairs** contribute to transitions. No missing rounds are synthesized or joined across a gap. Event timestamps remain unavailable, and period order is explicitly marked as an unverified chronology proxy.

Analysis results: number counts 0–9 are **12, 11, 11, 13, 11, 13, 19, 6, 18, 9**; most frequent 6 (19), least frequent 7 (6). Labels: Red 59, Green 39, Red+Violet 12, Green+Violet 13. Size: Big 65, Small 58. Longest exact colour streak is Red 5; longest size streak is Big 7. Colour ABAB=8, AABB=4, AAAA=2 in 108 overlapping four-round windows.

Number-uniformity chi-square p=0.2824556006 (Holm-adjusted 0.8473668019), fair-size exact binomial p=0.5886880631 (adjusted 1), gap-aware conditional runs p=0.7776812331 (adjusted 1). None reject their limited specified nulls at 0.05. This does not prove randomness, fairness, or future predictability; the sample is small and incomplete, and the null distributions are research assumptions.

Feature preparation creates **98 rows and 38 predictors** after excluding 25 segment warm-up rows. Features contain strictly past lag/rolling information; labels and period/time metadata are exported separately. There are **78 ordered one-step folds** with minimum 20 training rows. Tests verify that future target changes cannot alter earlier predictors/reference guesses and that no lag/window crosses a gap. No estimator, transformer, calibration, or learned ensemble is fitted in Phase 2.

Actual uniform-label baselines (seed 1729) are saved as run `1cde0865-9de6-435d-ac76-d080a6ac3926`: Number **8/98** correct, Colour **21/98**, Size **49/98**. The ledger contains **294 predictions: 78 correct and 216 incorrect**. Labels, context periods, actual outcomes, seed, chronology basis, and source fingerprint are persisted. These observed reference fractions are not trained-model accuracy or verified future probabilities.

See [FINAL_REPORT.md](reports/phase2/FINAL_REPORT.md), its [full JSON](reports/phase2/run_1cde0865-9de6-435d-ac76-d080a6ac3926/report.json), and the [analysis UI preview](docs/phase2-research.png). The report folder contains predictors, targets, ordered history, transition counts/proportions, and all random-reference outcomes. No live website or Chrome profile was accessed; the earlier OCR/Chrome and clean-machine limitations below still apply. Source website rules and true event chronology remain unverified; these are documented data limitations, not fabricated values.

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

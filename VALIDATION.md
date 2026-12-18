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

## Phase 3 Section 1: pattern analysis (2026-12-16)

Checked on macOS with Python 3.13 in a clean environment. **Not yet checked on Windows, and the packaged `.exe` has not been rebuilt.**

- 440 Python tests passed and 2 Windows-only tests were skipped. 83 of the passing tests are new; no existing test was changed. 14 JavaScript tests passed. Ruff lint and format checks passed.
- `analyze-db` run with the previous and the new code on the same records gave identical statistics, random-reference results, and features, targets, transitions and ordered-history CSV files.
- The database file is byte-for-byte unchanged by a pattern analysis (automated test).
- False alarms: 300 simulated random histories with this dataset's gap layout (54 tests each, 1,999 reorderings) raised any flag in 2% of cases, against a 5% target. Planted alternation and a planted shift were both flagged.
- Speed: about 1 second for 123 records, 19 seconds for 20,000 and 41 seconds for 100,000.

Result on the 123 stored records: 54 patterns tested, 0 unusual after adjustment. Only windows of 5, 10 and 20 are free of missing periods. 50 and 100 span 4 and 16 missing periods; 500 is incomplete with 123 records.

Remaining limits: period order is still an unverified stand-in for event order, and 123 records can only reveal strong patterns. The Phase 2 report and its notice still say that Phase 3 has not started, because existing tests fix that wording.

## Phase 3B: automatic features and statistical checks (2026-12-16)

Checked on macOS with Python 3.13. **Not yet checked on Windows, and the packaged `.exe` has not been rebuilt.**

- 534 Python tests passed and 2 Windows-only tests were skipped. 94 of the passing tests are new; no existing test was changed. 14 JavaScript tests passed. Ruff lint and format checks passed.
- `analyze-db` run with the original Phase 2 code and the new code on the same records gave identical statistics, predictions and CSV files, apart from the random run ID.
- Feature values match a separate, literal reference calculation in the tests. Changing a result never changes its own row or any earlier row.
- Six deliberate faults were planted in a copy of the code: three ways of reading the result being described, joining separated runs, skipping the correction for many pairs, and dropping red from red+violet. The tests caught all six.
- `scripts/check_frozen.py` now also runs `feature-research`. It passed against the source code through a stand-in launcher, not against a packaged build.

Random-data validation, saved in [docs/phase3b-validation.json](docs/phase3b-validation.json), uses synthetic histories with the same unbroken runs as the stored records (20, 30, 23, 11 and 39):

| Check | Result |
| --- | --- |
| Pure-noise histories with any feature flagged | 15 of 400 (3.8%; the limit is 5%) |
| Links that look unusual per noise history without the correction | 142 on average |
| Planted: Big/Small alternates 80% of the time | found in 82 of 100 |
| Planted: number repeats the last result 40% of the time | found in 75 of 100 |
| Planted: number repeats the result 3 rounds back 50% of the time | found in 64 of 100 |
| Records imported in random order, with duplicates, match a full calculation | 50 of 50 |

Result on the 123 stored records: 618 features per record; 2,639 feature and outcome pairs tested on 73 rows, 0 unusual. All 12 standard tests were consistent with chance, and every share was inside its interval.

Speed of the automatic refresh: 0.01 seconds for 123 records. On synthetic histories of 20,000 and 100,000 records, the first calculation took 1.1 and 5.3 seconds and adding one record took 0.1 and 0.5 seconds. The check against chance takes about 5 seconds on 123 records.

Remaining limits: period order is still an unverified stand-in for event order. 123 records can only reveal strong effects, and there are more features than rows in every training set. Importing files under different names starts a new run at each change of name, because the app does not assume they come from the same game.

## Phase 3C: error analysis and self-learning (2026-12-16)

Essential checks only, on macOS with Python 3.13. **Comprehensive testing, the Windows build and security verification are deferred to Phase 7, as requested. `scripts/check_frozen.py` does not cover the new commands yet.**

- 567 Python tests passed and 2 Windows-only tests were skipped. 33 of the passing tests are new; no existing test was changed. 14 JavaScript tests passed. Ruff lint and format checks passed.
- Tests confirm that changing later results never changes an earlier prediction, that nothing crosses a missing period, that stored predictions and results cannot be changed or deleted, that an interrupted training continues, and that a damaged model is rolled back.
- A backup of the database contained all 300 evaluations.

Simulation on synthetic histories of 600 rounds, with four training cycles each (after 200, 320, 440 and 600 rounds):

| History | Histories where any model was promoted |
| --- | --- |
| Purely random | 0 of 300 (the design limit is 5%) |
| Planted: 30% of rounds follow the last number by a fixed rule | 60 of 60 |
| Planted: 15% of rounds follow it | 3 of 60 |

Result on a copy of the 123 stored records: trained on 63 rounds, tested on 50, 300 predictions from 6 models. The challenger (Big/Small pattern) fitted the results 0.91 times as well as equal chances, where 40 times is required, so equal chances stays champion. No model beat it, and the number of misses was within what chance alone gives for every model.

Speed: about 0.5 seconds for the stored records, and 2.4 seconds on 20,000 synthetic records with 1,000 test rounds.

Remaining limits: weak patterns need far more records, as the 15% row shows. The next automatic training needs 100 more evaluable rounds. Period order is still an unverified stand-in for event order. The database triggers protect against changes made through SQLite, not against someone replacing the file or removing the triggers.

## Phase 3D: advanced models and background training (2026-12-16)

Essential checks only, on macOS with Python 3.13. **Comprehensive testing, the Windows build and security scanning are deferred to Phase 7, as requested.**

- 626 Python tests passed and 2 Windows-only tests were skipped. 59 of the passing tests are new; no existing test was changed. 14 JavaScript tests passed. Ruff lint and format checks passed.
- With only the base packages on Python 3.11, the 3C and 3D tests passed too; the 19 that need a modelling package were skipped.
- Tests confirm that later results never change an earlier prediction, that feature selection sees training rows only, that colour and Big/Small always follow from the number probabilities, that models wait for their minimum data, and that a stopped, crashed or killed training recovers.
- The saved forests and gradient boosting give scikit-learn's own probabilities. The GRU and LSTM match PyTorch's outputs and gradients to about 1e-16.
- The chance levels were confirmed by counting over all ten numbers.

Simulations with the advanced models active:

| History | Result |
| --- | --- |
| Purely random, 4,000 rounds, 3 cycles each | 0 of 60 promoted any model |
| Planted rule on two earlier results, 6,000 rounds, 1 cycle | 12 of 12 promoted a model: Random Forest 10 times, CatBoost and Extra Trees once each |

The six older models alone also found the planted rule in 12 of 12 histories, with a weaker fit: log loss on later tuning rounds was about 2.24 instead of 2.22 (equal chances: 2.30).

Result on a copy of the 123 stored records: unchanged from Phase 3C. 98 rounds can be used for training, so all 13 advanced types wait for data. Equal chances stays champion and no model beat it.

Speed on 20,000 random rounds with all 19 types: about 30 seconds on Light and 90 seconds on Balanced. The window never paused for more than 0.16 seconds. The database grew by 14 MB.

Remaining limits: graphics card training is untested. The worker process has not run on Windows or from the executable, which does not contain the modelling packages. The minimum data sizes are project choices, not guarantees. Period order is still an unverified stand-in for event order.

## Phase 7: integration, compatibility and desktop packages, version 0.7.0 (2026-12-17)

Phases 7A–7E were built with essential checks only. Phase 7F then ran every test together on macOS 26.6 (Apple silicon). All data used was synthetic or simulated.

**Functional**

- Python 3.13.18, 3.12.16 and 3.11.18 each gave 700 passed and 2 skipped (Windows-only path tests). 8 of the 700 tests are new; no existing test was changed. The 20 extension tests passed (Node 26). Ruff lint and format checks passed.
- macOS APP: `scripts/build_release.py` built `WinGo AI Research.app` (266 MB; zip 112 MB with a matching SHA-256). `check_frozen.py` passed: import, export, backup, research, the 618 features, GUI start, all 19 model types available, and every library version known. The bundle's ad hoc signature verifies, and the app runs from the extracted zip.
- The packaged app's own training process trained all 19 model types (including XGBoost, LightGBM, CatBoost, GRU and LSTM) on 8,000 synthetic rounds in 11 seconds on Light.

**Security**

- Bandit found no high-severity issue. Its 15 medium findings are SQL built from fixed names or `?` placeholders, except for one: diagnostics failed on a table name containing a quote. That is fixed and covered by a test.
- pip-audit found no known vulnerability in the requirement ranges or in the 50 installed packages.
- 21 malformed or unauthorised requests to the local receiver were all rejected with the right status, and none was imported. They covered a missing, wrong or doubled token, a foreign Host (DNS rebinding), a web or foreign extension Origin, oversized, negative or chunked bodies, bad, duplicate-key, NaN or deeply nested JSON, a short body and an unauthorised page. 12 idle connections were capped at 8 and cleared after 3 seconds.
- The extension needs only `activeTab`, `scripting` and `storage` and may contact only 127.0.0.1. It has a strict CSP and no `eval`, `innerHTML` or remote URLs. Diagnostics and settings hold no token, and an address with credentials is stored without query and fragment. HawkScan could not run: no runtime or API key.

**Performance** (synthetic data)

| Operation | Time |
| --- | --- |
| Command-line import of 100,000 rounds, including backup and the 618 features | 55 s |
| Database status, 100,000 rounds | 0.06 s |
| Learning dashboard, 100,000 rounds | 2.1 s (2.8 s with the full integrity check) |
| Diagnostics export, 100,000 rounds | 2.8 s |
| Learning dashboard / diagnostics, 101,170 stored predictions | 4.2–4.4 s / 4.5 s |

**Found and fixed in 7F**

- A new layout test ran a full pattern analysis inside the test process. That left the process about 500 MB larger, so a later, unchanged test exceeded the Light memory limit (1,024 MB) and was stopped as "limited". The test now uses a smaller real report.
- The packaged app lacked the libraries' version information, so its diagnostics reported XGBoost, scikit-learn and others as unknown. The metadata is now bundled and checked.
- The frozen check read the model list from the console, which the windowed Windows EXE does not have. It now reads the diagnostics file.

Remaining limits: the Windows EXE has not been built or run, because PyInstaller cannot cross-compile; `.github/workflows/build-packages.yml` builds and checks it on Windows when started by hand. The packages are not code-signed or notarized. Loading the extension into a real Chrome window needs a user's click and was not automated; the extension, receiver and simulator tests cover its parts. Graphics card training remains untested.

# WinGo AI Research

A Windows desktop application for **local historical-data research**. Phase 2 adds multi-format imports, reviewed screenshots, read-only Chrome collection, source/collection timestamps, backups, historical statistics, gap-aware features, and persisted random-reference evaluation. The original Phase 1 interfaces and regression tests are retained.

Trained prediction models remain for Phase 3. Actual seeded random-reference outcomes are recorded for offline evaluation; they are not forecasts or claimed model performance. The application has no betting, payment, website-login automation, or security-bypass functionality. Storage, OCR, and analysis are local, without a paid API. Chrome reads displayed history only on an explicitly authorized page. Installing dependencies initially requires internet access or previously downloaded wheels.

## Phase 2 research completion

The re-downloaded CSV was copied byte-for-byte into [data/wingo_history.csv](data/wingo_history.csv), with a checksum-verified backup under `data/source_backups`. Its SHA-256 is `ef3d983b7f12cf8374b4416341ca20bf720bd8944f1d04be9c819ed152f299b4`. The Downloads original was not deleted or rewritten. [source_manifest.json](data/source_manifest.json) records all locations and the checksum.

All **123 rows** passed format, period ID, number 0–9, and explicit classification checks. The `standard-0-9` research profile uses Small=0–4, Big=5–9, even digits Red, odd digits Green, with 0 Red+Violet and 5 Green+Violet. This is a declared consistency profile, not independent verification of the source website's rules. Ordinary Phase 1/2 imports remain rule-independent. The original file has no duplicate rows or conflicting results. This repeated import rejected **123 records already in SQLite**, added **0**, and kept the actual database total at **123**.

The history has **35 missing interior periods across four gaps**, forming five observed contiguous segments. No missing outcomes are fabricated. The **Historical analysis** tab displays number/colour/size distributions, hot/cold counts, streaks, ABAB/AABB patterns, empirical transition proportions, and limited statistical checks. **Analyze & save random baseline** also exports features/targets separately and records every actual correct/incorrect seeded random-reference result.

For this dataset: 6 is most frequent (19), 7 least frequent (6); Big=65, Small=58. Marginal uniformity, fair-size binomial, and gap-aware conditional runs tests did not reject their specific nulls after Holm correction. This does not establish randomness, fairness, or prediction ability. Full counts, assumptions, p-values, transitions, and saved baseline outcomes are in the [final report](reports/phase2/FINAL_REPORT.md).

```powershell
.\.venv\Scripts\python.exe -m wingo_ai_research research-csv .\data\wingo_history.csv --order period --output-dir .\reports\phase2
.\.venv\Scripts\python.exe -m wingo_ai_research analyze-db --order period --output-dir .\reports\database
```

`research-csv` preserves exact source bytes before parsing its snapshot, checks the declared profile, imports valid rows, and analyzes the resulting database. Invalid or inconsistent classifications are reported and excluded, never silently relabeled. Conflicting stored results are preserved. If import succeeds but a later analysis fails, a separate `import_saved_analysis_incomplete.json` accurately records that history was saved.

Both commands default to `--order event`, requiring known, distinct event timestamps. **This CSV has none**, so `--order period` is an explicit, unverified chronology proxy. Capture times are never substituted for event times. Numeric aliases are rejected for sequential analysis; missing periods and source boundaries reset streaks, transitions, lag windows, and warm-up.

Preparation produces **98 eligible rows**, **38 predictor columns**, and **78 ordered one-step walk-forward folds** (minimum 20 training rows). The first five observed rows of each of five segments are warm-up exclusions. `features.csv` contains predictors only; `targets.csv` contains labels and ordering metadata. Lag and rolling values use only earlier completed records; no model, encoder, scaler, or calibration is fitted in Phase 2. Future model work must fit these inside each training fold. Earlier completed test outcomes may become past context for the next one-step test, but this does not permit a multi-step forecast to read unrevealed results.

The baseline uses fixed label spaces declared before evaluation and seed 1729. All **294 predictions** (98 periods × number/colour/size) are saved in `research_evaluation_runs` and `research_evaluation_predictions`, including actual labels and correctness flags. Observed results are Number=8/98, Colour=21/98, Size=49/98. These are reproducible random-reference fractions, not trained-model accuracy or verified future probabilities. Every run is append-only and bound to a validated source fingerprint. The core database schema remains version 2.

Each `reports/phase2/run_<UUID>` folder contains JSON/Markdown reports, ordered history, predictors, targets, transitions, and random-prediction CSVs. Unsupported transition rows have null proportions, not invented values. Transition proportions describe observed adjacent pairs only. [VALIDATION.md](VALIDATION.md) records the completed automated checks and remaining data limitations. **Phase 3 has not started.**

## Phase 2 collection guide

The first import added 123 records. The completion re-import described above added none and skipped 123 existing records. Latest stored period: **20261216100051073**. This file has no event times; records are labeled as collection-time-only rather than assigned invented event times.

Launch `dist\phase2\WinGoAIResearch\WinGoAIResearch.exe`, keeping its `_internal` folder beside it. The original Phase 1 build is retained under `dist\WinGoAIResearch`. The active database path appears in the workspace; see [VALIDATION.md](VALIDATION.md) for this machine's actual location.

- **Import Data** accepts CSV/TSV, JSON arrays or `{"results": [...]}`, complete saved HTML history tables, and PNG/JPEG/BMP screenshots. Four fields are required: period, number, colour, size. Shared validation rejects pending/incomplete results and malformed inputs. The original `parse_csv`, `validate-csv`, and `import-csv` remain strict five-field Phase 1 interfaces.
- **Screenshots** open an image/text review dialog. Optional local Tesseract OCR produces an editable draft; manual transcription works without OCR. Correct every row, validate the reviewed text, then explicitly import. OCR never writes directly to SQLite. CSV or text such as `20261216100050916 4 Red Small` is supported. Install the engine and English language data using the [Tesseract installation guide](https://tesseract-ocr.github.io/tessdoc/Installation.html); use PATH, a standard Tesseract installation directory, or the dialog's executable field. Tesseract is not bundled. It runs locally with time/output limits; missing labels are not inferred from colours in an image.
- **Export CSV** writes all stored records atomically. Columns include `collection_timestamp`, `data_source`, and `timestamp_kind`. The event `timestamp` is preserved if known; otherwise it is a collection-time surrogate marked `collection`. Export refuses to overwrite a SQLite database or backup. Formula-like source labels receive an apostrophe for spreadsheet safety. Import period IDs as **Text** in spreadsheets to preserve long IDs and leading zeros.
- **Chrome collection** uses the bundled [read-only extension](chrome_extension/README.md). In Chrome, load `chrome_extension` as an unpacked extension using `chrome://extensions` Developer mode. The packaged copy is `_internal\chrome_extension`. Manually open a permitted HTTPS history page, enter its exact URL in the desktop **Chrome collection** tab, confirm permission, and click **Start Collection**. Copy the session token into the extension popup; use `http://127.0.0.1:8765` unless you selected another port. Authorize the current tab in the popup. It checks visible completed table rows every 10 seconds and stops on URL changes or connection/permission failures. **Stop Collection** rejects new batches; an already accepted transaction may finish. Pair again after a restart. The reader does not click, scroll, paginate, navigate, read authentication data, or call website APIs.
- Automatic Chrome extraction supports explicit text in standard visible HTML tables only. Canvas/custom lists, iframe tables, colour-only balls, and hidden/offscreen rows need manual screenshot review or an authorized file export. Full URL query/hash participate in authorization but are omitted from persisted source URLs. The extension has temporary `activeTab` access and a host permission restricted to loopback; no blanket website access. Managed browser restrictions are respected.
- Dashboard cards show total records, new records and rejected duplicates **for this application session**, potential gaps, highest stored completed numeric period, and collection/database status. Session counts reset on restart; persistent import counters and conflicts remain in SQLite. Each re-submitted visible row counts as another duplicate rejection.

Phase 2 recognizes aliases such as `period`, `color`, `big_small`, and `big/small`. JSON IDs should be strings. Missing event time is distinct from missing collection time: collection time is assigned when absent and stored separately. Same period/number/colour/size is a duplicate when either record has only collection time, even if captures differ; both event timestamps must match for an event/event duplicate. Conflicting values preserve the first record and are recorded for review.

Backups use SQLite's online backup API, integrity checks, and atomic publication into `backups` beside the database. Startup and a 15-minute maintenance check create a snapshot when the newest is older than one day. Imports into nonempty history require a pre-import backup; inserted history receives a post-import backup. A pre-import failure blocks writes; a post-import failure accurately reports saved history with a backup warning. The latest 10 regular snapshots are retained; pre-migration backups are protected from pruning. Transactions roll back incomplete batches after interruption. Collection does not resume automatically after a crash.

Schema 1 is migrated non-destructively to schema 2 after a verified backup. The original results table is preserved, with separate provenance and import/conflict audit tables. The Phase 1 executable cannot read schema 2 directly. To recover, close the app, preserve the current database, copy a verified backup to a new working filename, and open it using `gui --db PATH`.

Microsoft Store Python may redirect the usual database into its package's `LocalCache\Local` folder. The packaged app reuses that existing history when the native path is absent; multiple candidates require explicit `--db` selection. Keep an additional backup/export outside the Store package before uninstalling Store Python.

New CLI commands (use the Python entry point for JSON output):

```powershell
.\.venv\Scripts\python.exe -m wingo_ai_research validate-data C:\Users\acer\Downloads\wingo_history.csv
.\.venv\Scripts\python.exe -m wingo_ai_research import-data C:\Users\acer\Downloads\wingo_history.csv
.\.venv\Scripts\python.exe -m wingo_ai_research export-csv .\exports\history.csv
.\.venv\Scripts\python.exe -m wingo_ai_research backup
node --test chrome_extension\tests\*.test.js
```

`validate-data` is read-only. `import-data --allow-partial` explicitly accepts valid rows despite invalid rows. `--timezone Asia/Kolkata` handles naive local source timestamps. If a backup fails after a committed import, the command returns success with `backup_warning`; it does not imply that saved data was rolled back. Node is needed only for extension tests. Live Chrome/site behavior still requires checking the user's authorized page; tests never access a real game site.

## Windows installation

Use 64-bit Python **3.11 or newer**. This project is tested here with Python 3.13; see [VALIDATION.md](VALIDATION.md) for the actual checks and installed versions. Open PowerShell in this project directory:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m wingo_ai_research
```

Calling the virtual environment's Python directly avoids PowerShell activation-policy changes. For a smaller Phase 1 runtime installation, install `-e .` without the requirements files; modeling libraries and developer tools are optional until their phases.

`requirements.txt` contains PySide6, NumPy, SciPy, Pandas, Scikit-learn, XGBoost, and PyInstaller. SQLite is included with Python. `requirements-dev.txt` adds pytest, pytest-qt, and Ruff. The desktop runtime includes NumPy/SciPy for the statistical tests; data imports remain independent of modeling libraries.

`requirements-lock.txt` records the exact packages used for this Windows/Python 3.13 validation. Use it in place of `requirements-dev.txt` to reproduce that environment. The version ranges in the other files allow installation on other supported Python versions.

Qt's pip wheels include the Qt binaries; see the [official PySide6 installation instructions](https://doc.qt.io/qtforpython-6/gettingstarted.html).

## Desktop workflow

1. Launch the application. Its default database is `%LOCALAPPDATA%\WinGo AI Research\history.sqlite3`.
2. Choose the timezone for timestamps that have **no explicit UTC offset**. The default is UTC; use `Asia/Kolkata` for India-local source timestamps. Offset-aware timestamps keep their own interpretation.
3. Click **Import Data**. Review the valid/invalid counts and row-level issues. Validation does not write any records.
4. Click **Import validated records**. Invalid rows block this button unless you explicitly select **Import valid rows even if other rows are invalid**. Import uses the validated snapshot, so subsequent edits to the source file cannot change that import.
5. Review inserted, duplicate, and conflict counts. **Floating dashboard** opens a movable window that stays above other windows. Counts refresh after imports or **Refresh database**. The main table shows the first 500 records in numeric period order; the gap table shows up to 500 compact ranges.

For Phase 1 event-timestamped rows, an exact duplicate is the same period ID and normalized number, colour, size, and UTC timestamp. Phase 2 collection-only time handling is described above. Conflicts are counted and skipped, preserving existing data. Within one file the first valid row for a period wins; later differing rows count as conflicts. No existing history is silently overwritten.

## Original Phase 1 CSV format and validation

An example file is included at [examples/history_sample.csv](examples/history_sample.csv). It deliberately contains one duplicate and one interior gap. Importing it into an empty database inserts three records, skips one duplicate, and reports one potential missing period.

```csv
period_id,number,colour,size,timestamp
202612160001,1,green,small,2026-12-16T09:00:00+05:30
202612160002,5,green+violet,big,2026-12-16T09:01:00+05:30
```

| Field | Accepted values |
| --- | --- |
| `period_id` | 1–64 ASCII digits. Stored as text, preserving leading zeros and IDs beyond 64-bit integers. |
| `number` | An integer from 0 through 9; decimal/fraction/exponent forms are rejected. |
| `colour` | `red`, `green`, `violet`, `red+violet`, or `green+violet`. `purple` aliases `violet`; combined colour ordering is normalized. |
| `size` | `small` or `big`. |
| `timestamp` | ISO 8601 date and time, with a `T` or space separator. Prefer `Z` or an explicit offset such as `+05:30`. All stored times are UTC. |

All five fields are required. Case and surrounding whitespace are normalized. Header aliases include `period`, `periodid`, `color`, `datetime`, `date_time`, and `time`. Comma, semicolon, and tab delimiters are supported. Save as UTF-8 CSV; a UTF-8 BOM is accepted. Additional named columns are ignored. Duplicate headers/aliases, missing required headers, malformed CSV syntax, and resource-limit violations reject the entire file. Blank records are ignored; a header-only file is an empty no-op.

Every invalid data row is excluded and counted, with line number, field, and reason. A maximum of 1,000 issues is retained for display; truncating this display does not make an invalid file valid. Default limits are 64 MiB and 250,000 nonblank data rows per file. Larger datasets can be imported as multiple files. A storage error rolls back the entire submitted batch.

Naive timestamp assumptions are reported for valid rows. Ambiguous or nonexistent naive times during daylight-saving transitions are rejected; supply explicit offsets for those records. `tzdata` provides IANA zones on Windows. The importer validates the field domains but **does not infer or enforce game-specific relationships between number, colour, and size**. Verify your source's conventions before research.

## Missing periods and ordering

Gap detection finds only **interior** gaps between observed numeric period IDs, assuming a single consecutive sequence with step 1. It cannot determine missing records before the first or after the last observation. Gaps are represented by start/end/count, never expanded into millions of rows.

Date-prefixed IDs or counters that reset between sessions can produce large apparent gaps. These are **potential** missing periods that need source-specific review. IDs `001` and `1` remain different database identities; they share a numeric position for gap calculations and are reported as ambiguous aliases. Do not treat this report as proof of unavailable source history.

The data browser sorts by **numeric period ID**. This is not a guarantee of event chronology. Future evaluation must sort by UTC event timestamp, define tie handling, and reject sequence ambiguities before constructing lagged features or validation folds.

## Command-line tools

Data-management commands produce JSON; the GUI and argparse help/usage output are exceptions. Successful operations return exit code 0; data, file, and schema errors return 2. Validation is read-only and never creates a database. `status` and `gaps` initialize a new empty database if the chosen path does not exist.

```powershell
.\.venv\Scripts\python.exe -m wingo_ai_research validate-csv examples\history_sample.csv
.\.venv\Scripts\python.exe -m wingo_ai_research init-db --db .\data\research.sqlite3
.\.venv\Scripts\python.exe -m wingo_ai_research import-csv examples\history_sample.csv --db .\data\research.sqlite3
.\.venv\Scripts\python.exe -m wingo_ai_research status --db .\data\research.sqlite3
.\.venv\Scripts\python.exe -m wingo_ai_research gaps --db .\data\research.sqlite3 --limit 25
.\.venv\Scripts\python.exe -m wingo_ai_research gui --db .\data\research.sqlite3
```

Use `--timezone Asia/Kolkata` on `validate-csv` or `import-csv` for naive local timestamps. `import-csv --allow-partial` explicitly imports valid rows despite invalid data rows. Structural/parser errors always block an import. Duplicate/conflict counts appear in the import result even when the command returns success.

## Tests and quality checks

```powershell
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m ruff format --check .
```

Tests use temporary databases and Qt's offscreen platform; they do not modify the user's production database or open desktop windows. They cover validation, malformed CSV, resource limits, timezone conversion and DST, long IDs, gap reporting, duplicates/conflicts, atomic rollback, schema protection, CLI behavior, and desktop import/dashboard integration.

## Windows packaging

Build on Windows in the environment above:

```powershell
.\.venv\Scripts\python.exe -m PyInstaller --noconfirm --distpath dist\phase2 --workpath build\phase2 WinGoAIResearch.spec
```

The Phase 2 desktop entry point is `dist\phase2\WinGoAIResearch\WinGoAIResearch.exe`. Distribute the **entire** `WinGoAIResearch` folder, including `_internal`. This is a windowed directory build; use Python for command-line JSON output. SQLite history stays in the writable user data directory. Close the app before manually replacing its database; use the backup command for an online snapshot.

The spec includes Qt/timezone data, NumPy/SciPy statistics, and the Chrome extension. Unused Pandas/Scikit-learn/XGBoost modules are excluded from the frozen Phase 2 executable; basic feature export uses the standard library, while optional feature DataFrame helpers work in the full source environment. Update exclusions when model execution is implemented. PyInstaller builds are platform-specific; see its [official manual](https://www.pyinstaller.org/en/stable/).

After a build, run the packaged application's import/startup smoke check:

```powershell
.\.venv\Scripts\python.exe scripts\check_frozen.py
```

This check imports synthetic data into a temporary database and starts the frozen GUI using Qt's offscreen platform. It does not replace testing the visible application on a separate Windows installation.

## Modular structure

```text
src/wingo_ai_research/
  __main__.py            # CLI and desktop launch
  domain.py              # Canonical immutable result records
  validation.py          # Field and timestamp validation
  csv_import.py          # Bounded CSV parsing and issue reports
  database.py            # Versioned schema and transactional repository
  service.py             # Shared preview/commit import operations
  paths.py               # Per-user writable database location
  ui/main_window.py      # Desktop workspace and floating dashboard
tests/                   # Unit, integration, CLI, and Qt tests
examples/                # Synthetic demonstration data
WinGoAIResearch.spec      # Windows desktop packaging
```

SQLite schema 2 keeps Phase 1's `results` fields and adds provenance/import/conflict tables. Independent `research_evaluation_*` tables hold offline runs without changing the core schema. Research modules are `dataset_audit.py`, `research_sequence.py`, `statistics.py`, `features.py`, `evaluation.py`, and `research.py`; collection modules and the `chrome_extension` folder remain intact. Connections belong to each operation; data work runs outside the UI thread. Unsupported schemas are refused. Files are local and are not encrypted by the application.

## Subsequent phases

Phase 1 and Phase 2 regression tests must pass before further modeling work. Phase 2 now includes descriptive frequency/pattern analysis, leakage checks, past-only feature preparation, and a durable random-reference ledger:

| Phase | Planned scope and acceptance criteria |
| --- | --- |
| 3 | Historical frequency, Markov chain, pattern, Random Forest, XGBoost, and ensemble models; persisted offline correct/incorrect predictions; reproducible random baselines for every model. |
| 4 | Chronological walk-forward evaluation with strictly past-only features and preprocessing, independent calibration data, model comparison, and dashboard retrospective outputs. Never shuffle temporal train/test observations. |

Future acceptance tests must prove that changing a future target cannot alter an earlier model output, fitted preprocessing never reads test rows, and ensembles learn their weights only from past training/validation data. Every output must disclose its target (number/colour/size), fold boundaries, sample count, baseline, random seed, and whether its score is calibrated. Raw votes and model scores must be labeled **uncalibrated scores**, not verified probabilities. Even held-out calibrated estimates cannot establish a verified probability of an individual future game outcome or guarantee an advantage over chance.

Collection-only timestamps must not be used as event chronology in future walk-forward evaluation without an independent verified ordering source.

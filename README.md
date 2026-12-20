# WinGo AI Research

A Windows desktop application for **local historical-data research**. Phase 2 adds multi-format imports, reviewed screenshots, read-only Chrome collection, source/collection timestamps, backups, historical statistics, gap-aware features, and persisted random-reference evaluation. The original Phase 1 interfaces and regression tests are retained.

Phase 3A adds the [pattern analysis engine](#phase-3-pattern-analysis), Phase 3B adds [automatic features and statistical checks](#phase-3b-automatic-features-and-statistical-checks), Phase 3C adds [error analysis and self-learning](#phase-3c-error-analysis-and-self-learning), and Phase 3D adds [advanced models and background training](#phase-3d-advanced-models-and-background-training). Actual seeded random-reference outcomes are recorded for offline evaluation; they are not forecasts or claimed model performance. The application has no betting, payment, website-login automation, or security-bypass functionality. Storage, OCR, and analysis are local, without a paid API. Chrome reads displayed history only on an explicitly authorized page. Installing dependencies initially requires internet access or previously downloaded wheels.

## Automatic next-number estimates

The main dashboard and floating monitor show separate **Colour**, **Size**, and **Number** cards, each with the upcoming period ID. Colour and size follow the existing number estimate under standard 0–9 rules. Zero includes Red + Violet; five includes Green + Violet. These are three views of the same estimate, not three independently validated models.

Start an authorized collection and choose **Open floating dashboard**. The prediction cards stay visible above a **Last 10 periods** table showing period, number, colour and Big/Small, newest first. **Prediction history** shows the last ten completed estimates and their outcomes. Hover a shortened period ID to read it in full. **Advanced view** opens the historical research controls. Automatic training compares models on later, held-out rounds and can restore an earlier model when its replacement performs poorly.

The Chrome extension popup and draggable floating panel show the same live cards through the paired local bridge. Collapse the panel with its header button; expand **Last 10 visible periods** to review collected rows. Stopping collection removes the page panel. Both interfaces clear expired estimates even if the next refresh fails, and show the reason when no estimate is available. Reload the extension in `chrome://extensions` and reload the authorized tab after updating its files.

The receiver uses the current champion after a fresh, clean batch. It needs at least ten consecutive results from the same source and enough history for the fitted model. It displays a number only when a trained model has displaced equal chances and assigns one number a unique top score of at least 0.20. Otherwise the panel shows **No estimate**. This threshold filters model scores. It does not establish a 20% win rate or guarantee an advantage.

For the 30-second game, estimates expire from the panel 30 seconds after collection at the latest. The app cannot verify the game's clock. It assumes the next numeric ID follows the latest completed ID. A gap or a reset can leave that estimate unmatched. The app never advances the website or places bets.

The local `round_estimates` table saves each issued estimate once before the result arrives. Only a later collection of that exact period from the same source can count as correct or wrong. Skipped rounds and offline simulations stay outside this score. All estimates remain stored across restarts, including older entries beyond the ten shown.

## Phase 3 pattern analysis

Section 1 of Phase 3 describes the stored history in more depth and tests every apparent pattern against chance. **Patterns are research hypotheses, not verified prediction rules.** The analysis only reads the database.

Open the **Pattern Analysis** tab and click **Analyze patterns**, then **Export CSV and report** to save the result. The import area is hidden while this tab is open and returns on every other tab. The same analysis from the command line:

```powershell
.\.venv\Scripts\python.exe -m wingo_ai_research pattern-analysis --output-dir .\reports\phase3
```

Options: `--db`, `--order period|event`, `--seed`, `--permutations`, `--dragon-length` (default 5). Each run creates a new `patterns_<time>_<id>` folder with `report.md`, `report.json` and 11 CSV files. A database path that does not exist is an error; no empty database is created.

| Analysis | How it is defined here |
| --- | --- |
| Windows | Latest 5, 10, 20, 50, 100 and 500 *recorded* results, plus all history. Each is labelled **INCOMPLETE** when there are too few records, and **SPANS n MISSING PERIODS** when it contains a gap. `rolling_windows.csv` has one labelled row per record and window size |
| ABAB, AABB, ABB, ABBB | A and B differ. Overlapping occurrences count, so each ABBB also contains an ABB |
| Repeating sequences | Sequences of 3 to 6 results seen at least twice, plus blocks repeated back to back (ABCABC, ABCDABCD) |
| Dragon streaks | 5 or more of the same label in a row. `red+violet` is its own label, so a 0 ends a red streak |
| Mirror patterns | 3 to 6 results that read the same in both directions, such as ABA and ABBA |
| Markov chains | Next result given the last one or last two. Unseen cases are blank; thin ones say "low support" |
| Bayesian analysis | Estimated shares with 95% intervals, starting from equal weight on every label |
| Autocorrelation | Links between results 1 to 10 rounds apart. Colours have no order, so they use agreement beyond chance |
| Drift | Latest window against all earlier records, plus the strongest single change point |

Nothing order-based crosses a missing period, source change or period reversal. Frequencies and drift compare label shares, so they can use a window that spans a gap, and its label says so.

Patterns are compared with random reorderings of the same records (4,999 by default; 1,999 above 20,000 records) and adjusted together for the number of tests. "Consistent with chance" does not prove randomness. "Unusual in this sample" would need confirming on new records.

On the 123 stored records, **none of the 54 tested patterns was unusual**. The saved run is in [reports/phase3/patterns_20261216T141015Z_59c2f1e8](reports/phase3/patterns_20261216T141015Z_59c2f1e8/report.md). It was produced from `data/wingo_history.csv` in a temporary database, so the database path inside it is not this machine's working database.

## Phase 3B automatic features and statistical checks

Every stored record gets **618 features** built only from earlier results in the same unbroken run. Nothing crosses a missing period or a source change, and the result being described is never read. **Features are research inputs, not predictions.**

### What is generated

| Group | Features | Content |
| --- | --- | --- |
| Previous results | 60 | Last 1–10 numbers, exact colours, Big/Small, and whether each included red, green or violet |
| Rolling shares | 114 | Share of each number, exact colour, included colour, and Big |
| Recurrence | 66 | Rounds since each number appeared, and the gap before the latest number's previous appearance |
| Transitions | 126 | Big/Small pairs, and what followed earlier appearances of the latest label |
| Pattern rates | 108 | ABAB, AABB, ABB, ABBB, ABA and ABBA |
| Distribution | 36 | Entropy, average, spread, and how many different numbers appeared |
| Hot and cold | 36 | Highest and lowest counts, ties, and whether the latest number is one of them |
| Streaks | 72 | Current and longest |

All groups except the first use windows of 5, 10, 20, 50, 100 and 500. A feature stays blank until that many past results exist; it is never estimated from fewer.

### Training sets

A training set holds only rows with enough past results, so it has no blanks. With the 123 stored records:

| Past results | Rows | Features |
| --- | --- | --- |
| 5 | 98 | 123 |
| 10 | 73 | 229 |
| 20 | 32 | 305 |
| 50, 100, 500 | 0 | 381, 457, 533 |

The larger sets are empty because the longest unbroken run is 39 records. They fill by themselves once longer runs are collected.

### Automatic updates

Each import that adds records refreshes the features and logs the result. Duplicates and conflicts never change a feature. A late record that fills a gap recalculates the rows after it. If a refresh fails, the import stays saved and the app reports `feature_warning`; the next refresh or app start catches up.

Features live in a separate file beside the database, for example `history.features.sqlite3`, at about 2 KB per record. It is not included in backups. You can delete it at any time, and **Refresh features** rebuilds it.

### Exact colour and included colour

| Streak type | Rule | red, red+violet, red |
| --- | --- | --- |
| Exact colour | The label must be identical | Longest streak 1 |
| Includes red | Red must be part of the result | Streak of 3 |

Number 0 is red+violet and number 5 is green+violet. Names always say which rule they use, such as `streak_exact_colour_w10` or `streak_member_red_w10`.

### Checks against chance

Open **Feature research** at the top right of the main window and click **Check against chance**. The chi-square, binomial and runs tests and the random baseline come from Phase 2, and the independence tests from Phase 3A. New here:

- **Confidence intervals** for every number, colour and size share, singly and for all labels together.
- **Feature check**: every feature against 14 facts about the next result (each number, Big, and red, green or violet included). Results are reordered inside each unbroken run 999 times, all features are rebuilt each time, and each link is compared with the strongest link chance produced anywhere.

On the 123 records, **0 of 2,639 tested pairs were unusual**. Without the correction 149 would have looked unusual, and about 132 are expected from chance alone. The saved run is [reports/phase3b/features_20261216T144110Z_09f8625e](reports/phase3b/features_20261216T144110Z_09f8625e/report.md), made from a copy of the database.

### Commands

```powershell
.\.venv\Scripts\python.exe -m wingo_ai_research update-features
.\.venv\Scripts\python.exe -m wingo_ai_research feature-log --limit 20
.\.venv\Scripts\python.exe -m wingo_ai_research feature-research --output-dir .\reports\phase3b
.\.venv\Scripts\python.exe scripts\validate_random_data.py
```

`feature-research` also accepts `--db`, `--past-results 5|10|20|50|100|500` (default 10), `--reorderings` and `--seed`. The last command repeats the random-data validation; it uses synthetic histories only.

## Phase 3C error analysis and self-learning

The training engine simulates predictions on stored history, records every one permanently, explains the misses and retrains when enough new rounds arrive. Past accuracy does not establish the probability of a future result.

Open **Error analysis** at the top right of the main window. It shows accuracy, performance history, why predictions missed, confusion matrices and calibration, colour overlap, training history and recommended improvements.

![Error analysis window](docs/phase3c-error-analysis.png)

### What is stored

New `learning_*` tables sit in the history database, so every backup includes them. A prediction is saved before its result is read; the result is added afterwards in a separate row. The database refuses to change or delete either one, so unsuccessful predictions stay. Storage grows by about 0.8 KB per prediction: a cycle with the maximum of 1,000 test rounds adds 4.7 MB.

Each prediction holds the period, model version, input snapshot, all 10 number probabilities, predicted number, colour and Big/Small, training dataset version and time. Each result holds the actual labels, right or wrong for each target, and error details.

### Models

| Model | What it assumes |
| --- | --- |
| Equal chances | Nothing; the first champion, which every other model has to beat |
| Number frequency | Numbers that came up more often stay more likely |
| Big/Small pattern | The last three Big/Small results matter |
| Markov, last number / last two numbers | The latest numbers matter |
| Selected features | A few of the 618 features matter, at most one per 20 training rounds |

All models give probabilities for the 10 numbers. Colour and Big/Small are sums of those, so the targets never contradict each other. Number 0 counts as both red and violet, and number 5 as both green and violet.

### When a new model takes over

1. The first training needs 90 rounds with enough unbroken history behind them. After that, training is due every 100 new rounds (with more than 1,000 training rounds: after 10% as many new ones, at most 1,000), or after 50 if the number distribution changed or the champion does worse than it claims. **Train now** works from 50 new rounds.
2. Every model is tuned on older rounds only. The best one becomes the challenger; among near-equals, the simplest.
3. Champion and challenger predict the newest rounds, which no earlier decision has used.
4. The challenger takes over only if it fits those results much better than the champion: 40 times as well in the first cycle and stricter each time after that. It must also gain at least 0.01 log loss per round. Otherwise the champion stays.
5. If the previous champion later fits the results 100 times as well (per alternative), or the saved model is damaged, the app goes back automatically.

The required factor is set so that the chance of ever promoting a useless model stays at or below 5% over all cycles. Training runs in the background and continues from the last saved round after a restart. Turn it off with **Train automatically when due**.

### Why it missed

Nine causes are measured for each model: wrong pattern assumption, overfitting, too few records, irrelevant features, class imbalance, missing periods, distribution change, poor calibration and random variation. If the number of misses is what chance alone gives, the app says so and names no cause for individual misses.

On the 123 records, the first cycle trained on 63 rounds and tested on 50. **No model beat equal chances**, so it stays champion. The saved run is [reports/phase3c/learning_20261216T171629Z_6cbcedf9](reports/phase3c/learning_20261216T171629Z_6cbcedf9/report.md), made from a copy of the database.

### Commands

```powershell
.\.venv\Scripts\python.exe -m wingo_ai_research self-learning
.\.venv\Scripts\python.exe -m wingo_ai_research self-learning --automatic off
.\.venv\Scripts\python.exe -m wingo_ai_research learning-status
.\.venv\Scripts\python.exe -m wingo_ai_research error-analysis --output-dir .\reports\phase3c
```

All three accept `--db`. A command-line import scores new rounds but only reports that training is due; `self-learning` or the desktop app runs it.

## Phase 3D advanced models and background training

The self-learning system can now also train 13 advanced model types. **More complex models do not make random results predictable.** They are tried only when there is enough data, and they face the same test on unseen rounds as every other model.

Open **Error analysis** and choose the **Models** tab to see which types are active, what the others wait for, and how much of the computer training may use.

![Models tab](docs/phase3d-models.png)

### Model types and minimum data

| Model type | Training rounds needed | Package |
| --- | --- | --- |
| Six models of Phase 3C (including both Markov chains) | 40 | none |
| Bayesian averaging | 300 | none |
| Online learning, weighted ensemble | 600 | none |
| Logistic regression | 600 | scikit-learn |
| Random Forest, Extra Trees, Gradient Boosting | 2,000 | scikit-learn |
| Stacking ensemble | 2,000 | none |
| XGBoost, LightGBM, CatBoost | 3,000 | one each |
| GRU and LSTM networks | 6,000 | none |

The minimums are project choices, guided by [a study of how much data modelling methods need](https://pmc.ncbi.nlm.nih.gov/articles/PMC4289553/). Half of a first history goes to testing (at most 1,000 rounds), so 2,000 training rounds need about 3,000 stored ones. **With the 123 stored records, all 13 types wait for data.**

Missing packages are no error: the affected types are listed as "not installed". The two networks are written in NumPy, because PyTorch stops responding when it runs in one process with XGBoost or LightGBM on macOS.

### How a model is trained

1. **Features.** Inputs are chosen from the 618 features by F test, mutual information, forest importance or principal components. Near-duplicates are skipped. At most one input per 200 training rounds is used, and never more than 40.
2. **Settings.** Optuna searches on earlier rounds only, always testing on later ones. The simplest setting close to the best wins. Smaller histories allow fewer features, shallower trees and smaller networks. The search also picks the training window.
3. **Calibration.** One value per model corrects probabilities that are too bold or too timid.
4. **Overfitting.** A model that beats equal chances on its own training rounds but is clearly worse than them on later ones is marked and cannot become challenger.
5. **Drift.** The training rounds are checked for a point where the number shares changed. If there is one, "only the rounds since then" becomes an extra window choice.
6. **Ensembles.** Weights are learned from forecasts of rounds the members had not seen. Equal chances is always a member.

Then one challenger is tested against the champion as in Phase 3C. Every prediction of every model is stored, successful or not.

### Background training

- Once advanced models take part, training runs in a separate low-priority process. A fault in a modelling library cannot close the app.
- **Computer use** offers Light, Balanced and Full. They set the number of threads and the search time. An NVIDIA card can be used for XGBoost and CatBoost; **this option is untested, because no such card was available**.
- A stopped or crashed search resumes from saved progress in `<database>.training.sqlite3`. This file also contains the Phase 4C trial archive.
- A full cycle on 20,000 rounds took about 30 seconds on Light and 90 seconds on Balanced on an Apple laptop. With all types active, a cycle adds up to 14 MB to the database.

### What chance alone scores

| Question | Chance accuracy |
| --- | --- |
| Number | 10% |
| Exact colour, naming red or green | 40% |
| Exact colour, naming red+violet or green+violet | 10% |
| Result includes red, or includes green | 50% |
| Result includes violet | 20% |
| Big/Small | 50% |

The saved report for the stored records is [reports/phase3d/learning_20261216T180151Z_cb963cdc](reports/phase3d/learning_20261216T180151Z_cb963cdc/report.md), made from a copy of the database.

### Commands

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[models]"
.\.venv\Scripts\python.exe -m wingo_ai_research model-registry
.\.venv\Scripts\python.exe -m wingo_ai_research self-learning --resources light
```

`integration.py` holds the connection points for later phases: `HistorySource` and `collect` accept history only after permission was confirmed, and `dashboard_state` gives a floating dashboard the research status without any forecast. `TrainingService` in `training_worker.py` starts, follows and stops training.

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

Each `reports/phase2/run_<UUID>` folder contains JSON/Markdown reports, ordered history, predictors, targets, transitions, and random-prediction CSVs. Unsupported transition rows have null proportions, not invented values. Transition proportions describe observed adjacent pairs only. [VALIDATION.md](VALIDATION.md) records the completed automated checks and remaining data limitations.

## Phase 2 collection guide

The first import added 123 records. The completion re-import described above added none and skipped 123 existing records. Latest stored period: **20261216100051073**. This file has no event times; records are labeled as collection-time-only rather than assigned invented event times.

Launch `dist\phase2\WinGoAIResearch\WinGoAIResearch.exe`, keeping its `_internal` folder beside it. The original Phase 1 build is retained under `dist\WinGoAIResearch`. The active database path appears in the workspace; see [VALIDATION.md](VALIDATION.md) for this machine's actual location.

- **Import Data** accepts CSV/TSV, JSON arrays or `{"results": [...]}`, complete saved HTML history tables, and PNG/JPEG/BMP screenshots. Four fields are required: period, number, colour, size. Shared validation rejects pending/incomplete results and malformed inputs. The original `parse_csv`, `validate-csv`, and `import-csv` remain strict five-field Phase 1 interfaces.
- **Screenshots** open an image/text review dialog. Optional local Tesseract OCR produces an editable draft; manual transcription works without OCR. Correct every row, validate the reviewed text, then explicitly import. OCR never writes directly to SQLite. CSV or text such as `20261216100050916 4 Red Small` is supported. Install the engine and English language data using the [Tesseract installation guide](https://tesseract-ocr.github.io/tessdoc/Installation.html); use PATH, a standard Tesseract installation directory, or the dialog's executable field. Tesseract is not bundled. It runs locally with time/output limits; missing labels are not inferred from colours in an image.
- **Export CSV** writes all stored records atomically. Columns include `collection_timestamp`, `data_source`, and `timestamp_kind`. The event `timestamp` is preserved if known; otherwise it is a collection-time surrogate marked `collection`. Export refuses to overwrite a SQLite database or backup. Formula-like source labels receive an apostrophe for spreadsheet safety. Import period IDs as **Text** in spreadsheets to preserve long IDs and leading zeros.
- **Chrome collection** uses the bundled [read-only extension](chrome_extension/README.md). Pair the exact authorized HTTPS history page and Game ID in the desktop app, then start collection from the extension popup. The collector reads visible, completed table rows, and its versioned retry queue keeps unconfirmed batches on the local computer. The local simulation is available when website permission cannot be verified.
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

`requirements.txt` contains PySide6, NumPy, SciPy, Pandas, Scikit-learn, XGBoost, LightGBM, CatBoost, Optuna, and PyInstaller. SQLite is included with Python. `requirements-dev.txt` adds pytest, pytest-qt, and Ruff. The desktop runtime includes NumPy/SciPy for the statistical tests; data imports remain independent of modeling libraries.

`requirements-lock.txt` records the exact packages used for this Windows/Python 3.13 validation; it does not contain LightGBM, CatBoost and Optuna yet. Use it in place of `requirements-dev.txt` to reproduce that environment. The version ranges in the other files allow installation on other supported Python versions.

Qt's pip wheels include the Qt binaries; see the [official PySide6 installation instructions](https://doc.qt.io/qtforpython-6/gettingstarted.html).

## Desktop workflow

1. Launch the application. Its default database is `%LOCALAPPDATA%\WinGo AI Research\history.sqlite3`.
2. Choose the timezone for timestamps that have **no explicit UTC offset**. The default is UTC; use `Asia/Kolkata` for India-local source timestamps. Offset-aware timestamps keep their own interpretation.
3. Click **Import Data**. Review the valid/invalid counts and row-level issues. Validation does not write any records.
4. Click **Import validated records**. Invalid rows block this button unless you explicitly select **Import valid rows even if other rows are invalid**. Import uses the validated snapshot, so subsequent edits to the source file cannot change that import.
5. Review inserted, duplicate, and conflict counts. **Open floating dashboard** opens the resizable research monitor with optional always-on-top mode. Counts refresh after imports or **Refresh database**. The main table shows the first 500 records in numeric period order, and the gap table shows up to 500 compact ranges.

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

## Desktop packages (Windows EXE and macOS APP)

PyInstaller builds only for the system it runs on, so build the Windows package on Windows and the macOS package on a Mac, each in the environment above with the modelling extras (`pip install -e ".[analysis,models,dev]"`):

```powershell
.\.venv\Scripts\python.exe scripts\build_release.py
```

```bash
.venv/bin/python scripts/build_release.py
```

`build_release.py` cleans `dist/release`, builds with `WinGoAIResearch.spec`, runs `scripts/check_frozen.py` on the result and writes `WinGoAIResearch-<version>-<system>-<machine>.zip` with a `.sha256` file beside it.

| System | Result | Distribute |
| --- | --- | --- |
| Windows | `dist\release\WinGoAIResearch\WinGoAIResearch.exe` | the **entire** `WinGoAIResearch` folder, including `_internal`, or the zip |
| macOS | `dist/release/WinGo AI Research.app` | the app or the zip (made with `ditto`, so the bundle stays intact) |

The package contains Qt and timezone data, NumPy/SciPy statistics, Pandas, Scikit-learn, XGBoost, LightGBM, CatBoost and Optuna, so **all 19 model types are available in the packaged app**, together with the Chrome extension and the offline simulation page. Training runs in a separate process of the packaged app itself. SQLite history stays in the writable user data folder. Close the app before replacing its database by hand; use the backup command for a snapshot while it runs.

`check_frozen.py` imports synthetic data into a temporary database through the packaged app, exports, backs up, runs the statistical and feature research (618 features), confirms that all 19 model types load their libraries, and starts the GUI with Qt's offscreen platform. It does not replace trying the visible app on a separate computer. The packages are not code-signed: Windows SmartScreen and macOS Gatekeeper warn on first start (on macOS, right-click the app and choose **Open**).

`.github/workflows/build-packages.yml` builds and checks both packages on GitHub's Windows and macOS machines when started by hand from the Actions tab.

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
  ui/main_window.py      # Desktop workspace and monitor integration
  ui/floating_dashboard.py # Floating collection and offline research monitor
  ui/research_session.py # Control panel for the research session
  simulation.py          # Local simulator page, pairing and separate database
  feedback_verification.py # Checks of stored evaluations and checkpoint error reviews
  adaptive_learning.py   # Which verified errors may change tuning, and what each cycle adapted
  error_budget.py        # The shared 5% error budget of each champion's automatic checks
  monitoring.py          # Read-only health of database, backups, resources, models and features
  diagnostics.py         # Diagnostic report export
tests/                   # Unit, integration, CLI, and Qt tests
examples/                # Synthetic demonstration data
WinGoAIResearch.spec      # Windows desktop packaging
```

SQLite schema 2 keeps Phase 1's `results` fields and adds provenance/import/conflict tables. Independent `research_evaluation_*` tables hold offline runs without changing the core schema. Research modules are `dataset_audit.py`, `research_sequence.py`, `statistics.py`, `features.py`, `evaluation.py`, and `research.py`. Phase 3A adds the `pattern_*.py` modules. Phase 3B adds `colour.py`, `feature_engine.py`, `feature_store.py`, `feature_verification.py` and `feature_report.py`. Phase 3C adds `self_learning.py` and the `learning_*.py` modules. Phase 3D adds `advanced_models.py`, `recurrent.py`, `feature_selection.py`, `model_registry.py`, `model_tuning.py`, `training_jobs.py`, `training_worker.py` and `integration.py`; collection modules and the `chrome_extension` folder remain intact. Phase 6A adds `feedback_verification.py`; Phase 6B adds `adaptive_learning.py`; Phase 6C adds `error_budget.py`, `monitoring.py` and `diagnostics.py`. Connections belong to each operation; data work runs outside the UI thread. Unsupported schemas are refused. Files are local and are not encrypted by the application.

## Subsequent phases

Phase 1 and Phase 2 regression tests must pass before further modeling work. Phase 2 now includes descriptive frequency/pattern analysis, leakage checks, past-only feature preparation, and a durable random-reference ledger:

| Phase | Planned scope and acceptance criteria |
| --- | --- |
| 3 | Frequency, Markov chain and pattern models with persisted offline correct/incorrect predictions are done in Phase 3C. Random Forest, XGBoost, ensembles and the other advanced types are done in Phase 3D, each compared with equal chances. |
| 4 | Chronological walk-forward evaluation with strictly past-only features and preprocessing, independent calibration data, model comparison, and dashboard retrospective outputs. Never shuffle temporal train/test observations. |

Future acceptance tests must prove that changing a future target cannot alter an earlier model output, fitted preprocessing never reads test rows, and ensembles learn their weights only from past training/validation data. Every output must disclose its target (number/colour/size), fold boundaries, sample count, baseline, random seed, and whether its score is calibrated. Raw votes and model scores must be labeled **uncalibrated scores**, not verified probabilities. Even held-out calibrated estimates cannot establish a verified probability of an individual future game outcome or guarantee an advantage over chance.

Collection-only timestamps must not be used as event chronology in future walk-forward evaluation without an independent verified ordering source.

## Phase 4A unified training controller

The desktop checks at startup, after imports and every minute for records added by other processes. **Train automatically when due** controls scheduled runs. The timer runs only while the app is open. For a headless scheduler, use `python -m wingo_ai_research self-learning --scheduled --db PATH`. It checks once and waits for any training it starts.

After an authorized batch is committed, a background caller can use `TrainingController(repository).tick()` from `wingo_ai_research.training_controller`. Use `refresh()` to update derived datasets and inspect readiness without starting a job. The existing import service already calls it. Manual training uses `run(manual=True)`. All paths share the existing worker and checkpoint files.

Each new learning run stores `details.model_decisions` for all registry entries, including the reference, training failures, unmet data or library requirements and ensemble skips. The full feature catalogue stays available. Context and training-only selection determine which inputs are usable. Numeric period order remains an unverified chronology proxy where event timestamps are missing. Conflicting or tied supplied event times block training. Early drift checks exclude the subsequent validation block.

## Phase 4B automatic self-learning

Imports refresh the feature store, match pending simulated predictions with recorded outcomes, and monitor the current champion. When automatic training is on, the desktop schedules eligible work in the background and command-line imports run due work before returning. A headless process can also call `self-learning --scheduled --db PATH` to check for work.

The **Models** tab controls the number of new evaluable rounds between scheduled cycles. For a custom interval, use `self-learning --retrain-every 150 --db PATH`. Use `0` for the adaptive schedule. First training and recovery use the existing data and checkpoint requirements.

New simulated predictions archive all 618 input values in catalogue order under `input_snapshot.catalogue_values`. The snapshot is compressed using the existing model array format and can be read with `advanced_models.unpack`. Earlier predictions keep the snapshots originally recorded. The error analysis export includes cycle-by-cycle settings, feature changes, validation scores, promotion decisions, and monitoring history. Earlier findings guide comparisons of candidate adjustments. Promotion requires a meaningful advantage over both the champion and equal chances on later rounds. Results used to decide a performance rollback are excluded from subsequent promotion tests.

## Phase 4C advanced model optimization

Eligible models use the configured trial and time budgets with Optuna when installed. The equal-chance reference has fixed probabilities. A seeded search is available without Optuna. Each finished trial is recorded in the training database beside the history database. An interrupted search resumes after its last recorded trial. Completed model checkpoints and their tuning summaries are saved in the history database. The error analysis export includes an \`optimization_trials.csv\` archive.

The **Optimization** tab shows trial settings, validation loss, Brier score, wall time and CPU time. It also shows selected features, ensemble weights, and the champion and candidate scores on the same final test block. Resource time budgets are checked between chronological fits.

Optimizer settings use earlier chronological folds. When ensembles are eligible, two later validation blocks provide forecasts from the locked single-model settings. Ensemble membership and weights come from earlier validation predictions, with poor performers and near-duplicate forecasts screened out. Soft voting is available within the weighted ensemble. The final promotion test uses a later block and requires meaningful improvement over the current champion and equal chances.

## Phase 4D AI training and performance dashboards

Open **AI dashboard** for eligibility, worker status, optimization progress, resource measurements and the next retraining trigger. The Models tab has the four resource modes. Light uses one CPU thread and a lower RAM guard. Advanced expands the existing search budgets. Custom lets you set CPU threads, trial count, search seconds per model and a RAM guard in MiB. The CLI still accepts the old \`full\` name for Advanced.

Pause keeps the current job's checkpoints and resource settings for Resume. Stop holds automatic continuation until you start training again. Closing the desktop saves progress and makes the job recoverable on the next launch. An unexpected exit can be retried once automatically. Restore previous champion uses a verified checkpoint and leaves the recorded history intact.

CPU usage is measured for the training process with 100% representing one logical core. The RAM guard checks resident memory at worker checkpoints and can briefly be exceeded inside a native fit. GPU usage and process GPU memory are shown when NVIDIA telemetry is available. Supported training backends retry on CPU if CUDA is unavailable or fails. Historical accuracy, log loss, Brier score, and calibration describe past offline evaluations. The recent-results table shows the actual recorded predictions and outcomes.

## Phase 4E historical data integration

The authorized historical receiver shares the existing SQLite import, feature refresh and training controller. The dashboard shows the newest recorded result, new records, duplicates, conflicts, gaps, synchronization time, collection errors, and training status. The **Chrome collection** tab also shows recent persisted errors.

Use one history database per game and pair each source with that game. For the versioned loopback batch format, retry rules and desktop pairing requirements, see the [historical receiver protocol](docs/phase4e-receiver.md).


## Phase 5A Chrome extension

The Manifest V3 collector pairs with the versioned localhost receiver and shows connection status, synchronization results, skipped rows, and the retry queue. The [Chrome extension guide](chrome_extension/README.md) explains how to load it, run the simulated history page, and recover an interrupted upload.


## Phase 5B automatic synchronization

Choose the scan interval in the Chrome popup and start from the authorized history tab. The extension synchronizes new displayed results with SQLite and saves unconfirmed batches locally across browser or receiver interruptions. The popup shows sync progress, database count, latest completed period, gaps, and collection errors. The desktop keeps its existing feature refresh, training eligibility, and automatic backups. [Run the synchronization and recovery demo](chrome_extension/README.md)

## Phase 5C floating desktop research dashboard

Choose **Open floating dashboard** in the control panel. The default view shows [automatic next-number estimates](#automatic-next-number-estimates), the last ten completed periods, and a separate prediction-history tab. Recent periods remain available in compact mode. The footer shows the collection connection and last synchronization time. **Advanced view** adds collection details, training, offline accuracy, calibration and archived simulations. The window remembers its geometry, opacity, theme, view and always-on-top preference for each local database.

The monitor reads SQLite and the persisted training state in the background while it is open. Historical accuracy and calibration come from evaluated outcomes. The simulation review shows archived model outputs and the corresponding actual result when available. Theoretical equal-chance probabilities appear separately as a reference.

[Expanded dashboard](docs/phase5c-dashboard-expanded.png) · [Compact dashboard](docs/phase5c-dashboard-compact.png) · [Simulation review](docs/phase5c-simulation-review.png)

## Phase 5D complete research workflow

The control panel at the top of the main window runs the whole workflow: collection, synchronization, SQLite, features, training, offline evaluation and the floating dashboard.

![Control panel during a simulated session](docs/phase5d-control-panel.png)

**Until you confirm website permission, Start research session uses the local simulator.** It opens the simulator in place of the recorded history and stores synthetic results in `<database>.simulation.sqlite3`, so they never mix with recorded history. Choose **Open simulated page**, then pair Chrome as described in the [extension guide](chrome_extension/README.md). **Return to recorded history** goes back. Automatic training starts switched off in the simulator.

The simulator produces a completed round every 30 seconds. In **Chrome collection**, change **Simulation pace** to **Accelerated · 1 second per round** to test a full training cycle sooner. Set the Chrome popup synchronization interval to 2 seconds for accelerated testing and keep the simulator tab visible. The table refreshes in place and shows any unsynchronized rounds first. The simulator keeps its period sequence when you reopen the workspace. When **Automatic training** is enabled and enough eligible rounds have arrived, the existing controller trains and records offline accuracy and errors for the simulation database.

Use the [authorized history import guide](docs/authorized-history.md) for completed historical CSV records with a documented origin, file hash, and event timestamps.

For a permitted website, enter its exact address in the **Chrome collection** tab and tick the permission box first.

| Situation | What the app does |
| --- | --- |
| Start | Loads stored records and saved settings, continues interrupted training, and trains if enough new rounds are stored |
| New results from Chrome or a file | Updates features and statistics, scores earlier simulated predictions, and starts training when it is due |
| Stop research session | Stops collecting, saves training progress and holds background training until the next start |
| Browser goes quiet | Shows **Interrupted** after 90 seconds, or later if Chrome uses a long sync interval. Chrome keeps unsent results |
| Local listener ends | Restarts once at the same address with the same pairing |
| App restarts | Keeps the port, game and source. Permission and pairing must be confirmed again before Chrome sends its queue |
| Port in use | The simulator takes a free port and remembers it. For a website, the panel asks for another port |
| Database missing or unreadable | Names the newest backup, tries again every minute and never replaces the file with an empty one |
| Unexpected error | Shows it in the panel and writes it to `history.log` beside the database |

The app does not save the pairing token, the permission, or the part of an address after `?` or `#`. An address with such a part must be entered again after a restart.

During live collection a backup is made at most every 15 minutes and when a session stops. The newest 10 are kept, plus the last one of each of the 7 most recent days with backups. File imports are still backed up before and after each import.

## Phase 6A automatic result verification and feedback

The offline evaluator scores simulations only on stored rounds. The separate next-number archive has its own matching rules.

![Research monitor with verification and the latest error review](docs/phase6a-feedback-dashboard.png)

| Step | What happens |
| --- | --- |
| Matching | Each new batch adds the stored result to every waiting prediction. Number, exact colour and Big/Small are marked right or wrong separately |
| Storage | Correct and incorrect predictions stay in the history database with the model version, all 618 inputs, the probabilities and the actual result. Nothing can be changed or deleted |
| Duplicates | One prediction per model and round, one result per prediction. Replayed batches and restarts add nothing |
| Leakage | A model that learned from a round can never predict it. The app refuses before saving |
| Verification | After every batch, all stored evaluations are checked against stored history. Failures appear in the control panel |
| Scores | Accuracy, log loss, Brier score and calibration update automatically on the floating dashboard and in **AI dashboard** |
| Error review | Every 50 verified rounds of the current champion, a review separates systematic errors from random variation |
| Training | When enough new evaluable rounds are stored, the existing controller starts training if automatic training is on |

An evaluation fails verification if its model trained on that round, if its round was not stored before the prediction was made, if its outcome or a right-or-wrong mark disagrees with stored history, or if its result was recorded before the prediction. Reviews also check that a prediction's inputs match the results stored before its round. Failed rows stay stored but are left out of reviews. Equal chances learns nothing, so it may score any round.

**How a review decides.** Review *k* of one champion tests accuracy against equal chances and calibration for each target, plus four measured error causes, at the level 0.02 / (*k* (*k* + 1)). Repeated reviews would otherwise find a false "systematic" error sooner or later. With these levels, all reviews of one champion together raise a false alarm at most 2% of the time, their share of the champion's 5% error budget (see Phase 6C). A review covers the newest 1,000 verified rounds at most. Model properties that do not depend on chance, such as too few training rounds, are listed separately.

Reviews are kept permanently in `learning_events` and survive restarts and backups. Simulated sessions write to `<database>.simulation.sqlite3`, so their feedback never mixes with recorded history.

```powershell
.\.venv\Scripts\python.exe -m wingo_ai_research verify-feedback --db PATH
```

It prints the checks and every review, and exits with 1 if any evaluation fails. `learning-status` and the **Error analysis** export now include the same results.

## Phase 6B adaptive learning and model improvement

Each training cycle adapts its models to stored history, using only simulations that passed verification and rounds before its test block. All 19 model types, the 618 features and every stored record are kept.

| Capability | How it works |
| --- | --- |
| Learning from verified errors | Tuning changes only for a systematic error that passed a statistical test on verified evaluations ending before the test block: the newest champion review, or the last test block at 0.05 divided by the number of models. Otherwise the usual search runs |
| Feature reselection | Each cycle selects features again from all 618, and the record lists the features each model added or removed |
| Training window | A change-point check on the training rounds limits the window to the rounds since a change; a verified distribution change also tries a shorter window |
| Degradation and drift | Early checks of number shares and of the champion's losses run at every 50 new rounds; check *j* of a champion uses 0.01 / (*j* (*j* + 1)) for each, stored once so a restart never repeats it. A verified review that finds systematic errors also starts an early cycle. The last 50 rounds stay unseen until they are tested |
| Hyperparameters, ensembles, recalibration | Searched on tuning folds of the training rounds. Ensembles are weighted on held-back training rounds. Raw, temperature and shrinkage calibration are compared every cycle |
| Incremental learning | A model continues from its previous version when the result is identical to a full refit and no slower |
| Retraining and champion–challenger | A challenger replaces the champion only if it beats both the champion and equal chances on the untouched test block |
| Checkpoints and rollback | Every version is stored with its checkpoint digest. The previous champion returns automatically once later rounds favour it by a likelihood ratio of at least 100 for each alternative (20 before Phase 6C), or manually from **AI dashboard** |

**Not every error is learnable.** In a fair game most incorrect predictions are chance. Untested model properties, such as a colour that was never predicted, never change tuning. When no model shows a statistically meaningful improvement, equal chances stays the champion.

**No validation outcome reaches training.** Training, tuning, feature selection and the evidence for error learning all end before the test block, and the cycle stops with an error if anything would cross it. A test confirms it: changing every outcome in a test block leaves every trained model and setting identical.

**Complete input snapshots.** Each prediction stores all 618 input values and their digest. Reviews and `verify-feedback` rebuild the inputs from the history stored when the prediction was made, so a late backfill does not count against it, and compare all 618. A prediction whose inputs differ is left out of reviews. Snapshots from an older feature catalogue are reported as unverifiable.

**AI dashboard**, `learning-status` and the Markdown report show what the latest cycle adapted and why.

## Phase 6C integrated performance and reliability monitoring

The **AI dashboard** brings training, optimization, error analysis and model performance together with the health of the data and the computer. Its metrics describe offline simulations on stored rounds. All 19 model types, the 618 features, every stored record, rollback and restart recovery are kept.

| Capability | How it works |
| --- | --- |
| Health and reliability tab | Cards for database integrity, backups, resources, feature verification, feedback verification and the error budget; a list of notifications; the health of all 19 model types (status, latest version, verified rounds, accuracy, log loss against chance, calibration, verdict); and the champion's error budget |
| Automatic refresh | After every import, including one by another program that the one-minute history check finds, and after every finished training cycle, the open dashboard reloads by itself |
| Historical accuracy, calibration, training history | Unchanged tabs: **Accuracy**, **Performance history**, **Confusion & calibration**, **Training dashboard**, **Training** and **Optimization** |
| Database integrity | Page check, reference check, an origin for every result, and append-only protection of every learning table. It runs once at start, then again after a change at most every 10 minutes, because it reads the whole file |
| Backups and resources | Age and readability of the newest backup; processors, memory, free disk space beside the database, GPU, the app's memory, and the chosen training limits with the last job's measured use |
| Notifications | Problems appear in the dashboard and in the control panel of the main window. Nothing is changed automatically: a damaged champion checkpoint is reported here and restored by the existing rollback |
| Exports | **Export report** now holds the complete learning history: every event with its details, early checks, reviews, model versions, training jobs, what each cycle adapted and the error budget of every champion. **Export diagnostics** writes `diagnostics.json` and `diagnostics.md` with the full health check, versions and table sizes, without pairing secrets or result rows |

**One shared error budget per champion.** Four kinds of automatic check can raise an alarm about a champion by chance. Together they may do so at most 5% of the time, however long it stays champion:

| Check | Share | Level of check *j* |
| --- | --- | --- |
| Checkpoint error reviews | 2% | 0.02 / (*j* (*j* + 1)) |
| Early checks of number shares (drift) | 1% | 0.01 / (*j* (*j* + 1)) |
| Early checks of the champion's losses | 1% | 0.01 / (*j* (*j* + 1)) |
| Automatic rollback | 1% | the fallback must fit later rounds 100 times better per alternative |

The sum of 1 / (*j* (*j* + 1)) over all *j* is 1, so no number of checks exceeds a share. Each early check is stored when it runs and is never repeated, also after a restart. A new champion, after a promotion or a rollback, starts with a new budget. Reviews stored before Phase 6C were tested at the former 0.05 / (*k* (*k* + 1)); they count at the level they used, and the dashboard shows the resulting upper bound for that champion. Promotions keep their own control: cycle *c* tests at 0.05 / (*c* (*c* + 1)).

```powershell
.\.venv\Scripts\python.exe -m wingo_ai_research health --db PATH
.\.venv\Scripts\python.exe -m wingo_ai_research diagnostics --db PATH --output-dir .\exports
```

`health` runs every check at once, prints the report and exits with 1 when it finds a problem. `learning-status` includes the health status and the error budget.

## Phase 7 integration, compatibility and desktop packages

Version 0.7.0 completes the integration of the earlier phases and prepares the desktop packages. The extension reads only a page the user opens and chooses to send. It never clicks or places anything on a website. The local simulator stays the default source until permission to collect from a real website is confirmed. All 19 model types, the 618 features, automatic self-training, error analysis, model optimization, the floating dashboard and every stored record are kept. The mathematical formula engine follows in Phase 8.

| Area | Change |
| --- | --- |
| Chrome extension and local database | **Chrome collection → Show Chrome extension folder** copies the extension that ships with the app (also in the packaged app) next to the database and opens the folder for Chrome's **Load unpacked**. An unchanged copy is left alone; an older one is replaced as a whole. Pairing, permission and the local receiver are unchanged |
| Page address after a restart | The collection address is restored with its route and query (`…/#/game?type=1`). An address whose query names a token, session, password, signature, key or other credential is still stored without query and fragment |
| Floating dashboard | Shows the overall health (Healthy, Warning, Problem) with the notifications as its tooltip |
| Preferences | A window created without settings, as in the tests, no longer reads or writes the user's real preferences |
| Pattern Analysis | The order and window selectors stay readable at the narrowest window size |
| macOS resources | Available memory is read on macOS as well, so the health check shows it |
| History layouts | Extension 0.6.0 reads HTML tables and repeated DIV rows, with colour from text or visual indicators (dots), configurable selectors and column order, and per-reason diagnostics. A colour read from dots is kept only when the number confirms it. See [the extension guide](chrome_extension/README.md#history-layouts-version-060) |
| Packages | Windows EXE and macOS APP with all modelling libraries, so all 19 model types work in the packaged app; see [Desktop packages](#desktop-packages-windows-exe-and-macos-app) |

Python 3.11, 3.12 and 3.13 are supported. Chrome 116 or newer is needed for the extension.

## Selected Features v4 Research Preview

Choose **Display mode → Research Preview · Selected Features v4** on the main or
floating desktop dashboard. The paired Chrome floating panel follows this shared
workspace setting. Preview uses the saved `selected_features-v4` checkpoint; if
it is unavailable, the panel explains that rather than substituting a model.

Both interfaces read the same immutable, prospective forecast: upcoming period,
independent colour, Big/Small and number choices, their model probabilities,
model version, last resolved prediction and actual, wrong streaks, and the last
10 issued predictions. These probabilities are **unvalidated model estimates**,
not measured accuracy or a guarantee. Ties are labelled. Colour means the exact
label, including Red + Violet and Green + Violet.

Each fresh original received through the collector issues and commits the next
forecast before displaying it. Duplicate batches do not change it. Results match
only originals from the same source and game received after the forecast was
stored. Importing old results never creates prospective wins. Preview history
starts empty; offline evaluations do not populate it. After 30 seconds a stored
forecast remains visible with an **Expired** label until fresh history arrives.
Stale history, insufficient consecutive source history, or a missing checkpoint
shows a waiting reason. No scores are invented to fill missing data.

Wrong-streak minimum, maximum and average use completed nonzero runs of wrong
resolved forecasts for this model, source and game. Current is the trailing run
of resolved forecasts. Unobserved period gaps break runs. An em dash means there
is not yet an observation, including no completed run for the historical metrics.
The last 10 issued rows retain pending and expired forecasts as well as outcomes.

Preview does not change the champion, promotion rules, statistical checks or
automatic training preferences. All 19 registered model types remain available
to the existing training and validation pipeline. Available saved model
checkpoints also receive prospective background evaluations; unavailable or
ineligible checkpoints do not produce fabricated records. Preview evaluations
live in separate append-only tables and never count as champion evidence.

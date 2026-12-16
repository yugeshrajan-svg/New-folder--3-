# Phase 2 historical research report

Database: `C:\Users\acer\AppData\Local\Packages\PythonSoftwareFoundation.Python.3.13_qbz5n2kfra8p0\LocalCache\Local\WinGo AI Research\history.sqlite3`

Actual stored records: **123**. New records in this import: **0**. Duplicate rows rejected in this import: **123**. Conflicts skipped: **0**.

Missing interior numeric periods: **35**. Contiguous segments: **5**. Observed adjacent pairs: **118**.

Ordering basis: **period**. Verified event chronology: **False**. No missing outcomes were filled in.

Source snapshot: `C:\Users\acer\Desktop\New folder (3)\reports\phase2\source_backups\wingo_history_ef3d983b7f12cf8374b4416341ca20bf720bd8944f1d04be9c819ed152f299b4.csv`

SHA-256: `ef3d983b7f12cf8374b4416341ca20bf720bd8944f1d04be9c819ed152f299b4`

Valid rows: 123; invalid rows: 0; classification mismatches: 0 against the explicitly declared standard-0-9 profile. The original file was not edited or deleted.

## Frequency distributions

| Number | Count | Sample share |
| --- | ---: | ---: |
| 0 | 12 | 9.76% |
| 1 | 11 | 8.94% |
| 2 | 11 | 8.94% |
| 3 | 13 | 10.57% |
| 4 | 11 | 8.94% |
| 5 | 13 | 10.57% |
| 6 | 19 | 15.45% |
| 7 | 6 | 4.88% |
| 8 | 18 | 14.63% |
| 9 | 9 | 7.32% |

colour: red=59, green=39, violet=0, red+violet=12, green+violet=13.

colour_membership: red=71, green=52, violet=25.

size: small=58, big=65.

Hot (most observed): [6] at 19 each; cold (least observed): [7] at 6 each. These are historical counts, not recommendations.

Longest colour-label streak: 5. Longest size streak: 7. Colour ABAB windows: 8; AABB windows: 4. Windows overlap, with A and B distinct, and never cross a gap.

Transition tables in report.json contain observed counts and conditional sample proportions. Unsupported rows contain null values. They are not verified future prediction probabilities.

## Statistical checks

- number_uniform_chi_square: performed; p=0.2824556006339454; Holm-adjusted p=0.8473668019018363.
- size_fair_binomial: performed; p=0.588688063091152; Holm-adjusted p=1.0.
- segmented_size_runs: performed; p=0.7776812330672442; Holm-adjusted p=1.0.

Failure to reject these limited null hypotheses does not prove randomness. Sample selection, missing history, and limited test power remain constraints.

## Model preparation and random references

Past-only feature rows: **98**; predictor columns: **38**; warm-up exclusions: **25**. Features and targets are exported separately. Fold boundaries are chronological/proxy-ordered, with no shuffling or fitted model.

- Uniform random number: 8/98 correct (8.16%); 90 incorrect, all saved to SQLite.
- Uniform random colour: 21/98 correct (21.43%); 77 incorrect, all saved to SQLite.
- Uniform random size: 49/98 correct (50.00%); 49 incorrect, all saved to SQLite.

Seed: 1729. These are actual seeded retrospective random-reference results, not trained-model accuracy or future outcome probabilities.

## Remaining issues

- No trained prediction model has been developed; Phase 3 has not started.
- Tests of selected null hypotheses cannot establish randomness or future predictability.
- The supplied sample may be incomplete or selected; findings describe observed history.
- Verified event chronology is unavailable. Numeric periods are an explicit proxy; collection timestamps were not treated as event times.
- 35 interior numeric periods are missing; none were imputed.

Phase 2 research operations are implemented. Phase 3 was not started. Automated test results and source-specific limitations are documented in VALIDATION.md.

## Automated verification

- 359 Python tests passed, including all Phase 1 regressions.
- 14 JavaScript extension tests passed.
- Ruff lint/format and dependency checks passed.
- Final Windows package smoke check is recorded in VALIDATION.md.

Source copies and the untouched Downloads original share SHA-256 `ef3d983b7f12cf8374b4416341ca20bf720bd8944f1d04be9c819ed152f299b4`. See `data/source_manifest.json`.

Final Windows build and frozen statistical/ledger smoke checks: **passed**. The latest SQLite backup passed integrity checking and contains all 123 results and 294 saved reference predictions.

**Phase 2 is complete. Phase 3 has not started.** Verified event chronology remains unavailable; no event timestamps or missing results were fabricated.

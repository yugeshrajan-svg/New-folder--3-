# Phase 3 — Existing Feature Engineering Audit and Verification

**Scope:** read-only audit of the existing 618-feature engine, run entirely against the isolated research database copy (`...\scratchpad\phase2_dev\history.sqlite3`, re-verified this phase: `PRAGMA quick_check` → `ok`, 2,214 `results` rows, identical to production). No production write occurred. No model was retrained, retuned or promoted. No champion changed. No UI code changed. The feature engine itself was not rebuilt.

**Bottom line:** zero confirmed defects in production code. All four independent verification passes (catalogue/availability/redundancy/relevance; brute-force reconstruction + leakage; model-checkpoint feature usage + partition reconciliation; flake root-cause) agree with each other and with the existing, already-passing test suite. Two real gaps were found — neither is a code defect — and one premise in the request needed correcting. Details below, numbered to match the original 12 items.

---

## 1–5. Catalogue audit, availability, variance, window preservation

- **618 features confirmed**, unique names, `CATALOGUE_VERSION = cc3566017263e89f` unchanged from Phase 2. All 8 feature groups (`previous_results`, `rolling_shares`, `recurrence`, `transitions`, `pattern_rates`, `distribution`, `hot_cold`, `streaks`) and all 6 context levels (5, 10, 20, 50, 100, 500) present, matching `feature_engine.py`'s `CATALOGUE`.
- A full (2,214 × 618) feature matrix was built from every one of the 72 continuous segments.
- **93 features have `available_rows == 0`.** These are *exactly* the 93 features whose `window == 500` (set-equality verified both directions) — no continuous segment in the current history reaches 500 rows (longest segment is 209 rounds). This is the window-500 preservation case the request explicitly asked to protect: **all 93 window-500 features are still defined in the catalogue and still computed correctly as `NaN`/blank** by `feature_engine.py`'s `_blank()` convention; they simply have no eligible training rows yet, by design, not by bug. They will populate automatically once a continuous segment reaches 500 rounds — nothing needs to change in code for that.
- **15 more features are zero-variance despite having data**, all structurally explained, none a defect:
  - `share_exact_colour_violet_w{5,10,20,50,100}` and `after_last_exact_colour_violet_w{5,10,20,50,100}` — violet is a rare colour category; at small/medium windows its share is frequently the same degenerate value across the dataset.
  - `cold_count_w5`, `last_number_is_cold_w5` — a pigeonhole effect at window 5 with 10 possible numbers.
  - `distinct_numbers_w100` — saturates at the same value once the window reliably contains most of the 10 possible numbers.
- **114 redundant feature pairs** (|r| > 0.95, pairwise-complete correlation):
  - **15 pairs** are the structural `lag_N_member_red` vs. `lag_N_member_green` anti-correlation (r = exactly −1.0) at lags 1–10 — a direct consequence of the game's deterministic number→colour mapping, not noise.
  - **~15 pairs** are `share_number_X_w5` vs. `share_exact_colour_Y_w5` at r = 1.0 — same root cause: specific numbers map 1:1 onto specific colour labels, so their rolling shares are mathematically identical.
  - **The remaining ~84 pairs** are mostly `streak_*_w5` vs. the same streak statistic at larger windows (r = 1.0) — because real streak lengths in this dataset rarely exceed 5, the window-5 and larger-window versions of the same streak feature are numerically identical in practice. This is a property of the current data size, not a code defect; it would decorrelate on its own if a much longer streak ever occurred.
  - None of these redundancies lost information that was ever usable — `feature_selection.prepare` already de-duplicates via its own selection methods (mutual information / importance / RFE / PCA) when building a model's feature subset.

## 6. Leakage and segmentation testing

All four sub-checks pass, independently reconstructed from scratch (not reusing `feature_engine.py`'s own code):

- **Current-result leakage** (mutating record *t* itself): 923 mutations tested across all 72 segments, **0 violations**.
- **Future-data leakage** (mutating records after *t*): 923 mutations tested, **0 violations**.
- **Source mixing**: traced to `research_sequence.py:124-129` (`build_sequence` breaks the segment id whenever `record.data_source != previous.data_source`) and confirmed that `self_learning.py:200-209`'s `training_sequence()` never overrides the default `break_on_source_change=True`. The real isolated database has only one `data_source` value, so this branch could not be exercised on real data; a synthetic 2-source test against the live `build_sequence` confirmed the split happens at exactly the right record. **PASS.**
- **Missing periods**: same file, `gap = period_distance(...) != 1`. Real data has 72 segments / 71 gap boundaries / 3,161 missing periods, matching Phase 2's figures exactly. A synthetic 3-period-gap test confirmed the split and the missing-period count are both correct. **PASS.**
- Every real call site of `compute_features`/`compute_codes` (grep-confirmed across 12 files: `evaluation.py`, `feature_engine.py`, `feature_report.py`, `feature_store.py`, `feature_verification.py`, `features.py`, `feedback_verification.py`, `learning_models.py`, `learning_report.py`, `pattern_analysis.py`, `pattern_windows.py`, `research_preview.py`, `round_estimates.py`, `statistics.py`) computes features per-segment, never on a flattened multi-segment sequence — so this segmentation guarantee protects every place features are actually computed, not just a hypothetical path.

Independent reconstruction totals: **603,012 cell comparisons against the real `feature_engine.py` output, 0 discrepancies**, after fixing two bugs *in the verification script itself* (not production code): a raw-numeric-vs-label type mismatch for `lag_1_number`, and a string/int label-type mismatch in `after_last_*`/`pair_size_*` lookups. Both are documented here explicitly so they are not mistaken for production defects — **zero production defects were found in `feature_engine.py` by this audit.**

## 7. `selected_features` and newer model versions — **premise correction**

The request asked to investigate `selected_features-v4`. **The newest version in the database is actually v9, not v4** — v4 is mid-history. The current production-relevant version is:

- **`selected_features-v9`** (`features=3, penalty=1000`) uses exactly 3 features: `after_last_number_0_w5`, `longest_streak_size_w5`, `rate_ABBB_size_w5`.
- **`logistic_regression-v5`** (method `f_test`, the newest version of that family) independently converges on the **identical 3-feature set**. This cross-family convergence is worth flagging for Phase 4 — two differently-trained model families landing on the same 3 features suggests these are the features actually carrying whatever weak signal exists in the data, but 3 features is a very small, possibly overfit selection for a dataset this size; it merits scrutiny before any retraining decision, not blind trust.
- No other family (`bayesian`, `equal_chances`, `frequency`, `markov_1`, `markov_2`, `online`, `size_pattern`, `weighted_ensemble`) carries feature-selection state — they use fixed statistical/table-based logic, not a learned feature subset.
- **Checkpoint-to-catalogue consistency check (new, this phase):** every one of the 40 stored (feature, label) references across all 14 checkpoints with selection state — spanning `logistic_regression-v1` through `v5` and `selected_features-v1` through `v9` — was checked against the **current** live `CATALOGUE` by base feature name and, where applicable, label value. **All 40 resolve correctly; zero stale or renamed references.** This check is now also a permanent regression test (see item 12) so future catalogue changes that would silently break an old checkpoint's feature mapping are caught automatically.

## 8. Statistical feature relevance, per target, with multiple-comparison correction

Method: Kruskal–Wallis H-test (features are non-normal count/share/entropy values, so this is more appropriate than ANOVA), with Benjamini–Hochberg FDR correction applied **separately for each target** (number, colour, size), exactly as requested.

- 512 of 618 features were testable (106 excluded: the 93 window-500-NaN features plus the ~13 zero-variance ones that have no variation to test).
- At q < 0.05: **number = 2 significant, colour = 2 significant, size = 2 significant**, versus roughly 25.6 expected by chance alone at this testable-feature count. **Fewer significant features than chance predicts** — reassuring, not a sign of exploitable signal or leakage.
- The *same two* features are significant across all three targets: `share_exact_colour_violet_w50` and `after_last_exact_colour_violet_w50`. Given violet's rarity and the small number of available rows at window 50 (569 of 2,214), this reads as a **small-sample statistical artifact**, not a real predictive relationship — flagged explicitly so it is not mistaken for a finding worth acting on.
- **Holdout awareness during this analysis:** no `dataset_partitions` table exists anywhere in the isolated copy (see item 9), so this relevance computation used the **full 2,214 rows with no holdout carve-out**. That is stated here plainly rather than implied — if a prospective holdout is established in Phase 4, this relevance analysis should be rerun on the training-eligible rows only.

## 9. Chronological validation and prospective holdout protection — **a real gap, not a pass**

- `dataset_governance.py` already contains the mechanism (`reserve_prospective_holdout`, `assert_not_used_for_tuning`, a `dataset_partitions` table) built and tested in Phase 2B — and `tests/test_dataset_governance.py::test_reserve_prospective_holdout_and_guard_detects_overlap` confirms the guard function itself correctly **detects** an overlap when one is deliberately introduced.
- **However: `GovernanceStore.exists() == False` on the isolated copy.** No `dataset_quarantine`, `feature_quality_exclusions`, `prediction_exclusions`, or `dataset_partitions` table has ever been created there, in production, or anywhere else checked this phase. **No holdout range has ever actually been reserved.** Phase 2B's own report script only ever called the in-memory `compute_quarantine_decisions` — it never called `persist_partition` or `reserve_prospective_holdout`.
- Conclusion: the protection mechanism **exists and works when exercised**, but **has never been exercised**. This is an operational gap to close before Phase 4 does any real feature-selection or tuning work — not a verified safeguard currently in force. Recommendation: call `reserve_prospective_holdout` with an explicit cutoff period before any Phase 4 model-selection or hyperparameter work begins, and have that work call `assert_not_used_for_tuning` against it.

## 10. The recurring training-session recovery test failure

Investigated in depth: traced the full path `stop_button → stop_session() → _send_training_control("shutdown")` (`CONTROL_STATES["shutdown"] = "recoverable"`) through `start_button → start_session() → start_collection() → TrainingController.run(manual=False, recover=...)`, confirming `recover=True` is correctly computed and passed, and that `TrainingFile.claim(recover=True, ...)` correctly sets `recovery_of`. Found and reviewed all four `"failed"`-write sites in `training_worker.py` (lines 261, 336, 355, 409); each guards a distinct, legitimate exception path.

**Could not reproduce the failure at all this session**: 6/6 isolated runs, 8/8 runs of the full test file, and a full 793-test regression run (21m20s) all passed — in direct tension with Phase 2B's earlier claim of "3/3 deterministic reproduction via `git stash`." Both claims are reported honestly rather than reconciled by assumption: this looks like a genuinely intermittent, timing-sensitive flake (heartbeat/polling timing vs. OS scheduling, disk I/O, or a GC pause during `learning.train()`), not a deterministic code defect.

**Verdict: plausible-but-unconfirmed environment/timing artifact.** Per the explicit instruction to fix only confirmed defects, **no code or test change was made** for this item. Recommendation for Phase 4: before relying on this test's current behavior, capture `TrainingFile.latest()["result"]["message"]` at the moment of failure (currently discarded by the test) so a recurrence produces real exception text instead of just a boolean failure.

## 11. Exact partition, training/validation/holdout, and prediction-exclusion membership counts

Reproduced the Phase 2B ledger exactly against the isolated copy, with no discrepancy:

| Source | Total rows | Flagged | Comparable |
|---|---|---|---|
| Historical simulation | 13,066 | 5,121 | 7,945 |
| Live preview ledger (unvalidated) | 4,190 | 1,267 | 2,923 |

- Cross-check (`sql_grouped` vs. `per_row` independent computation): `reproduced=7,945, unverifiable=0, differs=5,121` on both sides — **agrees exactly.**
- One combined disposition table: **17,256 evaluated rows = 6,388 excluded + 10,868 eligible** — sums cleanly, no discrepancy.
- Quarantine: **0 of 2,214** historical periods quarantined, consistent with Phase 2B.
- Continuous sequences: 72 segments, 2,214 total rounds — unchanged from Phase 2B.
- **Train/validation/test/prospective-holdout membership counts**: cannot be reported as persisted partition membership, because (per item 9) no `dataset_partitions` row has ever been written anywhere — there is no persisted split to count. The only real partition-like figures that exist are the quarantine/exclusion counts above.

## 12. New regression tests and defect fixes

**No code defect was fixed.** All four independent verification passes found zero confirmed production defects — only two bugs in one fork's own *throwaway verification script* (explicitly not production code; see item 6), an unconfirmed/unreproducible test flake (item 10, left alone per instruction), and several data-driven statistical/structural observations (items 1–5, 8) that are correctly explained by design, not bugs.

Before adding anything, the existing suite was reviewed for what it already covers, to avoid duplicating tests that already protect these invariants:

- `tests/test_feature_engine.py` already has `test_engine_matches_the_literal_reference`, `test_future_results_never_change_earlier_features` (covers future-leakage *and*, by checking row `cut` itself is unchanged when only `numbers[cut:]` is mutated with `cut` itself included, a form of current-result stability), `test_previous_results_do_change_features`, `test_partial_calculation_equals_full_calculation`, `test_catalogue_is_fixed_unique_and_covers_every_group` (618-feature fixity), `test_features_are_blank_exactly_until_enough_history_exists` (window blanking), `test_dataset_features_need_no_more_history_than_the_level`, `test_shared_columns_agree_with_phase_2_features`, `test_empty_segment`.
- `tests/test_research_sequence.py` already has `test_gap_starts_new_segment_and_large_gap_is_not_materialized` and `test_different_source_sequences_are_separated_conservatively`, covering exactly the segmentation behaviour item 6 re-verified.
- `tests/test_dataset_governance.py::test_reserve_prospective_holdout_and_guard_detects_overlap` already proves the holdout guard itself works when exercised (item 9's gap is that it has never *been* exercised, which is an operational step for Phase 4, not a missing test).

**One new regression test was added**, directly motivated by this audit and not previously covered by anything above: `tests/test_feature_engine.py::test_persisted_feature_references_resolve_against_the_current_catalogue`. It locks in that every (feature, label) reference the live engine's `learning_models.column_name()` can produce resolves against the current `CATALOGUE`, and — critically — that the check itself actually fails on a stale/renamed reference (verified with two explicit negative cases: an unknown feature name and an unknown label for a real feature). This directly operationalizes the manual cross-check performed in item 7 (all 40 real stored checkpoint references resolve) as a permanent, automatic guard against future catalogue renames silently breaking an old checkpoint's stored feature selection.

`tests/test_feature_engine.py` was re-run standalone after the change: **12 passed, 0 failed.**

---

## Full regression suite

Full suite re-run after adding the one new test (item 12): **794 passed, 0 failed, 1 warning (pytest cache permission notice, pre-existing and harmless), 21m09s.** That is 793 (Phase 2B's baseline) + 1 new test, with **the previously-intermittent `test_stopping_saves_training_and_the_next_session_continues_it` passing on this run too** — consistent with item 10's conclusion that this is a non-deterministic timing artifact rather than a reliably-reproducible defect, and in tension with Phase 2B's earlier "3/3 deterministic reproduction" claim. Both data points are reported here rather than reconciled by assumption. Zero regressions were introduced by this phase's one test addition.

## Preservation confirmation

- **618 features**: confirmed present, unique, unchanged (`CATALOGUE_VERSION = cc3566017263e89f`), including all 93 currently-unavailable window-500 features, which remain fully defined and will populate automatically once history grows long enough — no code change was made or needed to "preserve" them, since nothing in this audit touched the catalogue.
- **19 model families**: confirmed in code (`learning_models.FAMILIES`). Of these, only **10 have any checkpointed rows** in the isolated database today (`frequency` 9, `markov_1` 9, `markov_2` 9, `selected_features` 9, `size_pattern` 9, `bayesian` 6, `logistic_regression` 5, `online` 5, `weighted_ensemble` 5, `equal_chances` 1 = **67 total**, matching the expected figure exactly). The other **9 families (`catboost`, `extra_trees`, `gradient_boosting`, `gru`, `lightgbm`, `lstm`, `random_forest`, `stacking_ensemble`, `xgboost`) are defined in code but have zero trained checkpoints** — this nuance is worth keeping in mind for the "67 checkpoints preserved" framing: all 67 that exist are intact, but 9 of the 19 families have never actually produced one.
- **67 checkpoints**: all present and accounted for by the breakdown above; none modified, retrained, retuned or promoted at any point in this phase.
- **All historical data**: isolated copy re-verified at the start of this phase (`PRAGMA quick_check` → `ok`, 2,214 rows, identical to production); no write of any kind was made to it or to the real production database during this phase.
- **No production write, no retraining, no champion change, no UI change**: confirmed by review of every action taken this phase — all four forks and all work in this session operated exclusively against the isolated copy and read-only queries; no call to anything in `model_registry.py`/`self_learning.py` that trains, promotes or mutates a checkpoint was made.

## Readiness for Phase 4

Feature engineering itself is in good shape: no confirmed defects, strong existing and now-strengthened test coverage, and every structural oddity in the data (window-500 emptiness, violet-rarity artifacts, streak-window redundancy) is explained rather than mysterious. Two things should be resolved **before** Phase 4 does any real model-selection, tuning or retraining work, not during it:

1. **Establish the prospective holdout for real** (item 9) — call `reserve_prospective_holdout` with an explicit cutoff before any feature-selection or hyperparameter decision is made, and have that work call `assert_not_used_for_tuning` against it. Right now there is no enforced boundary at all.
2. **Treat the `selected_features-v9`/`logistic_regression-v5` 3-feature convergence (item 7) with caution**, not as confirmation — it may indicate real signal, or it may indicate both selection procedures are overfitting to the same small-sample artifact given only 3 features are kept. Worth a dedicated check (e.g. stability under bootstrap resampling) before leaning on it.

Everything else — the 93 window-500 features, the redundant-pair structure, the mildly-significant violet-w50 features, and the unresolved-but-unreproducible training-recovery flake — is reported for awareness, not blocking.

**This phase stops here, as instructed**: no production database write, no model retraining/retuning/promotion, no champion change, no UI redesign, and Phase 4 has not been started.

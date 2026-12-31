# Phases 5–8 (combined) — Evaluation, Streaks, Automatic Learning, Pipeline, Performance

Isolated research copy only; no production write; no model retrained, retuned or promoted; no champion changed; no UI redesign. All four work streams reused existing, already-tested infrastructure rather than rebuilding it.

## Existing functionality verified

- **Model evaluation**: `model_streaks.streak_report()` already groups predictions into identical-period cohorts and separates historical-simulation from live-preview scoring — this is exactly what item 1 asked for; it did not need to be built.
- **Streak calculation**: `model_streaks.describe()` already computes every requested field (streak min/max/average for both verdicts, current streak, evaluated/comparable counts, accuracy) and already breaks a run correctly on verdict change, model/version change, or a period gap.
- **Session gating, leakage safety, dashboard sync, estimate expiry**: all six prediction-pipeline sub-items (item 5) were reconfirmed against existing code and existing tests, unchanged since Phase 2B's acceptance.
- **Automatic retraining, checkpoint versioning, duplicate-job prevention, error feedback**: all confirmed correct via existing code and existing tests, including under real thread concurrency (`test_training_worker.py`).
- **Model-comparison engine** (`self_learning.compare()`): reviewed directly — paired log-loss comparison with a t-distribution lower bound, minimum-gain and minimum-odds-ratio gates — structurally sound.

## Confirmed bugs fixed

**None, this milestone.** All four work streams found zero confirmed defects in production code. (Phase 4B's one defect-driven change — wiring holdout enforcement into `self_learning.py`/`dataset_governance.py` — was already made and reported; nothing further was changed here.) One theoretical, unobserved gap was noted and explicitly left unfixed per "repair only confirmed defects": true OS-level concurrent `train()` calls bypassing `TrainingFile.claim()` are untested at the checkpoint-versioning layer, but `claim()` is the only real entry point the app uses, so this is not a confirmed defect — just a note for future awareness.

## Model performance

**67/67 checkpoints evaluated**, grouped into 15 identical-period cohorts spanning Historical simulation (13,066 rows) and Live preview ledger (4,190 scored + 74 pending). 9 checkpoint/channel pairs had too little data (brief version transitions) and are reported **"waiting for data," not failed.**

**No model beats the equal_chances baseline with statistical support.** 291 binomial tests (model vs. equal_chances, same cohort, n≥30 both sides) were run; 36 showed raw p<0.05, but **0/291 survive Benjamini-Hochberg FDR correction** (necessary since many compared models share near-duplicate accuracy within one cohort). This is independent confirmation, not an assumption, that the system's actual validated champion — still `equal_chances-v1` — has never been legitimately beaten. **No increase in prediction accuracy is claimed anywhere in this report.**

**Three distinct entities, kept separate as required:**
| Role | Current value |
|---|---|
| Validated champion | `equal_chances-v1` (unchanged — nothing has beaten it) |
| Newest trained checkpoint per family | e.g. `selected_features-v9`, `logistic_regression-v5` (trained through period `20261220100050618`) |
| Research-preview model | `selected_features-v4` — **deliberately hardcoded** in `research_preview.py`, explicitly documented as prospective/unvalidated and isolated from champion evidence |

This resolves the Phase 3 "v4 vs. v9" question definitively: v4 is an intentional pin for the preview surface, not a bug or stale reference.

**Genuinely prospective evaluation**: none exists yet. Phase 4B's "live" holdout reservation has `held_count=0` — no period in the database falls after its cutoff. All figures above are historical-simulation or live-preview (pre-reservation) data, labeled as such; no prospective result has been invented.

## Streak comparison

Full per-checkpoint, per-target table: `scratchpad/phase5_8/streaks_performance/streak_report.csv` (816 rows across all eligible checkpoints × 3 targets). Spot-checked for internal consistency — e.g. the champion `equal_chances-v1`: 0.1089 accuracy over 1,526 comparable rounds, correctly tracking the 1/10 chance baseline for the `number` target. Streak-breaking logic was checked for a theoretical gap (a session interruption with no period gap incorrectly bridging a streak) and found **not to be a defect**: streak continuity and evaluation validity are already two separate, correctly-maintained concerns (`Observation.comparable` handles the latter).

## Automatic learning verification

All 7 sub-items (triggers, newly-eligible-record handling, checkpoint versioning, interrupted-training resumption, error feedback, duplicate-job prevention, holdout enforcement) reconfirmed via existing tests; sanity re-run of the relevant test functions: **28 passed, 0 failed (8m16s)**. The interrupted-training flake's Phase 3 verdict ("plausible-but-unconfirmed timing artifact, not a confirmed defect") stands unchanged — it did not reproduce in this session's re-run either.

## Prediction pipeline verification

All 6 sub-items reconfirmed (leakage safety, session gating at all 4 real call sites, stop/reconnect/missing-period/date-rollover via dedicated existing tests, desktop/floating dashboard sharing one state source with no separate copies to desync, expired-estimate clearing, and the architectural separation between `round_estimates.py` (champion-backed) and `research_preview.py` (explicitly unvalidated)). Targeted re-run: **92 passed, 0 failed (145.55s)**. Phase 4B's governance/holdout addition was confirmed, by grep, to have zero coupling with this pipeline.

## Performance

Measured, not guessed — no change made, since nothing crossed a threshold worth the risk:
- Full-dataset feature computation: **0.72s for 2,214 rows** (~3,056 rows/sec).
- Hot joins in `model_streaks.py`/`feedback_verification.py`: all already index-covered (50ms / 5.7ms / 3.8ms for the 13,066 / 4,190 / 2,214-row joins respectively).
- One full `SelfLearning.train()` cycle on a synthetic fixture: **11.35s** — the dominant real cost, but it's the expected cost of fitting the full 19-family roster each cycle, not a fixable, isolated hotspot.

## Test results

Each fork ran its own targeted tests clean (streak/performance: existing suite untouched; model evaluation: no code changed; automatic learning: 28/28; prediction pipeline: 92/92). **No source file was changed in this combined milestone** beyond what Phase 4B already made and reported, so the full-suite run is not repeated here — Phase 4B's **795/795** full-suite result (20m25s) remains the current, valid baseline.

## Remaining limitations

- No model currently beats chance; the system's only validated output is the equal-chances baseline. This is a property of the data (a fair RNG game), not a defect in any of the audited code.
- No genuinely prospective evaluation exists yet — the holdout has 0 members so far; this will only become meaningful once new periods are collected past the reservation cutoff.
- The interrupted-training test remains an unresolved, non-reproducible flake (not a confirmed defect, left alone per instruction).
- One theoretical, unobserved concurrency gap at the checkpoint-versioning layer (noted above), not fixed because it is not a confirmed defect.

## Readiness for UI/UX redesign and production deployment

- **Production migration**: not ready to initiate without separate, explicit approval — this milestone did not touch production, and the central finding (no model beats chance) means there is nothing to migrate that would change real predictions.
- **UI/UX redesign**: no blocking defect was found in the prediction pipeline or dashboards that would need design-level rework first; any redesign work can proceed independently of this governance track whenever requested.
- **Champion change**: not warranted — no evidence supports promoting any model over `equal_chances-v1`.

This combined milestone stops here for approval, per the request: no production write, no promotion, no UI change.

# Phase 4B — Holdout enforcement, discrepancy reconciliation, stability re-check

Builds only on what changed since the initial Phase 4 increment. Isolated research copy only; no production write, no model retrain/promote, no champion change, no UI change.

## 1. Constant-feature statistical discrepancy — reconciled, root cause found

Phase 3 reported 2 features (`share_exact_colour_violet_w50`, `after_last_exact_colour_violet_w50`) as FDR-significant for **all three** targets, framed as a "small-sample artifact." Re-checked directly against the real values (reused `feature_matrix.npy`, no recomputation): both features are **exactly, literally constant** — all 569 available rows equal `0.0`.

Root cause: `scipy.stats.kruskal` on a fully-tied (zero-variance) input does not raise `ValueError` in the installed scipy version — it divides by zero in its tie-correction term, returning `H = inf, p = 0.0`. That is a **computational artifact of the audit's own throwaway relevance script** (`scratchpad/phase3/relevance.py`), not a real statistical finding, and not a production-code defect (that script was never part of `src/wingo_ai_research/`).

Corrected figure, computed by excluding all 15 true zero-variance features before testing (matching the already-correct exclusion list from Phase 3's availability audit): **510 features tested, 0 significant at q<0.05 for number, colour, or size.** This supersedes Phase 3's "2/2/2 significant" headline — the true result is stronger evidence against any exploitable signal than originally reported, not weaker.

## 2. Holdout enforcement — was nowhere, now wired in (backward-compatible)

Verified: before this change, **zero call sites** anywhere in `src/wingo_ai_research/` invoked `assert_not_used_for_tuning` or `reserve_prospective_holdout` outside `dataset_governance.py` itself — the mechanism existed but enforced nothing.

Change made (`self_learning.py`, `dataset_governance.py`):
- Added `DEFAULT_DATASET_VERSION = "live"` constant to `dataset_governance.py`.
- `SelfLearning.__init__` now constructs `self.governance = GovernanceStore(repository)` unconditionally — cheap (no disk I/O until used), and every existing caller is unaffected since nothing changes unless a holdout has actually been reserved.
- `SelfLearning._start()` (the training/tuning entrypoint) now checks, only when `self.governance.exists()` is true, that no training or test-block period falls inside the reserved holdout under `DEFAULT_DATASET_VERSION`; if one does, it raises `LearningError`, in the same style as the existing "Training rounds would overlap the test block" guard right next to it.
- **Fully backward compatible**: production and every existing test fixture has no governance tables, so `exists()` is `False` and behavior is unchanged — confirmed by the full existing `tests/test_self_learning.py` (20/20) and `tests/test_dataset_governance.py` (17/17) passing unmodified.
- Re-reserved the prospective holdout on the isolated copy under the new `DEFAULT_DATASET_VERSION="live"` label (superseding the ad hoc `"phase4_prospective_v1"` label used in the initial increment), cutoff one past the last known period. `held_count=0` today (forward-looking only), 0 violations against the current 2,214 periods.
- **One new regression test added**: `tests/test_self_learning.py::test_training_refuses_periods_inside_a_reserved_prospective_holdout` — reserves a holdout overlapping a synthetic dataset's training/test range and asserts `learning.train()` raises `LearningError` mentioning "holdout"; a sibling assertion confirms the same history trains normally with nothing reserved.
- **Scope note**: `observe()`/scoring is deliberately *not* gated — scoring predictions against held-out future periods is the entire purpose of a prospective holdout; only *training/tuning selection* (`_start`) is gated.

## 3. Feature-selection stability — re-checked with sequence-aware (block) resampling

Phase 4's initial increment bootstrap-resampled individual rows (iid), which does not respect chronological/segment structure. Redone with **block bootstrap**: each of the 72 continuous segments resampled as a whole unit (with replacement), preserving within-segment order.

Result: **0/100 exact 3-feature matches** (same as the row-level check), individual features recurring 41%/11%/10% of the time (row-level check: 36%/17%/12% — consistent). The conclusion is unchanged and now rests on a methodologically appropriate resampling scheme: the `selected_features-v9`/`logistic_regression-v5` 3-feature convergence is **not stable** under resampling, regardless of whether rows or whole segments are resampled — reinforcing that it is most likely small-sample noise, not durable signal.

## 4. Training eligibility, automatic retraining, model comparison — targeted review, no new defects

Bounded code review (not a re-audit — Phases 2B/3 already extensively tested this module; only reviewed for anything the new holdout check or this session's own changes might have disturbed):
- **Training eligibility** (`MIN_TRAINING`, `MIN_TEST`, `plan.level`/`past_results` filtering in `_start`): unchanged by this phase's edit; the new holdout check runs after these, raising a distinct, clearly-worded error rather than interfering with them.
- **Automatic retraining triggers** (`_Fresh`/`_Plan`, `NEW_ROUNDS`/`NEW_SHARE`, "due"/"waiting" states): not touched; already covered by existing passing tests (`test_random_history_keeps_equal_chances_and_test_rounds_are_used_once`'s due/waiting transitions).
- **Model comparison** (`_decide`/`compare`: challenger must beat champion *and* beat the equal-chances baseline *and* be eligible for promotion): reviewed, structurally sound, no defect found.

**No new confirmed defect found in this review.** No source change was made for these three areas beyond the holdout-enforcement addition in item 2.

## Regression

Targeted runs during development: `tests/test_self_learning.py` 20/20 passed; `tests/test_dataset_governance.py` 17/17 passed. Full suite (required because source code changed this phase): **795 passed, 0 failed, 20m25s** — 794 (Phase 3's post-addition baseline) + 1 new test, zero regressions.

## Preservation / standing constraints

19 model families, 67 checkpoints, 618 features, all historical data: untouched (no retrain, no promotion, no champion change — the new test's `learning.train()` calls run only against disposable `tmp_path` fixtures, never the isolated research copy or production). No UI change. Production database: not written to. Isolated copy: only the governance tables (additive, same append-only pattern as `learning_store.py`) and the new holdout reservation were added — `results`/`learning_*` tables untouched.

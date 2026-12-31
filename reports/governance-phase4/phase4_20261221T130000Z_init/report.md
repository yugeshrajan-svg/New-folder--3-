# Phase 4 — Initial increment

**Scope interpretation:** Phase 3's report named two concrete open items for Phase 4 ("Readiness for Phase 4" section). No separate Phase 4 task list was given, so this increment addresses exactly those two, efficiently, reusing all Phase 1–3 results. No source code was modified; no full regression run was needed as a result.

**Scope confirmed, standing constraints unchanged:** isolated research copy only (`...\scratchpad\phase2_dev\history.sqlite3`); no production write; no model retrain/retune/promotion; no champion change; no UI change.

---

## 1. Prospective holdout — established (on the isolated copy)

Previously: the mechanism (`dataset_governance.reserve_prospective_holdout`/`assert_not_used_for_tuning`) existed and was tested, but had never been applied anywhere (Phase 3, item 9).

Action taken, using only the existing, already-tested functions (no new code):
- `GovernanceStore(repo).initialize()` on the isolated copy — created the governance tables there for the first time.
- `reserve_prospective_holdout(store, repo, dataset_version="phase4_prospective_v1", cutoff_period="20261220100051548", feature_catalogue_version=CATALOGUE_VERSION)` — cutoff is one past the last period currently in the isolated copy (`20261220100051547`), so this reserves every period *collected from now on* as untouched holdout. `held_count = 0` today, which is correct: nothing currently in history should be held out yet — this is a forward-looking reservation, not a retrospective one.
- Verified: `assert_not_used_for_tuning(store, "phase4_prospective_v1", <all 2,214 current period ids>)` → 0 violations (nothing currently eligible is wrongly caught). Repeat call is idempotent (`held_count` unchanged on a second call).

**What this does and doesn't mean:** from this point forward, any Phase 4+ feature-selection or tuning code that calls `assert_not_used_for_tuning(store, "phase4_prospective_v1", periods)` before using a period list will be warned if it touches a period collected after `20261220100051548`. **This only protects the isolated research copy**, which is scratch and can be regenerated from production at any time — if that happens, this reservation must be re-applied (one function call, already proven to work). It does **not** touch production, per the standing constraint; applying the same call to production needs explicit approval, not given.

No new test was needed — `test_reserve_prospective_holdout_and_guard_detects_overlap` (existing, Phase 2B) already proves the guard function works correctly; this phase only *used* it for the first time.

## 2. Stability of the `selected_features-v9` / `logistic_regression-v5` 3-feature convergence — checked, result: low stability

Phase 3 flagged that both families converge on the same 3 features but could not confirm whether that reflects real signal or a small-sample artifact (item 7).

Action taken: reused the real production selection function (`learning_models.select_features`, the F-test ranker both families actually use) and the real historical data (via `training_sequence`/`build_rounds`, no new feature computation). Bootstrap-resampled the training rows (with replacement, 100 iterations) at the same context level (5, which is why only window-5 features are ever eligible — `design_columns` restricts candidates to `feature.context <= level`) and limit (3), and counted how often the same 3-feature set reappears.

- On the full current dataset (1,865 rows with `past_results >= 5`), the real selector itself returns `after_last_number_0_w5`, `longest_streak_size_w5`, `rate_ABB_number_w5` — **not an exact match to the stored checkpoint's third feature** (`rate_ABBB_size_w5`). This is expected, not a bug: the stored checkpoint (`training_records: 2045`) was fit on fewer rows than exist today (the database has grown since), so this is a *similar*, not bit-identical, replication — flagged honestly rather than glossed over.
- Across 100 bootstrap resamples of today's larger dataset: **0/100 reproduced the exact 3-feature set**; the individual features recurred only 36%, 17% and 12% of the time respectively.

**Conclusion:** this is independent evidence — not bit-exact confirmation, but methodologically sound — that the F-test selection method both families use is **not highly stable** under resampling at this sample size. This supports Phase 3's caution: the `selected_features-v9`/`logistic_regression-v5` convergence most likely reflects the two methods latching onto the same small-sample noise pattern rather than a durable, real relationship. **Recommendation reinforced, not resolved to a hard conclusion**: do not treat either checkpoint's 3-feature set as confirmed signal; if Phase 4+ ever retrains/retunes these families (which requires separate approval per the standing constraints), re-running selection with more rows or a stability-aware method (e.g. requiring agreement across several resamples before keeping a feature) would be warranted.

No code or test change was needed for this item either — it is a diagnostic finding, not a defect.

---

## Completion checklist (for resuming without repeating work)

- [x] Phase 1–3 complete and reported (`reports/governance-phase2/`, `reports/governance-phase3/`).
- [x] Phase 4, item 1 (prospective holdout): established on isolated copy under `dataset_version="phase4_prospective_v1"`, cutoff `20261220100051548`. **Not yet applied to production** (needs explicit approval if ever required there).
- [x] Phase 4, item 2 (3-feature stability check): done, result = low stability, reinforces Phase 3's caution. No action beyond reporting.
- [ ] Nothing else is currently open from Phase 3's recommendations.
- No source file was changed this phase; no new test was added; no regression run was required (efficiency mode: targeted-only, full suite skipped since nothing changed).

# Phase 2 — Database Cleaning, Organization and Verification

Generated 2026-12-21, read-only against the live production database at
`C:\Users\yuges\AppData\Local\WinGo AI Research\history.sqlite3`. Structured
data backing every number below is in `report.json` in this folder, produced
by `generate_phase2_report.py`'s read-only pass (not hand-written). Full source:
[`reports/governance-phase2/governance_20261221T080731Z_56f09baa/report.json`](report.json).

This report's directory is deliberately **not** `reports/phase2/` — that path
already holds an unrelated, much earlier report from this project's own
internal phase numbering (a 123-record CSV import under a different Windows
account). This is Phase 2 of the ten-phase plan the user gave for this
engagement; `reports/governance-phase2/` avoids colliding with the project's
own history.

## 1. Safety record

- A named backup (`reason="pre-phase2"`) of the real production database was
  taken before any work began, via the existing, unmodified `BackupManager`
  (itself SQLite-online-backup-based, so it is transactionally consistent even
  against a live WAL-mode database): `history__acddaff0__20261221T072407917736Z__pre-phase2__...sqlite3`.
- All new code was developed and exercised against an isolated copy made the
  same way (SQLite's own backup API against a `mode=ro` source connection,
  followed by `PRAGMA quick_check` on the result) at a scratch workspace
  outside the repository and outside `%LOCALAPPDATA%`.
- **At the end of this phase, a content-hash comparison confirmed that
  isolated copy is byte-for-byte identical to the current production database**
  across every table that matters (`results`, every `learning_*` table,
  `round_estimates`, `preview_*`, `history_*`, `import_runs`,
  `result_provenance`, `conflict_records`): same row counts, and an
  order-independent XOR digest of a canonical per-row hash matches exactly,
  table by table, with zero mismatches. `PRAGMA integrity_check` returns `ok`
  and `PRAGMA foreign_key_check` returns zero violations on both. This is
  beyond row counts, per the required verification standard.
- **No write of any kind was made to the real production database or its
  sidecars (`history.features.sqlite3`, `history.training.sqlite3`) at any
  point in this phase.** Every new table (`research_sessions`,
  `dataset_quarantine`, `feature_quality_exclusions`, `prediction_exclusions`,
  `dataset_partitions`) exists only in test fixtures and the isolated
  scratch copy. Applying them to production, and any quarantine decision
  this report computes, awaits explicit approval.
- No model was retrained, retuned, or promoted. No checkpoint was altered.
  The UI was not touched.

## 2. Comprehensive data audit (`dataset_governance.audit_database`)

Over all 2,214 stored historical results:

| Check | Result |
| --- | --- |
| Conflicting period ids (confirmed defect) | **0** |
| Numeric aliases (confirmed defect) | **0** |
| `PRAGMA integrity_check` | `ok` |
| `PRAGMA foreign_key_check` violations | **0** |
| Duplicate rows within the stored history (flag, not a defect) | 0 |
| Missing interior periods (flag; gap-aware, not necessarily an error) | 3,161, across many short gaps |
| Unquantified date/series boundaries | 2 |

No confirmed, independently-reproducible data defect exists in the stored
historical results. The missing-period count is a *flag*, not a defect: the
feature engine and `dataset_audit.audit_periods` already treat a gap as a
legitimate warm-up reset, consistent with normal collection interruptions
(a browser tab closed, the collector restarted, a date/series boundary) —
exactly the pattern `sessions.py`'s interruption tracking (section 5) now
makes explicit and queryable going forward, instead of only inferred after
the fact from period gaps.

## 3. Quarantine layer (computed, not applied)

`dataset_governance.compute_quarantine_decisions` evaluated all 2,214 periods
under ruleset `v1-conflicts-only` (its only rule: a period whose stored rows
disagree on the result is untrustworthy and excluded; a period with repeated,
*agreeing* rows is not). **0 periods were quarantined.** The stored history
contains no internally conflicting period, so quarantine has nothing to do
here today — but the layer itself, and its regression tests covering
conflict detection, duplicate tolerance, reversibility (a new ruleset version
never touches an older one's rows) and reproducibility, are in place for
when a future import does introduce one.

This decision was computed only; it has not been written to the production
database (see §1).

## 4. Resolving the 5,121 / 4,176 / 322 / 132 production-audit figures

`quality_reconciliation.reconcile` reruns `model_streaks._streams`'s existing
classification with an additive per-row log (nothing about the classification
itself changed — see §7 for the regression proof) and reports true unique-row
counts instead of the original aggregate `Counter`, which could overlap.

**Historical simulation** (13,066 evaluated predictions):

| Finding | Distinct predictions |
| --- | ---: |
| Flagged by *something* | 5,121 |
| Comparable (none of the reasons below apply) | 7,945 |
| — archived inputs differ from a fresh rebuild | 5,121 |
| — training-cutoff or historical-timing violation | 4,176 |
| — both of the above, on the same prediction | 4,176 |

**All 4,176 "historical timing" flags are a strict subset of the 5,121
"archived ininputs differ" flags.** The true number of *distinct* affected
predictions is **5,121**, not the ~9,300 a naive sum of the two headline
figures would suggest.

**Live preview ledger** (4,190 evaluated forecasts, explicitly unvalidated
even before this work): flagged 1,267 of 4,190; 945 timing, 322 archived-input
differences, 132 issued-before-checkpoint — and again, all 132 are a subset
of the 322, so the true unique count there is 322, not 454.

Every one of the 5,443 "archived inputs differ" cases (5,121 + 322), with no
exception, is a `value_mismatch` at the digest level (never a shape mismatch,
a missing catalogue version, or a missing archived digest) — ruling out a
catalogue-version bug or a corrupted/partial archive as the cause.

## 5. Backfill root cause (verified by point-in-time reconstruction)

Requirement: *"Verify the backfill root cause by reconstructing the original
feature inputs using only records available at prediction issuance time"* and
*"separate legitimate backfill-related changes from genuine feature-calculation
errors and timing violations."*

A new `feedback_verification.kind_of_difference()` classifies every
"differs" case by the *pattern* of the mismatch between the archived
618-value snapshot and a strict reconstruction that only ever uses rows whose
own `imported_at` predates the prediction:

| Pattern | Meaning | Historical sim. | Live preview |
| --- | --- | ---: | ---: |
| `warmup_extension` | Archived had `NaN` (incomplete warm-up); rebuild now has a real value — a later import connected what were two separate runs | 325 | 0 |
| `context_retraction` | Archived had a real value; the strict rebuild now has `NaN` | 4,796 | 322 |
| `value_revision` | Both sides had a real number, and it changed | **0** | **0** |
| `mixed` | Neither pattern alone explains it | 0 | 0 |

**Zero occurrences of `value_revision` in either stream.** There is no
evidence anywhere in this dataset of a feature value that was correctly
computed, archived, and then silently changed. Every "differs" case is a
pattern of missing/extra context, not a corrupted or incorrectly-calculated
value.

`context_retraction` dominates (4,796 of 5,121), which is the *opposite* of
ordinary warm-up extension and needed a direct manual reconstruction to
explain. One representative case (period `20261219100052269`,
`equal_chances-v1`, predicted `2026-12-19T18:54:31`): the round itself was
imported into `results` at essentially the same instant as its own
prediction, but **every one of the 243 periods in its feature-window
reach has an `imported_at` timestamp 10–14 hours later** (`2026-12-20
04:20`–`08:23`) — a single bulk backfill batch re-imported a huge span of
surrounding history the next day. The live predictor plainly had that prior
context available in real time (the archived snapshot has 525 real,
non-`NaN` values); the strict audit, which treats a period as "available"
only once its own `imported_at` row exists, excludes essentially the whole
window and rebuilds it as all-`NaN`.

**Conclusion:** the dominant "differs" pattern is a backfill-timestamp
artifact of how `imported_at` gets (re-)written during a bulk historical
import, not a feature-calculation error and not evidence of future-data
leakage into a prediction. It is, if anything, the audit being *more*
conservative than reality, not less. This is now a documented, root-caused
finding rather than an open question.

## 6. The 451-prediction cross-check discrepancy (documented, unresolved — do not use for model qualification)

`quality_reconciliation.cross_check` runs the existing, independently-coded
`feedback_verification.verify_features` (SQL-grouped) against the per-row
path above, over the same `learning_predictions` rows:

| | reproduced | unverifiable | differs |
| --- | ---: | ---: | ---: |
| SQL-grouped (`verify_features`) | 7,494 | 0 | **5,572** |
| Per-row (`model_streaks._streams`) | 7,945 | 0 | **5,121** |

**They disagree by 451 predictions, and `agrees: false`.** Root cause,
confirmed by direct SQL investigation: 1,443 snapshot groups exist where up
to 10 predictions from different training cycles share one identical
archived feature snapshot (same `feature_list`, `features_sha256`,
`catalogue_values`) but carry 10 *distinct* `predicted_at` timestamps.
`feature_snapshots()`/`verify_features` groups by the snapshot and passes
every member's timestamp into one `feature_checks` call, which — by
design, for a different, legitimate reason — takes "the worst outcome
across all states." If even one member's state is judged `differs`, the
*entire group of up to 10* is marked `differs`, even for members that,
judged individually by their own single timestamp, would be `reproduced`.
The per-row path (used throughout this report) evaluates each prediction
by its own timestamp alone and does not inherit a group-mate's verdict.

**This is a known, documented issue. The per-row figure (5,121, which
independently matches the original production-audit figure exactly) is the
accurate count. The SQL-grouped `verify_features` result (5,572) over-counts
by 451 and must not be used to qualify or disqualify a model until the
grouping behavior in `feature_snapshots()`/`verify_features` is corrected.**
No fix was made to that function in this phase — it is load-bearing,
unrelated code outside Phase 2's scope, and a fix was deliberately deferred
rather than risked here.

## 7. New code, and its regression-safety proof

Three new append-only modules, same conventions as the existing
`learning_store.py` (trigger-enforced permanence, idempotency keys with a
`RAISE(IGNORE)` no-replace trigger rather than a UNIQUE-constraint error):

- **`sessions.py`** — `research_sessions` event log (`opened`, `heartbeat`,
  `batch`, `interruption_detected`, `closed`), explicit UUID session ids,
  a configurable heartbeat threshold (`DEFAULT_HEARTBEAT_TIMEOUT = 10
  minutes`, overridable per call — never hardcoded), idempotent event
  delivery, and `is_active()`/`reconcile_interruptions()` derived purely from
  the latest event (never a separately-mutated flag, so a crash can never
  leave it stale). **8 new tests**, covering: active/inactive transitions,
  a configurable (non-default) heartbeat threshold, idempotent batch retry,
  idempotent interruption reconciliation, app-restart recovery of a session
  left open with no explicit close, multi-session listing, and a
  missing-period/duplicate/conflict summary.
- **`dataset_governance.py`** — the three separated exclusion layers
  (`dataset_quarantine` for raw results, `feature_quality_exclusions` for
  archived-feature verdicts, `prediction_exclusions` for evaluation
  eligibility — never conflated, per the amendment), `dataset_partitions`
  (exact period-id membership, a membership digest, a dataset fingerprint
  reusing `evaluation._fingerprint`, the feature catalogue version, and
  scope identity — not just a range), `reserve_prospective_holdout()` and
  `assert_not_used_for_tuning()`. **17 new tests**, covering: conflict vs.
  duplicate detection, reversible/versioned quarantine, idempotent reruns,
  reproducibility, append-only enforcement, `audit_database` on both clean
  and gapped history, exclusion-table idempotency, exact-membership
  round-tripping, partition reproducibility, and the holdout guard
  correctly allowing a disjoint train set while catching an overlapping one.
- **`quality_reconciliation.py`** — §4–6 above. **5 new tests**: the pure
  row-aggregation logic (a two-flag row counts once per flag, not as two
  rows; co-occurrence is not invented where it does not exist; comparable
  rows never pollute flag counts) plus two tests against a real, trained
  `SelfLearning` store (every evidence stream reports a consistent total,
  and `cross_check` agrees when every snapshot is untouched).

Two existing, already-reviewed modules were extended, **additively only**:

- **`feedback_verification.py`** — added `diagnose()` (sub-reason detail for
  a "differs"/"unverifiable" verdict: no catalogue version, no archived
  digest, shape mismatch, digest mismatch, etc.) and `kind_of_difference()`
  (§5). Both are optional, additional outputs of `feature_checks()`
  (new `diagnostics=`/`difference_kinds=` parameters, default `None` — every
  existing caller is unaffected because it never passes them). One real bug
  was found and fixed while verifying `kind_of_difference()` against real
  data: `.all()` was being applied across the *entire* feature array instead
  of across only the differing positions, so it always returned `"mixed"`.
  Fixed, and reconfirmed with a real single-row reconstruction before
  trusting the corrected aggregate numbers in §5.
- **`model_streaks.py`** — `_streams()` gained an optional `row_log=` output
  (the per-row list reused throughout this report) and now also carries a
  `prediction_id` and the new diagnosis/difference-kind through to it. Every
  new parameter defaults to `None`/absent; the existing `quality` Counter
  this module already returns is untouched.

**Regression proof:** `tests/test_feedback_verification.py` and
`tests/test_model_streaks.py` (the two modules extended above) were re-run
after every single edit in this phase — 12 tests, 12 passing, every time,
with no new failures introduced at any step.

## 8. Testing — true baseline, reconfirmed

`pytest --collect-only` was run directly (not assumed): **752 tests**
collected, matching the Phase 1 figure independently. The full suite was
then actually run, not merely collected, which the "752" figure alone had
not covered:

- **750 passing**
- **1 known, deterministic, pre-existing failure** (`test_monitoring.py::
  test_ai_dashboard_shows_health_and_refreshes_after_imports_and_training`
  — a UI tab-order assertion broken by the "Add Phases 3-7" commit's
  `_page("Model streaks")` insertion before `_page("Health and reliability")`;
  out of scope under "do not redesign the UI")
- **1 known, flaky, pre-existing test**
  (`test_research_workflow.py::test_stopping_saves_training_and_the_next_
  session_continues_it` — a timing-sensitive background-training-worker
  test; reproduced as pass/fail/pass across repeated runs in this sandbox)

This is this phase's verified baseline. Every targeted re-run after an edit
in this phase reproduced exactly this baseline, plus the new tests below,
with zero new regressions.

**30 new tests added** (17 + 8 + 5, §7). The complete suite, including all
new tests, was run once more at the end of this phase (1,188 seconds):
**781 passed, 1 failed, 782 total.** The one failure is the same known,
pre-existing `test_monitoring.py` tab-order defect from §8 — confirmed
identical to the baseline, not a new regression. The previously-flaky
`test_research_workflow.py` test passed on this run, consistent with it
being timing-sensitive rather than consistently broken. 750 baseline-passing
+ 30 new + 1 previously-flaky-now-passing = 781; 752 baseline total + 30 new
= 782. **Zero new regressions.**

## 9. Model and feature preservation (reconfirmed by direct inspection, not assumed)

| | Found |
| --- | --- |
| Base model families (`learning_models.FAMILIES`) | 6 — `equal_chances`, `frequency`, `markov_1`, `markov_2`, `selected_features`, `size_pattern` |
| Advanced model families (`model_registry.ADVANCED`) | 13 — `bayesian`, `catboost`, `extra_trees`, `gradient_boosting`, `gru`, `lightgbm`, `logistic_regression`, `lstm`, `online`, `random_forest`, `stacking_ensemble`, `weighted_ensemble`, `xgboost` (includes the 2 ensembles) |
| **Total families** | **19** — matches the cited figure exactly |
| Feature catalogue size (`feature_engine.CATALOGUE`) | **618** — matches the cited figure exactly |
| Feature catalogue version | `cc3566017263e89f` |
| Stored checkpoints (`learning_models` rows) | 67, across 10 of the 19 families actually trained so far |
| `selected_features-v4` | **present**, `checkpoint_sha256 = 388254e22b436724373e8f5bd95c29d7f50e62ba4801317eb0d9b437c6aecff2` |

No model was retrained, retuned, or promoted at any point in this phase. No
checkpoint row was altered (the new exclusion tables only reference
`model_id`/`period_id`/`prediction_id`; they never write to
`learning_models`).

## 10. Dataset membership, exclusions and continuous sequences

Over the full 2,214-record history, evaluated through the governance layer
(figures from `report.json`, this phase's isolated-copy smoke run — not yet
applied to production, per §1/§3):

- **Verified training-eligible records**: 2,214 of 2,214 stored results carry
  no confirmed defect and are not quarantined (0 quarantined).
- **Feature-quality exclusions recorded** (archived snapshot not reproducible
  from a fresh rebuild, §4–5): 5,443 prediction-level entries (5,121
  historical simulation + 322 live preview) — these mark a *prediction's*
  evaluation as non-comparable; the underlying historical result stays fully
  intact and training-eligible in every case, per the required separation.
- **Prediction-evaluation exclusions recorded** (training cutoff, timing,
  issued-before-checkpoint — independent of feature-reconstruction findings):
  17,256 entries across both evidence streams (every evaluated prediction
  gets one row, comparable or not, so this table is a complete ledger, not
  only a list of problems).
- **Usable continuous sequences**: unchanged from the existing, reused
  `dataset_audit.audit_periods`/`research_sequence.build_sequence` gap logic
  — 3,161 missing interior periods across many short gaps (§2), each one a
  legitimate warm-up reset, not a defect.

## 11. What remains before this phase is fully closed out

- **Live wiring not yet done, by deliberate choice.** `sessions.py` is
  complete and independently tested (§7), but it is **not yet wired into**
  `collection.py`'s `CollectionBridge`, `integration.py`'s commit path,
  `round_estimates.py`/`research_preview.py`'s active-estimate checks, or the
  `main_window.py` construction site. Those touch the live collection
  thread, authentication, and the one UI-adjacent constructor call this
  plan always scoped as acceptable — but none of that can be exercised
  end-to-end in this environment (no live Chrome-extension collection
  session to drive it), and the user's own instructions ask for care before
  any production-adjacent change. Wiring it in without that kind of
  end-to-end check felt like the wrong risk to take under this phase's own
  safety rules, so it is reported here as the explicit next step rather than
  rushed in.
- **Quarantine, exclusion and partition tables exist only in the isolated
  copy and in test fixtures.** Applying them to the real production database
  requires the explicit approval this phase's instructions ask for before
  any such migration.
- **`feature_snapshots()`/`verify_features`'s grouping behavior** (§6) is a
  known, now-documented defect in existing, load-bearing code, deliberately
  left unfixed in this phase as out of scope; Phase 3+ should not use its
  "differs" count for model qualification until it is corrected.

## 12. Explicit confirmations

- No model was retrained, retuned, or promoted.
- No write was made to the real production database or its sidecars.
- The UI was not redesigned (the one acceptable future touch — two
  constructor keyword arguments at `main_window.py:1930` — was not made
  either, per §11).
- All 19 model families, all 67 stored checkpoints (including
  `selected_features-v4`), and all 618 catalogue features are confirmed
  present and unchanged.
- Every original historical record and every original prediction is
  unchanged: content-hash-verified identical, table by table, between the
  live production database and the isolated copy this phase worked against.

**This report stops here and awaits approval before any production
migration**, per the original Phase 2 instructions and the most recent
follow-up message's closing line.

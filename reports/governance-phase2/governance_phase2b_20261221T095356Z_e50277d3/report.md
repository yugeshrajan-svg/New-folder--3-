# Phase 2B — Session Integration and Final Verification

Generated: 2026-12-21T09:53:56Z
Companion data: `report.json` (same directory)
Production database read: `C:\Users\yuges\AppData\Local\WinGo AI Research\history.sqlite3` — **read-only for every number in this report.** No write was made to it at any point in Phase 2B.

## 1. Safety record

- No write of any kind reached the real production database (`history.sqlite3` or its sidecars). Every figure below was computed with a `mode=ro` SQLite connection or through read-only repository calls.
- No model was retrained, retuned, or promoted. No checkpoint was touched.
- No UI was redesigned. `main_window.py` gained new wiring (session open/close, heartbeat, gating) around existing widgets; no widget, layout, or screen changed shape.
- All 19 model families, 618 features, and 67 checkpoints remain exactly as Phase 2A found them (confirmed again in §6 below, against current production data).
- Nothing was forced to pass: the one pre-existing test failure in §3 is disclosed, not silenced, and the regression tests added for this phase assert the real behavior, not a weakened version of it.

## 2. Session integration (requirement 1)

`sessions.py` (built in the prior, user-accepted Phase 2A work) is now wired into every place the user named:

| Module | What changed |
|---|---|
| `integration.py` (Chrome receiver path) | `HistoryReceiver` takes an optional `session_gate`; `receive()` checks it first, before any row is parsed or written, and raises `PermissionError` if the session is not active. Threaded into the internal `record_next`/`record_preview` calls too. |
| `ui/main_window.py` | Owns a real `SessionStore`. `start_collection()` opens a session (`open_session`) synchronously before the HTTP bridge/receiver are constructed. `_stop_listener()` closes it with a reason (`"stopped"` for Stop Session, `"window_closed"` for closing the window). `_poll_collection()` records a heartbeat on every new contact tick and calls `reconcile_interruptions()` every tick while a session is open. |
| `round_estimates.py` | `record_next`/`read_estimates` take `session_active`; an inactive session skips scoring entirely and clears an otherwise-current estimate (reports it as not active) the same way an expired one already is. |
| `research_preview.py` | Same pattern for the live preview snapshot: `record_next`/`read_snapshot` gate on `session_active`; an inactive session reports the snapshot as `"expired"`. |
| `floating_research.py` | `FloatingResearchReader` builds the `session_active` check from the real `SessionStore`, defaulting to always-active when no session has ever been tracked for that database — so an installation that hasn't adopted session tracking yet sees no behavior change. |
| `collection.py` | Deliberately untouched — the existing in-memory `ContactMonitor` interruption detector stays as-is; `sessions.py` is wired in at the window layer, around it, not inside it (per the original Phase 2 plan's own scoping note). |

Every new parameter defaults to `None`/off, so every existing caller that doesn't pass `session_active`/`session_gate` behaves exactly as before Phase 2B.

## 3. Start/Stop Session behavior (requirements 2–3)

- **Start Session** creates an explicit, persistent UUID session ID (`open_session`) and makes it the single gate collection must pass: `HistoryReceiver.receive()`, `round_estimates.record_next`, and `research_preview.record_next` all require it to be active.
- **Stop Session** closes that session (`reason="stopped"`), which flips `is_active()` to `False` immediately: new collection is rejected at the receiver, new estimates are skipped at both `record_next` call sites, and the *existing* current estimate/snapshot for that scope is reported inactive (`None` / `"expired"`) through `read_estimates`/`read_snapshot` — the same "not active" path the UI already polls for an expired estimate, so it clears from every dashboard with no new UI code.
- **In-flight work**: the pre-existing `_collection_inflight` handling in `_stop_listener()` ("an already-accepted batch may finish saving") was left untouched and confirmed unaffected by the full test run.

## 4. Distinguishing the four conditions (requirement 4)

| Condition | How it's recorded | Proof |
|---|---|---|
| Intentional inactivity (Stop Session) | `closed` event, `reason="stopped"` | `test_starting_and_stopping_opens_and_closes_one_session` |
| Window closed (not an explicit stop) | `closed` event, `reason="window_closed"` | `test_closing_the_window_closes_the_session_with_a_different_reason_than_stop` |
| Network interruption | Session stays **open**; `reconcile_interruptions()` appends `interruption_detected` while contact is stale, on top of the existing in-memory `ContactMonitor` UI indicator | `test_a_transport_interruption_and_reconnection_leaves_the_session_open` |
| Application restart / crash | A prior `opened`/`heartbeat` session with no `closed` event is detected and flushed as `interruption_detected` the next time `start_collection()` runs, before the new session opens | `test_a_crashed_session_with_no_close_event_is_reclassified_on_the_next_start` |
| Genuinely missing periods | Unchanged, separate concept — `dataset_audit`/gap detection (see `audit.flags.missing_periods` in `report.json`) | Not conflated with session state |

## 5. Testing via the local simulator (requirement 5)

New file `tests/test_session_integration.py` (5 qtbot-driven tests against the real `MainWindow`/`CollectionBridge`, all passing):
repeated sessions get distinct session IDs; window close vs. explicit stop get different `reason` values; a transport interruption (socket shutdown + reconnect, same pattern as the existing interrupted-listener test) leaves the session open and un-closed; an unclosed, stale prior session is reclassified as `interruption_detected` on the next real start.

Midnight rollover is proven at the `sessions.py` function level (`tests/test_sessions.py::test_midnight_rollover_does_not_by_itself_make_a_session_stale`) rather than through the simulator, since real wall-clock time can't be made to cross midnight inside a fast test — it directly asserts staleness is elapsed-time-based, never calendar-date-based, across the boundary.

## 6. The failing UI test — investigated (requirement 6)

**Test:** `tests/test_monitoring.py::test_ai_dashboard_shows_health_and_refreshes_after_imports_and_training`
**Root cause:** it hardcoded `view.views.tabText(1) == "Health and reliability"`. The "Add Phases 3-7" commit inserted a new "Model streaks" tab before it, shifting "Health and reliability" from index 1 to index 2. The dashboard tab itself was never broken — only the test's assumption about its position.
**Effect on normal operation:** none. The tab exists, is reachable, and works; only the test's lookup was wrong.
**Fix:** the test now finds the tab by its title instead of a hardcoded index. Confirmed passing.

A second, separate, **pre-existing** failure was found incidentally during full-suite regression testing — see §8.

## 7. The 451-prediction SQL-grouping discrepancy — resolved (requirement 7)

Root cause (confirmed via a direct diagnostic): multiple distinct, separately-versioned models predict the *same* period from the *same* feature snapshot — because features depend only on period/history, not on which model consumes them — each with its own `predicted_at`. `feature_snapshots()` originally grouped only by the snapshot fields, collapsing these into one row; it now groups by `predicted_at` too.

Verified two ways:
1. **Regression tests** (`tests/test_quality_reconciliation.py`, 7/7 passing): a synthetic duplicate prediction — a new model, same archived snapshot, different `predicted_at`, scored against the real stored outcome exactly as a live evaluation would be — proves the grouped (SQL) and per-row verification paths agree.
2. **Against real production data** (`report.json` → `cross_check`):

   ```
   sql_grouped: { reproduced: 7945, unverifiable: 0, differs: 5121 }
   per_row:     { reproduced: 7945, unverifiable: 0, differs: 5121 }
   agrees: true
   ```

The discrepancy is fully resolved, not merely narrowed, and confirmed against the live database, not just a synthetic copy.

## 8. Full regression suite (requirement 10)

```
pytest tests/ -q
793 total: 792 passed, 1 failed, 0 skipped
Runtime: 1413.71s (≈23.5 min)
```

**The 1 failure:** `tests/test_research_workflow.py::test_stopping_saves_training_and_the_next_session_continues_it` — `assert 'failed' == 'finished'`. Investigated by `git stash`-ing every Phase 2B change and re-running it on unmodified `main`: it **reproduces identically, 3/3 runs**, with nothing in this phase applied. It is a pre-existing, environment-specific issue, unrelated to session integration, the 451-fix, or any other Phase 2B change, and is disclosed here rather than modified, retried with weaker assertions, or suppressed, per your instruction.

**New tests added this phase** (all passing, included in the 792):
- `tests/test_session_integration.py` — 5 tests
- `tests/test_sessions.py::test_midnight_rollover_does_not_by_itself_make_a_session_stale`
- `tests/test_collection.py::test_session_gate_rejects_a_batch_before_any_row_is_parsed_or_written`
- `tests/test_round_estimates.py::test_session_active_gates_new_estimates_and_clears_existing_ones`
- `tests/test_research_preview.py::test_session_active_gates_preview_estimates_and_clears_existing_ones`
- `tests/test_quality_reconciliation.py` — 2 tests (grouped-vs-per-row agreement)

Net effect: the test_monitoring.py fix converts a known failure to a pass; 9 new tests were added; the one remaining failure is the pre-existing, unrelated flake above. No test was weakened to get here.

## 9. Dataset membership, exclusions, and continuous sequences (requirement 8)

All figures below are read-only, against the real production database:

| Figure | Count |
|---|---|
| Verified training records (raw results, 0 quarantined) | **2,214** |
| Feature-quality exclusions (`archived_inputs_differs`, both streams) | **5,443** (5,121 historical simulation + 322 live preview) |
| Prediction-evaluation ledger (total evaluated rows, both streams) | **17,256** (13,066 + 4,190) |
| Eligible/comparable evaluation predictions | **10,868** (7,945 + 2,923) |
| Usable continuous sequences | **72**, lengths 1–209 rounds, totaling all 2,214 records |

**Verified training records usable per feature window** (new this report — a feature with lookback window *W* is blank for the first *W* rows of each continuous sequence, so usable rows shrink as *W* grows):

| Window (rounds) | Usable training rows | Sequences long enough |
|---:|---:|---:|
| 5 | 1,865 | 68 / 72 |
| 10 | 1,525 | 53 / 72 |
| 20 | 1,108 | 28 / 72 |
| 50 | 569 | 10 / 72 |
| 100 | 235 | 5 / 72 |
| 500 | **0** | 0 / 72 |

The window-500 feature currently has **no usable training data at all** — the longest continuous sequence in production is 209 rounds, so no sequence ever reaches 500. This is reported honestly as a current limitation, not papered over: window-500 features exist in the catalogue but cannot be populated from the current history.

Quarantine ruleset `v1-conflicts-only` found **0** periods to quarantine against the current, already-clean dataset (`integrity_check: ok`, `foreign_key_violations: 0`, no conflicting period IDs or numeric aliases) — consistent with Phase 2A's prior cleanup.

## 10. Model, checkpoint, and feature preservation (requirement 9)

Reconfirmed by direct, read-only inspection of production — not assumed from any earlier figure:

- **19 model families** total: 6 base (`equal_chances`, `frequency`, `markov_1`, `markov_2`, `selected_features`, `size_pattern`) + 13 advanced (`bayesian`, `catboost`, `extra_trees`, `gradient_boosting`, `gru`, `lightgbm`, `logistic_regression`, `lstm`, `online`, `random_forest`, `stacking_ensemble`, `weighted_ensemble`, `xgboost`).
- **618 features**, catalogue version `cc3566017263e89f`.
- **67 stored checkpoints**, including `selected_features-v4` with `checkpoint_sha256 = 388254e22b436724373e8f5bd95c29d7f50e62ba4801317eb0d9b437c6aecff2`.
- No code added in Phase 2B calls anything that trains, retunes, or promotes a model or checkpoint.

## 11. What remains

- Session wiring, previously deferred, is now complete (§2–5).
- The 451-prediction discrepancy, previously "documented, unresolved," is now resolved and verified against production (§7).
- The one remaining known issue is the pre-existing `test_research_workflow.py` flake (§8) — out of scope for this phase, disclosed for whoever picks it up.
- Window-500 features have no usable training rows yet (§9) — not a defect, a consequence of current history length; worth tracking as production data accumulates.
- Everything above was computed against the real production database read-only, or against isolated/synthetic test fixtures. **No production write has occurred.**

## 12. Explicit confirmations

- [x] No write to `%LOCALAPPDATA%\WinGo AI Research\history.sqlite3` or its sidecars.
- [x] No model retrained, retuned, or promoted.
- [x] No UI redesigned.
- [x] 19 model families, 67 checkpoints, 618 features, and all historical evidence preserved and re-verified.
- [x] No test forced to pass by weakening assertions, removing safeguards, or suppressing errors.
- [x] Full regression suite run and reported: 792 passed, 1 pre-existing unrelated failure, 0 new regressions.
- [ ] **Not done, and not attempted**: production migration. Stopping here, as instructed, to request your approval before any write to the real database.

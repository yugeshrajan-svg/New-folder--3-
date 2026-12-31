# Phase 10 — Final Release Preparation

Date: 2026-12-21
Scope: items 1–9 of the Phase 10 instruction. No write to the production database beyond the explicitly-requested backup, and no replacement of the installed application — both await separate explicit approval.

## 1. Chrome extension JavaScript test suite

Node.js was not previously available in this environment. Installed via `winget install --id OpenJS.NodeJS.LTS` (Node 26.15.1 / npm 11.21.3) specifically to satisfy this requirement.

Running `node --test tests/` in `chrome_extension/` surfaced one confirmed, reproducible regression from the Phase 9 UI redesign:

- **Defect**: the new theme-toggle button (`panel-ui.js`) shared the CSS class `wingo-toggle` with the pre-existing collapse-toggle button. Because the theme button was rendered first in the header markup, the test fixture's `querySelector(".wingo-toggle")` matched the wrong button, breaking the "real floating panel isolates history, collapses, expires and stops cleanly" test.
- **Fix**: removed `wingo-toggle` from the theme button's class list; extended the CSS rule to `.wingo-toggle, .wingo-theme-toggle`.
- **Result**: 56/56 tests pass (was 55/56).

No other JS defects found. Two of the 56 tests spawn real headless Chrome against local fixtures and were exercised, not skipped.

## 2. Screenshot capture and inspection

Captured all six desktop pages (Dashboard, AI Models, Training, Streak Analysis, History, Settings) and both floating dashboards (standalone + Chrome popup/content panel) in dark and light themes — 14 desktop PNGs plus 4 Chrome-extension PNGs, all visually inspected.

Found and fixed three UI defects this way:

1. **Duplicate navigation**: the native `QTabWidget` tab bar was never hidden after the Phase 9 nav rail was added, so Qt's own elided tab labels remained visible above the nav rail on every page. Fixed with `self.tabs.tabBar().setVisible(False)`.
2. **Light-theme prediction cards stuck dark**: the COLOUR/SIZE/NUMBER prediction cards and "Recent rounds" chips kept dark-navy styling in light theme, because `PredictionCards.set_theme()` and `RecentNumbers.display(..., dark)` existed but were never wired to `MainWindow.set_app_theme`. Fixed by adding `RoundSummary.set_theme(dark)`, which re-renders both using the cached records, and calling it from `set_app_theme`.
3. **Transient blank-gap artifact**: on some page transitions away from Dashboard/History, the old `self.summary` card area's height stayed stale for a non-deterministic number of event-loop cycles, leaving a visible gap. Fixed by forcing `self.workspace.layout().activate()` + `updateGeometry()` at the end of `_workspace_changed`, making the layout settle on the same frame as the visibility change.

The floating dashboard's own independent theme toggle (right-click menu) was confirmed already correct and untouched — it is intentionally separate from the main window's theme.

## 3. Functional verification

Verified via the existing automated suite plus direct scripted checks:
- Navigation: all 6 nav-rail targets switch tabs correctly; native tab bar confirmed hidden with no test depending on it.
- Session controls, model comparisons, training status, streak reporting: covered by the 39 targeted UI tests (`test_ui.py`, `test_feature_ui.py`, `test_pattern_ui.py`, `test_research_preview.py`, `test_floating_dashboard.py`), all passing.
- Theme persistence: verified end-to-end with a disposable `QSettings` instance simulating an app restart — light-theme selection is restored and reapplied to prediction cards/chips correctly.
- Estimate expiry: unchanged from Phase 9, covered by `test_research_preview.py` (all passing).

## 4. Windows application and Chrome extension packages (isolated build)

Built via the existing `scripts/build_release.py` → `dist/release/` (separate from the dev `.venv` and the installed production app):

- `WinGoAIResearch-0.7.2-windows-x64.zip` — SHA-256 `d8f518372640f946924b6fa5fc5c4cba0e10792f798412dbcc8b98e6d2ef49b2`
- `wingo-ai-research-chrome-extension-0.7.2.zip` — SHA-256 `43475e1c81727c2ba11873353feffcbb3fa1640bb6549aec34031b383b8e6738`

Both at `dist/release/` in the repository working tree.

## 5. Packaged executable verification

- `scripts/check_frozen.py` (temporary/throwaway data only) — **PASS**: CSV/JSON import, export, backup, timezone, bundled extension presence, 19 model types, statistical research, prediction ledger, 618-feature catalogue, GUI startup.
- `scripts/verify_frozen_sync.py --expected-version 0.7.2` (isolated workspace, real `QSettings` backed up/restored around the test) — **PASS**: receiver disconnection detected, process-restart recovery with the same pairing token, exact-batch replay confirmed.

## 6. Production backups, migration and rollback

- Created a fresh, integrity-verified backup of the real production database via the existing `BackupManager` (`python -m wingo_ai_research backup`):
  `history__acddaff0__20261221T155238104018Z__manual__965f9cb197384a368e20a65f4a8083a2.sqlite3`
  — `PRAGMA quick_check` → ok; `results` row count 2214 (matches live); `learning_models` row count 67 (matches live); file size matches live `history.sqlite3` (40,665,088 bytes).
- No schema migration was required — Phase 10 made no database schema changes. `scripts/prepare_sync_release.py` / `deploy_sync_windows.ps1` (atomic directory swap) and `scripts/rollback_sync_windows.ps1` already exist and were reviewed, but **not executed**, per the explicit instruction not to replace the installed application without separate approval.

## 7. Preservation of historical records and catalogues

Independently reconfirmed by direct, read-only inspection (not by trusting the cited figures):

| Item | Cited | Confirmed |
|---|---|---|
| Model families (diagnostics catalogue) | 19 | 19, all `active`/`waiting for data`, none `not installed` |
| Checkpoints (`learning_models` row count) | 67 | 67 |
| Features (`feature_engine.CATALOGUE`) | 618 | 618 |
| Historical results (`results` row count) | — | 2214 (unchanged) |

## 8. Full regression suite

- Isolated single-test reproduction established that `tests/test_research_workflow.py::test_stopping_saves_training_and_the_next_session_continues_it` is a **pre-existing, non-deterministic flaky test**, not a Phase 10 regression: it was run 6 times against the unmodified, last-committed baseline (via `git stash`) and failed 3 of 4 times with the identical assertion (`'failed' != 'recoverable'`/`'finished'`), and 4 of 5 times against this session's changes — matching rates, confirming the flakiness predates this session's edits and is unrelated to them. This matches an existing Phase 3 memory note that independently flagged the same test as an intermittent flake.
- Final full-suite run (after all Phase 10 fixes, clean `--basetemp`): **795 passed, 0 failed, 21m36s**.
- Targeted re-runs after each fix (39 UI tests across 5 files) — all passing throughout.

## 9. Deployment readiness

**Ready to deploy, pending the user's explicit approval.** Nothing in this phase touched the production database beyond the one explicitly-requested, integrity-verified backup, and the installed application was not replaced. No functionality was removed, the validated champion model was not changed, and no claim of improved predictive accuracy is made.

**Known limitations / residual items**:
- `tests/test_research_workflow.py::test_stopping_saves_training_and_the_next_session_continues_it` is flaky (pre-existing, timing-dependent on background-thread job completion under the real `QThreadPool`), independent of this session's changes. Recommend de-flaking in a future phase (e.g. making the test wait on a deterministic signal rather than a fixed `idle()` pump) — out of scope for Phase 10's "fix only confirmed defects."

**Next step requiring separate approval**: running `scripts/deploy_sync_windows.ps1` to replace the installed application, and nothing further to the production database.

## Addendum - v0.7.2 deployment (2026-12-21)

This section supersedes the package hashes in section 4 and corrects sections 2, 3, 6 and 8.

- **Deployed** 2026-12-21T17:01:56Z with `scripts/deploy_sync_windows.ps1`. Receipt, backup and rollback inventory: `local-simulation/deployment-20261221T165026Z/`. Previous install: `WinGoAIResearch.before-sync-b0a4f888139e42feb69d9ae16584b3ed`.
- **Packages were rebuilt before deployment**, because `panel-ui.js` line endings no longer matched the first build. The deployed hashes are app zip `7eb57cf35fec5adc8c5a7e878e805e9fd5ae2740b438ad2af62d430ba105f1d0` and extension zip `d1f9b60263d7ce668bd07a58ebe84c11d655f1003709d51adbae2a5b68eebcb6`.
- **Rollback bundle repaired after deployment**: it was first built with the application nested one folder too deep and without `inventory.json`, so the rollback script would have refused it. All 1,477 files now match the previous install. The rollback script itself has not been run.
- **Data**: after opening the installed app on production, every original row in all three databases is unchanged (2,214 results, 67 checkpoints); integrity check ok. 19 model families, 618 features.
- **Known defect (deployed)**: AI Models, Training and Streak Analysis are blank until the full AI dashboard is opened. The section 2 screenshots missed this because the capture script called `load_learning()` itself.
- **Known defect (deployed)**: on History, the navigation highlights both Dashboard and History.
- **Correction to section 8**: the intermittent test failed 3 of 4 baseline runs, not "6 runs". Every inspected failure recorded `Numeric period aliases '101' and '000101'`, which points to test periods colliding with the simulator's.
- **Not verified**: pairing and live collection in the real Chrome profile; the extension must be reloaded first. Exact extension settings were not captured in the backup.

## Addendum 2 - per-category display build (2026-12-21)

- **Deployed** 2026-12-21T18:02:08Z after the user's approval, still versioned 0.7.2. Receipt, backup and rollback inventory: `local-simulation/deployment-20261221T175927Z/`. Previous install: `WinGoAIResearch.before-sync-404b9d64438f436c8f780e6b03ee0b5d`.
- **Hashes**: app zip `d951765c54d738b1bab5fe814b8d451dc974ec11129e07b51ab75814fc82fac6`, extension zip `49acb7f17539a35dc549fa84e2314de8ee8b6c45f541aaa6f08e802a27d94f7d` (in `dist/sync-0.7.2-categories`).
- **Added**: display mode "One model per category" (colour and size Bayesian, number Big/Small pattern). Unvalidated; the champion is unchanged and no accuracy gain is claimed.
- **Fixed**: the blank AI Models, Training and Streak Analysis pages, and the double navigation highlight.
- **Tests**: 799 of 800 Python tests passed; the known intermittent training test timed out, then passed 3 of 3 alone. Extension 57 of 57. `check_frozen.py` and `verify_frozen_sync.py` passed.
- **Data**: after opening the new build, all original rows in the three databases were unchanged (2,306 results, 67 checkpoints); integrity ok.
- **Not verified**: the new mode on live rounds, and the reloaded extension in the user's Chrome.

## Addendum 3 - self-learning Bayesian, faster predictions, side-by-side test (2026-12-22 local time)

- **Deployed** 2026-12-21T19:03:56Z after the user's approval, still versioned 0.7.2. Receipt, backup and rollback inventory: `local-simulation/deployment-20261221T185639Z/`. Previous install: `WinGoAIResearch.before-sync-d1d66a094ac8445395271995e0c64bee`.
- **Hashes**: app zip `2bef8e6d9def4c2c7de62ec550d09de8c0ce4faed6fdee915f1c07c494d7c83d`, extension zip `cb6fbba4f55b444a7125fb93fcedf5f0ce438b2bc8b19e51eacb9d62adb42c9c` (in `dist/sync-0.7.2-live-bayesian`).
- **Added**: `live_bayesian.py` refits a Bayesian model on all stored rounds after each new result and saves one append-only forecast per round. It now supplies colour and size in the "Bayesian + number model" display; number stays Big/Small pattern. The production display was switched to this mode at the user's request.
- **Added**: `method_comparison.py`, a test of four methods on the same new rounds. Rules were fixed before any round was counted: first 1,000 rounds from the first live forecast, one verdict at the end, clear only at 2.5 standard errors above guessing (5% shared across 8 looks).
- **Evidence**: in a 1,616-round replay, learning every round scored colour 41.2% against 40.7% without it, size 50.6% against 50.1%, number 9.8% against 9.5%, with slightly worse log loss. This is within luck. The champion is unchanged and no accuracy gain is claimed.
- **Speed**: on a copy of the real data the prediction is available 0.46-0.61 s after a result reaches the desktop; before, it waited for the whole 2.45-2.63 s save. The extension now checks the visible page every second instead of every 10. The delay in the real Chrome was not measured.
- **Fixed**: `database is locked` errors from the session heartbeat, which now reads first, writes only when needed and runs off the UI thread.
- **Tests**: full Python suite 802 passed, 2 failed, both in `test_research_workflow.py`. One was the known intermittent training test; its data used period "101" while the simulator sends "000101", and it now uses separate periods. The other, `test_settings_return_without_secrets_or_permission` ("MainWindow already deleted"), passed in all 4 later runs and its cause was not established. After the last two edits (that test, and one table column width) only the affected files were rerun, all passing. Extension 60 of 60. `check_frozen.py` and `verify_frozen_sync.py` passed.
- **Data**: after opening the new build, all original rows in the three databases were unchanged (2,306 results, 67 checkpoints); integrity ok.
- **Not verified**: the new model and speed on live rounds, and the reloaded extension in the user's Chrome. No HawkScan security scan was run (no runtime or API key on this machine).

## Addendum 4 - both research models at once (2026-12-22)

- **Deployed** 2026-12-22T16:39:50Z after the user's approval, as version 0.7.3 (app and extension). Receipt, backup and rollback inventory: `local-simulation/deployment-20261222T163631Z/`. Plan: `local-simulation/plan-20261222T163631Z.json`. Previous install: `WinGoAIResearch.before-sync-c5d5bf60a36143929361101000040ef3`.
- **Hashes**: app zip `11a4f6f49837c6dba747f304d748b593904656e8785b127bb34604bcf28cd434`, extension zip `f855d1a1c3f3da46540ab11aa20abd8b27c79fe701afd095616160eacce0473c` (in `dist/sync-0.7.3-two-models`), executable `AAFD6A1488707C9A0C9C2BBD19C9AE82DA5B0D4BECA5618FBCACC737262CB5D3`.
- **Added**: a fourth display mode, "Both research models · v4 + Bayesian". In Chrome a second panel opens on the game page, one panel per model. It sits beside the first panel when there is room; otherwise the two stack at half height each. The floating window and the main Dashboard show the two models one under the other. Each model keeps its own status and failure reason. Spec: `docs/superpowers/specs/2026-12-22-two-model-preview-design.md`. Plan: `docs/superpowers/plans/2026-12-22-two-model-preview.md`.
- **Also included** (fixed in source earlier on 2026-12-22, first deployed here): the model not on show (v4 or Bayesian) is now saved right after the shown one, not after the slow checks; on the desktop Dashboard a fresh prediction no longer reads as expired while collecting, appears before the status rebuild, and no longer hits a "database is locked" deadlock.
- **Unchanged**: no model was retrained, retuned or promoted. The champion and the 1,000-round comparison rules are unchanged. No accuracy gain is claimed.
- **Review**: a fresh reviewer found 0 critical, 2 important and 8 minor issues. The important ones were that both models shared one failure reason, and that the desktop's second block had no status of its own. Both were fixed test-first. The 8 minor ones were deferred, among them: the second Chrome panel returns to its default spot after a brief data gap; panels can still overlap on a narrow window if the first is dragged mid-screen; both panels share one screen-reader label; the floating window shows the models stacked in one tab, not two tabs as the spec said.
- **Tests**: the first full run after the review found a regression. Splitting the details page removed its old widget names (`comparison`, `compared` and others), which broke `test_the_comparison_scores_every_method_on_the_same_rounds_and_stops_at_the_end`. This was fixed. The final full run passed 819 of 819 Python tests; extension 64 of 64. `check_frozen.py` and `verify_frozen_sync.py` passed. The intermittent `test_settings_return_without_secrets_or_permission` failed once in the earlier run and passed alone.
- **Data**: the install did not open the production databases. Integrity and every table's row count, read from copies before and after, are identical (2,830 results); integrity ok.
- **Not verified**: the reloaded extension and the two panels in the user's Chrome, the new mode on live rounds, and the installed app opened on production data. No HawkScan scan was run (no runtime or API key on this machine).
- **Cleanup** (after the install, at the user's request): deleted the 10 older `WinGoAIResearch.before-sync-*` app copies in `C:\Users\yuges\WinGoAIResearch-release` (about 6.4 GB), including the previous-install folders named in Addenda 1-3. Kept `before-sync-c5d5bf60a36143929361101000040ef3` (the 0.7.2 build replaced here). Rollback is unaffected: it restores from `local-simulation/deployment-*/application`. Two leftovers from an interrupted install on 2026-12-20 remain (`WinGoAIResearch.interrupted-v072-cdc18d6375474ac9a88551ae4745995f`, `WinGoAIResearch.stage-f3395466a2da4d1293d1e980670e2db5`).

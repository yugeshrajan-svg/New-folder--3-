# Phase 9 — UI/UX Redesign (Desktop App + Chrome Floating Dashboard)

Generated: 2026-12-21

## Scope and constraints honored

- Backend not rebuilt; no existing functionality removed. Every new page composes
  **already-existing** backend calls and widgets rather than re-implementing logic.
- No production database write, no model retrain/retune/promotion, no champion change.
- All 19 model families, 67 checkpoints and 618 features remain untouched.

## 1. Design system

- New `src/wingo_ai_research/ui/theme.py`: dark (default) and light QSS stylesheets built
  from one shared colour palette and spacing/typography constants. Replaces the previous
  inline, dark-only `STYLE` constant in `main_window.py`.
- `launch()` now applies the persisted theme preference (`QSettings` key `app/theme`,
  default `dark`) at startup; the Settings page has a Dark/Light toggle that re-applies and
  persists the choice immediately (`MainWindow.set_app_theme`).

## 2. Main navigation

- Added a left-hand nav rail (`MainWindow._build_nav_rail`) with six items: **Dashboard,
  AI Models, Training, Streak Analysis, History, Settings**. It is a thin controller over the
  existing `self.tabs` `QTabWidget` (`show_page()` calls `self.tabs.setCurrentWidget(...)`) —
  no existing tab, widget, or signal wiring was removed or renamed.
- Four new tabs were added to the existing tab set: **AI Models, Training, Streak Analysis,
  Settings** — inserted before the existing "Pattern Analysis" tab so it remains the last tab
  (preserving the one test that depends on that ordering).
- "Advanced" tools (Validation issues, Gaps, Conflicts, Chrome/Simulator setup, Historical
  analysis, Pattern Analysis) remain reachable via the existing tab bar, now a secondary
  navigation surface under the primary nav rail.

## 3. Dashboard

Composed entirely from existing widgets, unmoved and untouched internally:
- `ResearchSessionPanel` (`self.session_panel`): Start/Stop session, connection status,
  session duration, training status, "Open floating dashboard" button.
- `RoundSummary` (`self.summary`): number/colour/size estimate cards (`PredictionCards`),
  latest result, last 10 results (`RecentNumbers`), and the existing champion/research-preview
  mode toggle — which already renders the "no validated predictive advantage" explanation via
  `shows_equal_chances` when the champion is `equal_chances-v1`.
- Metrics bar: stored/session/duplicate/missing counts, database and latest-period status.
- `_workspace_changed` (unchanged) continues to hide stale estimate cards when the session is
  inactive and a non-dashboard-relevant tab is active.

## 4. AI Models page

New tab, built from `learning_report.dashboard()`'s already-computed report (the same report
`LearningWindow` consumes — no duplicate computation). A new `MainWindow._show_report` wrapper
forwards every existing `dashboard()` call site to both `LearningWindow.show_report` (unchanged)
and the new tabs, so nothing is computed twice.

- Compact, sortable table: model/family, version, role (validated champion / research preview /
  unvalidated), number/colour/size accuracy, evaluated rounds, correct/incorrect streak ranges,
  last trained time.
- Target and family filters; filtering only dims/filters rows, it never re-ranks by raw
  accuracy — role (champion vs. preview vs. unvalidated) is read directly from
  `self_learning.SelfLearning.champion()` and the hardcoded `research_preview.MODEL_ID`, not
  inferred from accuracy.
- "Open full AI dashboard" button opens the existing `LearningWindow` dialog for deep detail.

## 5. Training page

- Automatic-training toggle, status/message, model being trained, total/eligible model counts,
  rounds needed for the next cycle, last completed training, active resource profile.
- Pause/Resume wired to the existing `toggle_pause_training` slot; Train now wired to the
  existing `toggle_training` slot — both the same handlers `LearningWindow`'s own buttons use.
- "Full training history & checkpoints" button opens `LearningWindow` for deep history,
  checkpoint versions and resource-usage detail (not duplicated here).

## 6. Streak Analysis page

- Number / Colour / Size sub-tabs, each a table of per-model min/max/average correct and
  incorrect streaks, current streak, correct/incorrect totals, accuracy and evaluated count.
- Evidence filter: full history vs. identical-unseen-periods (prospective) cohorts, matching
  `model_streaks.FULL` / `MATCHED` scopes already used by the research pipeline.

## 7. History page

Unchanged: the existing `self.tabs` (History, Predictions, Validation issues, Gaps, Conflicts,
Chrome/Simulator setup, Historical analysis, Pattern Analysis) already separates collected
results, prospective research estimates, data-quality issues and session-scoped context; its
existing search/sort/pagination/export behaviour was not touched.

## 8. Settings page

New tab organizing existing settings into labeled groups: Chrome connection (links to the
existing setup tab), session management (link to Dashboard), automatic training (new checkbox
wired to the existing `set_automatic_training` handler), resource profiles (link to
`LearningWindow`), model research preferences (link to the Dashboard's existing champion/preview
toggle), and the new appearance (dark/light) toggle.

## Chrome floating dashboard (and popup)

- `chrome_extension/panel-ui.js`: the single hand-authored stylesheet was split into a shared
  `styleFor(palette)` builder with matching dark/light palettes (`darkStyle`, `lightStyle`);
  `style` is kept as the pre-existing plain-string export (= `darkStyle`) for backward
  compatibility. **Only colours changed — every size/spacing/font-size value is identical** to
  avoid affecting the headless layout tests that measure panel width/collapse behaviour.
- Added a theme-toggle button next to the existing collapse button, dispatching a
  `wingothemechange` CustomEvent; `content.js` and `popup.js` listen for it, swap the sibling
  `<style>` element's text, and persist the choice in `localStorage` (`wingoTheme`), the same
  mechanism `popup.js` already used for layout settings.
- `extraction.js` and `background.js` were not touched.

**Limitation:** this environment has no Node.js installation, so the Chrome extension's existing
`node --test` suite (`panel.test.js`, `content.test.js`, `layout.test.js`, `background.test.js`,
`extraction.test.js`) could not be executed here. The changes were reviewed by hand: the new
button sits inside the existing fixed-width host container (`overflow: hidden`), so the
panel's own measured width — the only thing the headless `fits` assertions check — is unaffected.
This should be re-run in an environment with Node.js before shipping.

## Test results

- Updated two tests whose assertions hard-coded the old tab count (8): `test_feature_ui.py::
  test_existing_tabs_are_unchanged` and `test_pattern_ui.py::
  test_pattern_tab_is_added_without_removing_existing_tabs`, now asserting 12 — the four
  intentionally added tabs. No other assertion in either test changed.
- All 15 directly-affected UI test files (98 tests) pass.
- Full regression suite: **795/795 passed** — unchanged from the Phase 4B/5–8 baseline.
- Chrome extension JS tests: not run (no Node.js in this environment) — see limitation above.

## Files touched

- New: `src/wingo_ai_research/ui/theme.py`.
- Modified: `src/wingo_ai_research/ui/main_window.py` (nav rail, four new tabs, `_show_report`,
  theme application in `launch()`, removed the now-unused inline `STYLE` constant).
- Modified: `chrome_extension/panel-ui.js`, `chrome_extension/content.js`,
  `chrome_extension/popup.js`.
- Modified tests: `tests/test_feature_ui.py`, `tests/test_pattern_ui.py` (tab-count only).

## Not done / deferred

- No widget was reparented or removed from its existing parent; this was a composition and
  navigation change, not a rebuild, per the explicit constraint.
- Chrome extension JS tests require a Node.js-equipped environment to confirm.
- Windows display-scaling behaviour was not separately verified beyond Qt's existing
  `app.setStyle("Fusion")` + default DPI handling, already in place before this phase.

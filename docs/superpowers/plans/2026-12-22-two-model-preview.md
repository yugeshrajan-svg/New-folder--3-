# Two Research Models at the Same Time: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A fourth Display mode, `both`, that shows Selected Features v4 and the Bayesian + number
model at the same time: two Chrome panels on the game page, and both models stacked in the
floating window and the main Dashboard.

**Architecture:** `read_snapshot` builds one payload per model and, in `both`, returns the v4
payload with the two payloads attached as `panes`. The desktop widgets render each pane with
existing widgets (a second `PredictionCards`, a second details section). The extension's worker
validates both panes, and the content script mounts a second, independent panel for the second pane.

**Tech Stack:** Python 3.13, PySide6, pytest + pytest-qt; Chrome MV3 extension (plain JS), `node --test`
with headless Chrome fixtures.

**Spec:** `docs/superpowers/specs/2026-12-22-two-model-preview-design.md`

## Global Constraints

- Stored view value: `"both"`. Dropdown label: `"Both research models · v4 + Bayesian"` (4th entry, index 3).
- Pane keys: `"selected_features"` and `"per_category"`. Pane titles shown to the user: `"Selected Features v4"` and `"Bayesian + number"`.
- In `both`, the top-level payload is the v4 payload unchanged, except `view="both"` and the added `panes`.
- `method_comparison.compare` runs once per `read_snapshot` call, whatever the view.
- No change to models, training, the champion, or `method_comparison.py`'s rules, start point or thresholds.
- The "unvalidated research estimate" wording stays on every pane.
- Chrome second panel: `right: 388px` when `innerWidth >= 760`, otherwise directly above the first panel (12 px gap). Same width rule as the first: `min(360px, calc(100vw - 24px))`.
- `chrome_extension/manifest.json` version `0.7.2` → `0.7.3`.
- No writes to the production DB, no deployment, no `scripts/deploy_sync_windows.ps1`.
- No git commits unless the user asks: these files already carry uncommitted, undeployed work from 2026-12-22.
- Baselines before this work: 795 pytest passed, 56 `node --test` passed.

## Review Focus

1. Bayesian not trained yet (fewer than `live_bayesian.MIN_ROUNDS` rounds) in `both`: the v4 pane still shows its prediction and its own reason. The Bayesian failure reason must not appear on the v4 pane. (Task 1 test)
2. The installed 0.7.2 extension, or a malformed `panes`: the worker still shows the v4 panel and never a half-built second panel. (Task 3 test)
3. Leaving `both` while the game page is open: the second Chrome panel is removed at the next refresh and comes back when `both` returns. (Task 4 fixture)
4. Narrow browser window (< 760 px): the second panel sits above the first and both fit on screen without overlapping. (Task 4 fixture)
5. Theme toggle or collapse on one Chrome panel: the theme changes on both, and collapse affects only that panel. (Task 4 fixture)

---

### Task 1: `both` view and two-pane snapshot

**Files:**
- Modify: `src/wingo_ai_research/learning_store.py` (`set_preview_view`)
- Modify: `src/wingo_ai_research/research_preview.py` (`record_next`, `record_shown`, `read_snapshot`)
- Test: `tests/test_research_preview.py`, `tests/test_live_bayesian.py`

**Interfaces:**
- Produces: `LearningStore.set_preview_view("both")` is accepted. `store.preview_view() == "both"` and `store.preview_mode() is True`.
- Produces: `read_snapshot(store, latest, *, source_id=None, session_active=None) -> dict`, with the same signature. When the stored view is `"both"`, the result has `view == "both"` and `panes == {"selected_features": dict, "per_category": dict}`. Each pane is exactly what the one-model view would return, except that both share one `comparison` object.
- Produces (private): `_read_view(store, latest, view: str, *, source_id, session_active, use_failure: bool, comparison=None) -> dict`. This holds today's body of `read_snapshot`, with `per_category = view == "per_category"` instead of reading the store. When `comparison` is given, it is used instead of calling `method_comparison.compare`. The stored failure reason is applied only when `use_failure` is true.

- [ ] **Step 1: Write the failing tests**

In `tests/test_live_bayesian.py`, extend the existing parametrize to cover the new view:
```python
@pytest.mark.parametrize("view", ["selected_features", "per_category", "both"])
```

In `tests/test_research_preview.py`, add (reuse the `preview` fixture, `batch`, and the
`CATEGORY_PICKS` monkeypatch pattern from `test_per_category_view_takes_each_category_from_its_own_model`):
```python
def test_both_view_returns_each_model_as_its_own_pane(preview, monkeypatch):
    repo, receiver, learning = preview
    learning.store.set_preview_view("both")
    assert learning.store.preview_view() == "both" and learning.store.preview_mode()

    # Review Focus 1: Bayesian too short to learn; v4 must still show, with no Bayesian reason.
    receiver.receive(batch(220, [0]), desktop_schedules=True)
    wait_for_background(learning.store)
    early = receiver.prediction_status()
    v4, category = early["panes"]["selected_features"], early["panes"]["per_category"]
    assert v4["state"] == "ready" and v4["number"] is not None
    assert "Bayesian learning needs" not in v4["reason"]
    assert category["number"] is None and "Bayesian learning needs" in category["reason"]

    monkeypatch.setattr("wingo_ai_research.research_preview.CATEGORY_PICKS",
                        {"colour": "frequency", "size": "frequency", "number": "markov_1"})
    for period in range(221, 226):
        receiver.receive(batch(period, [period % 10]), desktop_schedules=True)
        wait_for_background(learning.store)
    calls = []
    real = method_comparison.compare
    monkeypatch.setattr(method_comparison, "compare", lambda *a, **k: calls.append(1) or real(*a, **k))
    public = receiver.prediction_status()
    assert len(calls) == 1
    assert public["view"] == "both"
    v4, category = public["panes"]["selected_features"], public["panes"]["per_category"]
    assert (v4["model_name"], category["model_name"]) == ("Selected Features", CATEGORY_NAME)
    assert v4["period_id"] == category["period_id"] == "226"
    assert v4["state"] == category["state"] == "ready"
    assert category["comparison"] is v4["comparison"]
    for key in ("model_name", "period_id", "number", "colour", "size", "state", "results", "track"):
        assert public[key] == v4[key]
```
Also import `method_comparison` from `wingo_ai_research` at the top of the test file.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest tests/test_research_preview.py::test_both_view_returns_each_model_as_its_own_pane "tests/test_live_bayesian.py::test_bayesian_and_selected_features_are_both_saved_before_the_slow_checks" -q`
Expected: FAIL with `ValueError: Unknown display mode.`

- [ ] **Step 3: Implement**

- `set_preview_view`: allowed values become `("champion", "selected_features", "per_category", "both")`.
- `record_shown`: `per_category = store.preview_view() in ("per_category", "both")`. The existing "model not on show" block then issues v4 immediately, so no other change is needed.
- `record_next`: `_clear_failure` is skipped for `"per_category"` and `"both"`.
- `read_snapshot`: if `store.preview_view() == "both"`, build v4 with `_read_view(..., "selected_features", use_failure=False)`, then the category pane with `_read_view(..., "per_category", use_failure=True, comparison=v4["comparison"])`, and return `{**v4, "view": "both", "panes": {...}}`. Otherwise call `_read_view` once for the stored view with `use_failure=True`.

- [ ] **Step 4: Run the tests to verify they pass**

Run: the Step 2 command, then `python -m pytest tests/test_research_preview.py tests/test_live_bayesian.py tests/test_round_estimates.py -q`
Expected: all pass.

---

### Task 2: Desktop: both models in the floating window and the main window

**Files:**
- Modify: `src/wingo_ai_research/ui/preview_details.py` (`VIEWS`, `PreviewDetails`)
- Modify: `src/wingo_ai_research/ui/prediction_cards.py` (new `ModelCards`)
- Modify: `src/wingo_ai_research/ui/round_summary.py` (`RoundSummary`)
- Modify: `src/wingo_ai_research/ui/floating_dashboard.py` (`_simple_view`, `_display_estimates`, `set_theme`)
- Modify: `src/wingo_ai_research/ui/main_window.py` (`_display_rounds`)
- Test: `tests/test_research_preview.py`

**Interfaces:**
- Consumes: the Task 1 payload (`view == "both"`, `panes`).
- Produces: `VIEWS` gains `("both", "Both research models · v4 + Bayesian")` as index 3.
- Produces: `PANE_TITLES = {"selected_features": "Selected Features v4", "per_category": "Bayesian + number"}` in `preview_details.py`.
- Produces: `ModelDetails(QWidget)` in `preview_details.py`. It holds everything `PreviewDetails.details` holds today (`title`, `issued`, `last`, `last_table`, `track`, `compared`, `comparison`, `streaks`, `history`, `empty`) and has `render(payload: dict, *, show_comparison: bool = True) -> None`.
- Produces: `PreviewDetails` keeps `details: ModelDetails`, `page_layout` and `render(payload)`. It adds `second: ModelDetails` (hidden), plus read-only properties `title`, `issued` and `last_table` that forward to `details`, so existing callers and tests stay unchanged. `render` shows `second` only when `payload.get("panes")` is set, and renders it with `show_comparison=False`.
- Produces: `ModelCards(QWidget)` in `prediction_cards.py`, with `title: QLabel`, `cards: PredictionCards`, `display(title: str, payload: dict) -> None` (not `show`, which would hide `QWidget.show`) and `set_theme(dark: bool) -> None`.
- Produces: `RoundSummary.second: ModelCards` and `FloatingResearchDashboard.second: ModelCards`, both hidden unless the view is `both`. In `both`, the existing cards render `panes["selected_features"]` under a visible title `"Selected Features v4"` (`RoundSummary.first_title` / `FloatingResearchDashboard.first_title`), and `second` renders `panes["per_category"]` under `"Bayesian + number"`.

- [ ] **Step 1: Write the failing test**

```python
def test_both_view_shows_both_models_on_the_desktop(preview, qtbot, monkeypatch):
    repo, receiver, learning = preview
    learning.store.set_preview_view("both")
    monkeypatch.setattr("wingo_ai_research.research_preview.CATEGORY_PICKS",
                        {"colour": "frequency", "size": "frequency", "number": "markov_1"})
    for period in range(220, 223):
        receiver.receive(batch(period, [period % 10]), desktop_schedules=True)
        wait_for_background(learning.store)
    snapshot = FloatingResearchReader(repo).read()
    panes = snapshot.preview["panes"]
    window = MainWindow(repo.path)
    qtbot.addWidget(window)
    qtbot.waitUntil(lambda: not window._busy, timeout=15000)
    window._display_rounds(snapshot)
    floating = FloatingResearchDashboard(repo.path)
    qtbot.addWidget(floating)
    floating.display(snapshot)
    for view in (window.summary, floating):
        assert view.mode_control.choice.currentIndex() == 3
        assert not view.second.isHidden() and not view.first_title.isHidden()
        assert view.first_title.text() == "Selected Features v4"
        assert view.second.title.text() == "Bayesian + number"
    for target in ("number", "colour", "size"):
        shown = str(panes["selected_features"][target]).title().replace("+", " + ")
        assert window.summary.predictions.values[target].text() == shown
        assert floating.prediction_cards.values[target].text() == shown
        assert floating.second.cards.values[target].text() == window.summary.second.cards.values[target].text()
        # v4 has no per-card model name; its track record must still show.
        assert not floating.prediction_cards.models[target].isHidden()
        assert "Right " in floating.prediction_cards.models[target].text()
    assert not window.preview_details.second.isHidden()
    assert window.preview_details.second.comparison.isHidden()
    assert not window.preview_details.details.comparison.isHidden()

    learning.store.set_preview_view("selected_features")
    single = FloatingResearchReader(repo).read()
    window._display_rounds(single)
    floating.display(single)
    assert window.summary.second.isHidden() and floating.second.isHidden()
    assert window.summary.first_title.isHidden()
    assert window.preview_details.second.isHidden()
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `python -m pytest tests/test_research_preview.py::test_both_view_shows_both_models_on_the_desktop -q`
Expected: FAIL (`AttributeError: ... 'second'` or `currentIndex() == 3` fails)

- [ ] **Step 3: Implement**

- `preview_details.py`: add the `VIEWS` entry and `PANE_TITLES`. Move the body of `PreviewDetails.__init__`'s `self.details` section and `render`/`_render_comparison` into `ModelDetails`. `ModelDetails.render(..., show_comparison=False)` hides `compared` and `comparison`. `PreviewModeControl.sync` already looks views up by key, so the new view needs no other change there.
- `prediction_cards.py`: `ModelCards` = a `QVBoxLayout` holding a `QLabel` (object name `predictionHeading`) and a `PredictionCards`.
- `PredictionCards._render`: the caption under each card shows when there is a model name **or** `record.get("evaluated")`. The name line is left out when there is no name. This also makes the one-model v4 view show its track record, which it already has in its payload.
- `RoundSummary.show_estimate` and `FloatingResearchDashboard._display_estimates`: when `snapshot.preview.get("panes")` is set, render `panes["selected_features"]` into the existing cards, show `first_title`, and call `second.display(PANE_TITLES["per_category"], panes["per_category"])`. Otherwise hide `first_title` and `second`. `RoundSummary.set_theme` and `FloatingResearchDashboard.set_theme` also call `second.set_theme`.
- `main_window._display_rounds`: after `self.preview_details.details.setVisible(...)`, also call `self.preview_details.second.setVisible(snapshot.preview_mode and bool(snapshot.preview.get("panes")))`.
- The floating window keeps one "Research Preview" tab. It now shows both models one under the other (see the note in the handoff).

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python -m pytest tests/test_research_preview.py tests/test_feature_ui.py tests/test_pattern_ui.py tests/test_monitoring.py -q`
Expected: all pass. This includes `test_both_desktop_views_render_exact_stored_candidate_and_probabilities` and `test_per_category_view_takes_each_category_from_its_own_model` unchanged.

---

### Task 3: Chrome worker passes both panes

**Files:**
- Modify: `chrome_extension/background.js` (`previewProjection`, `panelPrediction`)
- Modify: `chrome_extension/panel-ui.js` (`values`, `render`)
- Test: `chrome_extension/tests/background.test.js`, `chrome_extension/tests/panel.test.js`

**Interfaces:**
- Consumes: the Task 1 payload.
- Produces: `panelPrediction(raw, latest)`. When `raw.view === "both"` and both `raw.panes.selected_features` (Selected Features, version 4) and `raw.panes.per_category` (`CATEGORY_NAME`) pass the existing `known` check, it returns `{...previewProjection(raw.panes.selected_features, period), pane_title: "Selected Features v4", second: {...previewProjection(raw.panes.per_category, period), pane_title: "Bayesian + number"}}`. Otherwise it behaves exactly as today. A `both` payload with bad panes falls back to the top-level v4 payload, with no `second`.
- Produces: `previewProjection` keeps `track` for Selected Features as well as for per-category. `models` stays per-category only.
- Produces: `values(state)` returns `paneTitle` (the validated `pane_title` string, or `null`). `render` sets `.wingo-brand span` to `paneTitle.toUpperCase()` when present; otherwise it is unchanged ("RESEARCH PREVIEW" / "LIVE VIEW").

- [ ] **Step 1: Write the failing tests**

In `background.test.js`, next to the "One model per category…" test, reusing its `worker(...)` pattern and its `preview` object shape:
```js
test("Both research models reach the panel as two validated panes", async () => {
  const v4 = {...preview("Selected Features", 4), number: 7, colour: "green", size: "big"};
  const category = {...preview("One model per category", null), number: 3, colour: "green", size: "small"};
  const both = {...v4, view: "both", panes: {selected_features: v4, per_category: category}};
  const read = await panelRead(both);
  assert.equal(read.prediction.pane_title, "Selected Features v4");
  assert.equal(read.prediction.number, 7);
  assert.equal(read.prediction.second.pane_title, "Bayesian + number");
  assert.equal(read.prediction.second.number, 3);
  assert.equal(read.prediction.track.colour.longest_loss, 7);   // v4 keeps its track now
  const broken = await panelRead({...both, panes: {selected_features: v4, per_category: {model_name: "<b>x</b>"}}});
  assert.equal(broken.prediction.number, 7);
  assert.equal(broken.prediction.second, undefined);           // Review Focus 2
});
```
Factor the existing test's setup into two local helpers in the same file:
`preview(model_name, model_version)` returns the ready payload (period `000124`, the same `record` track), and `panelRead(prediction)` starts a worker paired with that prediction and returns the `wingo:panel` read.

In `panel.test.js`:
```js
test("a pane title names its model in the panel header", () => {
  const view = values({running: true, connection: "Connected", prediction: {
    mode: "research_preview", validation: "unvalidated_research", pane_title: "Bayesian + number",
    period_id: "000124", number: 3, colour: "green", size: "small", state: "ready",
    probabilities: {colour: .4, size: .5, number: .1}, expires_at: new Date(Date.now() + 30000).toISOString()}});
  assert.equal(view.paneTitle, "Bayesian + number");
  assert.equal(values(state()).paneTitle, null);
});
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `node --test chrome_extension/tests/background.test.js chrome_extension/tests/panel.test.js`
Expected: the two new tests FAIL (`pane_title` undefined).

- [ ] **Step 3: Implement** as described in Interfaces. Validate `pane_title` in `values` against the two known titles only.

- [ ] **Step 4: Run the tests to verify they pass**

Run: the Step 2 command.
Expected: all pass.

---

### Task 4: Chrome second panel on the game page

**Files:**
- Modify: `chrome_extension/content.js` (`mountPanel`, `movePanel`, `refreshPanel`, `stop`, expiry timer)
- Modify: `chrome_extension/panel-ui.js` (`create`)
- Modify: `chrome_extension/manifest.json` (version `0.7.3`)
- Create: `chrome_extension/tests/fixtures/two-panels.html`
- Test: `chrome_extension/tests/panel.test.js`

**Interfaces:**
- Consumes: the Task 3 state (`state.prediction.second`).
- Produces: `WinGoPanelUI.create(doc, {floating = false, secondary = false} = {})`. When `secondary` is true, the `.wingo-history` details element is not rendered.
- Produces: in `render`, the `[data-model]` card caption shows when there is a model name **or** `record?.evaluated`. The text is the name (if any) and the existing track sentence, joined with ` · `. This lets the v4 panel show its track record.
- Produces in `content.js`: the drag code becomes `makeDraggable(host, handle)` and `movePanel(host, x, y)`, used by both panels. There are new `secondHost` and `secondPanel` variables and `syncSecondPanel()`, which mounts, renders or removes the second panel from `panelState.prediction?.second` and is called after every refresh and on the 500 ms expiry tick. The second panel renders `{...panelState, prediction: panelState.prediction.second, history: []}`. It carries the same `data-wingo-floating-panel` attribute, so the existing stale-panel cleanup removes it. `stop()` removes both. A theme change from either panel restyles both, sets both panels' `data-theme` and toggle buttons, and is saved once to `localStorage` (`wingoTheme`).

- [ ] **Step 1: Write the fixture and the failing test**

`two-panels.html`: copy `content-panel.html`'s harness. It intercepts `attachShadow` to collect every panel root in order and serves a `wingo:panel` state with a `prediction` carrying `pane_title: "Selected Features v4"` (number 7) and `second` carrying `pane_title: "Bayesian + number"` (number 3), the same shape as the Task 3 output. Its result object records:
`panels` (count of `[data-wingo-floating-panel]`), `brands` (each root's `.wingo-brand span` text), `numbers` (each root's number card text), `firstTrack` (root 1's `[data-model="colour"]` is not hidden and contains `right `; the fixture's v4 prediction carries a `track` with `evaluated > 0` and no `models`), `secondHasHistory` (whether `.wingo-history` exists in root 2), `noOverlap` (the two hosts' rects do not intersect), `fits` (both within `innerWidth`/`innerHeight`), and `sideBySide` (second host's right edge ≤ first host's left edge). It then clicks the theme toggle in root 2 and records `bothLight` (both panels have `data-theme="light"`). It clicks the collapse toggle in root 1 and records `onlyFirstCollapsed`. Next it switches the served state to drop `second`, waits ≥ 1.1 s, and records `secondRemoved` (count back to 1). It switches `second` back, waits, records `secondBack`, then sends `wingo:stop` and records `allRemoved`.

In `panel.test.js`, add a test that runs the fixture twice through the same headless-Chrome helper as `"real Preview panel…"`. The first run uses `--window-size=900,900` and asserts `panels === 2`, `brands` deep-equals `["SELECTED FEATURES V4", "BAYESIAN + NUMBER"]`, `numbers` deep-equals `["7", "3"]`, and that `firstTrack`, `sideBySide`, `noOverlap`, `fits`, `bothLight`, `onlyFirstCollapsed`, `secondRemoved`, `secondBack` and `allRemoved` are all true, with `secondHasHistory` false. The second run uses `--window-size=360,900` and asserts `sideBySide === false`, with `noOverlap` and `fits` true (Review Focus 4). Skip the test when Chrome is not installed, like its neighbours.

- [ ] **Step 2: Run the test to verify it fails**

Run: `node --test chrome_extension/tests/panel.test.js`
Expected: the new test FAILS (`panels` is 1).

- [ ] **Step 3: Implement** as described in Interfaces, and set `manifest.json` `"version": "0.7.3"`.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `node --test chrome_extension/tests/`
Expected: all pass (56 + the new tests). The existing `content-panel.html` checks (`singlePanel`, `fits`, `collapsed`, `removed`) are unchanged.

---

### Task 5: Full regression and status note

**Files:**
- Modify: `C:\Users\yuges\.claude\projects\c--Users-yuges-OneDrive-Documents-GitHub-New-folder--3-\memory\project_wingo_governance.md` (one dated line)

- [ ] **Step 1: Run the full suites once**

Run: `python -m pytest -q` and `node --test chrome_extension/tests/`
Expected: pytest 795 + 2 new + 1 new parametrize case pass, with no failures. A failure in `test_stopping_saves_training_and_the_next_session_continues_it` alone is the known pre-existing flake: re-run it once and report it either way. node: all pass.

- [ ] **Step 2: Add the memory line**

Add a dated line: two-model view (`both`) built in source on 2026-12-22, not deployed. Deploying needs the user's approval, the manifest is now 0.7.3, and the user must reload the extension after deploying.

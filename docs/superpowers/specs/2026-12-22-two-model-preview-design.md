# Two research models at the same time: design

Date: 2026-12-22 · Status: waiting for the user's approval

## Why

The user wants to watch **Selected Features v4** and the **Bayesian + number model** predict the
same round at the same time, without switching the Display mode back and forth. The aim is to see
which one is right more often, round by round.

## What the user decided

- **Chrome game page:** two separate panels, each always showing one model.
- **Desktop floating window:** also shows both models, stacked one above the other.
- The "unvalidated research estimate" warning stays on both. The models themselves do not change.

## Goals, non-goals, anti-goals

- **Goals:** for the same upcoming period, both models' colour, Big/Small and number picks are visible
  at once, each with its estimated p, right-so-far share, current losing run and last 10 results.
- **Non-goals:** no new models, no training or tuning, no change to the champion, and no change to
  the fixed 1,000-round comparison (`method_comparison.py`). No per-panel model picker.
- **Anti-goals:** either model presented as proven or better; one model showing up seconds after the
  other; collection controls duplicated; the existing one-model modes or the currently installed
  extension breaking.

## Constraints

- One shared setting (`learning_store.preview_view`) drives the main Dashboard, the floating window
  and the Chrome panel.
- The `record_shown` fix (both models issued straight after a result, not 3–12 s later) is in source
  but not deployed. It ships with this change.
- Extension updates must bump `manifest.json`'s version, and the user must reload the extension in
  chrome://extensions. On 2026-12-22 the old service worker kept running because of this.
- No deployment and no production DB write without the user's separate approval. Tests use fixtures.

## Approaches considered

| | Approach | Outcome |
|---|---|---|
| A | A fourth Display mode, with one Chrome panel showing both models stacked | Not chosen: the user wants two panels in Chrome |
| B | A separate "also show the other model" switch next to the Display mode | Rejected: two settings that affect each other (for example, what it does in champion mode) |
| C | Two panels, one per model | **Chosen** for Chrome. Each panel is fixed to one model, with no per-panel setting, which removes the out-of-sync risk |

What turns it on (my call): a fourth Display mode, **"Both research models · v4 + Bayesian"**
(stored value `both`).

## Design

### Setting
- `set_preview_view` accepts `"both"` and turns research preview on, like the other preview views.
- `PreviewModeControl.VIEWS` gets the fourth entry. It appears wherever the dropdown is today (main
  Dashboard and floating window).
- *My call:* the main Dashboard shares this setting, so in `both` it shows both models stacked, using
  the same widget as the floating window. Its Predictions page gets the same two tabs as the floating
  window (below). That avoids a "Both" mode that shows one model somewhere.

### Data: `research_preview.read_snapshot`
- Move the per-view body into a helper that builds one payload for a given view
  (`selected_features` or `per_category`).
- In `both`, the top-level payload is the v4 payload, unchanged. That way the installed 0.7.2
  extension and anything else that knows only one model keeps working. Added to it:
  `view="both"` and `panes={"selected_features": {...}, "per_category": {...}}`.
- `method_comparison.compare(...)` gives the same answer for both, so compute it once and attach it
  to both panes.
- Each pane keeps its own `state`, `reason`, `expires_at`, `track`, `wrong_streaks` and `results`.
- `record_shown` / `record_next`: in `both`, issue Bayesian + the per-category picks and v4
  immediately after a result, as the `per_category` path does today.
- `integration.prediction_status` passes the payload through unchanged.

### Desktop floating window (`ui/floating_dashboard.py`)
- In `both`: two prediction blocks stacked, each with the model name above its own `PredictionCards`
  and state chip ("Ready preview", "Expired preview", …).
- The "Research Preview" tab becomes two tabs, "Selected Features v4" and "Bayesian + number", each a
  `PreviewDetails`. *My call:* the method-comparison table appears only in the first tab, since it is
  the same for both.
- In every other mode it is unchanged.

### Chrome extension
- `background.js`: `panelPrediction` recognises `view === "both"` with valid `panes`. It returns the
  v4 projection plus `second: <Bayesian projection>`, validated the same way. Keep `track` for v4 too
  (today it is kept only for per-category), so both panels can show right-so-far.
- `content.js`: when the state has `second`, mount a second panel host. It goes to the left of the
  first (`right: 388px`) if the window is wide enough, otherwise above it. It is independently
  draggable, uses the same theme and closed shadow DOM, and is removed when the mode leaves `both`.
  The existing stale-panel cleanup covers both hosts.
- `panel-ui.js`: the panel header names its model. *My call:* the second panel hides "Last 10
  visible periods", which is the same game history as panel 1; everything model-specific stays.
  Collapse is per panel, and theme is shared.
- `manifest.json` version goes 0.7.2 → 0.7.3.

### Tests
- **Python:** `set_preview_view("both")`. `read_snapshot` in `both` returns two panes for the same
  period, computes the comparison once and has a top-level payload equal to the v4 payload. The
  floating window shows two card blocks and two tabs. The one-model modes are unchanged.
- **JS:** `panelPrediction` with `panes`. The content script mounts and removes the second panel.
  The panel header names its model. A payload in the old shape still renders.
- Run targeted tests first, then the full suite once at the end (baseline 795 Python, 56 JS).

## Left to the builder
Widget and function names, exact spacing, and how a per-model failure reason is stored (today there
is one `_FAILURE_KEY` shared by both).

## Out of scope
Deployment. That is a separate approval; when it happens, bump the manifest and ask the user to
reload the extension.

# Phase 5B automatic history synchronization

The Manifest V3 extension reads completed rows in a visible HTML history table after you authorize the current tab. It sends them to the localhost desktop receiver. It does not click, scroll, navigate, paginate, call website APIs, read authentication data, or take gambling actions.

## Live prediction panel

After pairing and starting collection, a draggable panel appears only on the authorized tab. It shows Colour, Size and Number cards, each with the upcoming period ID. The popup shows the same cards. In Validated champion mode, colour and size follow the desktop's existing number estimate under standard 0–9 rules, including overlapping Violet labels for zero and five. The panel never generates a random fallback prediction.

Use the header button to collapse the panel and expand **Last 10 visible periods** to review rows. Connection and last-sync indicators remain separate from prediction availability. Expired or unavailable validated estimates show **No estimate** with an explanation. Stop Collection removes the floating panel. Settings and synchronization diagnostics are collapsed in the popup when collection is active.

After updating, reload the extension in `chrome://extensions`, reload the authorized tab, and start collection again. No additional Chrome permissions are required.

## Research Preview

Select **Research Preview · Selected Features v4** in the desktop dashboard.
The paired floating panel automatically displays that workspace's stored
forecast, with the same period, independent category choices and estimated
probabilities. It also shows the last prediction versus actual, Correct/Wrong
per category, wrong-streak statistics, and the last 10 issued predictions.
Pending and expired rows stay visible. These are explicitly unvalidated model
estimates, not verified accuracy. Empty statistics mean that no prospective
observations exist yet.

Colour is scored as an exact label, including the two combined violet labels.
Min/max/average wrong streaks use completed nonzero runs; Current uses the trailing
resolved run. Missing periods break runs. Changing this display mode does not
change the validated champion or statistical validation.

A fresh collected original is needed to issue a fresh forecast; stale history
is never backfilled as a new prediction. Reload the extension and game tab after
updating, and pair again if requested.

## Website permission check

The intended source is the [WinGo 30-second history page on bdgin9.com](https://bdgin9.com/#/saasLottery/WinGo?gameCode=WinGo_30S&lottery=WinGo). The public page and robots information could not be accessed during the check. A search for terms or an authorized collection interface for the exact domain found no public evidence permitting the proposed automation. The reported Cloudflare block was respected. The demonstration uses the simulated local page. CSV, JSON, saved HTML, and screenshot import remain available for history you are permitted to export or otherwise collect.

## Run the local demonstration

**Start research session** starts the desktop simulator, synchronizes completed rounds directly to its synthetic database every 10 seconds, and opens the floating dashboard. The desktop defaults to one round every 30 seconds. **Accelerated** uses one round per second. Automatic training is enabled when this workflow is first configured. Later changes to the training toggle and simulation pace are saved.

For Chrome, open **Open simulated page** in the desktop app. Reload the installed extension after an update. On the simulator tab, confirm permission and click **Start Collection** once. On a Mac with the native pairing host registered, Chrome retrieves the local simulator key directly. The same popup can also be opened as a Chrome tab for local simulator setup, using the installed extension ID. Elsewhere, paste the desktop pairing key before starting. The extension detects the local address and visible layout and defaults to a 10-second scan. It retains the simulator pairing in extension-private storage and verifies the receiver before reconnecting. **Stop Collection** in the popup forgets the saved pairing and keeps queued records.

The standalone demo commands below exercise collection through Chrome with a temporary database.

1. From the repository root, run the demo with the project's Python environment.

   **macOS or Linux**

   ~~~sh
   PYTHONPATH=src python scripts/demo_chrome_collection.py
   ~~~

   **Windows PowerShell**

   ~~~powershell
   $env:PYTHONPATH = "src"
   .\.venv\Scripts\python.exe scripts\demo_chrome_collection.py
   ~~~

2. Open Chrome's extension management page, enable **Developer mode**, choose **Load unpacked**, and select the `chrome_extension` folder.
3. Open the printed URL ending in `/phase5a-demo.html`. The demo uses a separate temporary SQLite database with automatic retraining disabled.
4. Invoke the extension on the simulated tab. Paste the printed loopback address and token, keep the selector as `table`, and choose a sync interval between 2 and 300 seconds. Confirm permission and click **Start Collection**.
5. Check the database count in the popup. The first scan saves three periods and reports a pending row, an invalid colour, a repeated row, and missing periods. Select **Reveal newly completed history** on the simulated page. The next scans bring the database count to six and advance the latest period to `000107`. **Reveal a second batch** brings the count to nine and fills the remaining gap. Scroll any rows below the viewport into view for the next scan.

To demonstrate temporary receiver failure, start the simulator with `--pause-after-first 20` and reveal newly completed history soon after the first sync. The popup shows queued records while uploads are unavailable. It synchronizes them automatically when the same listener resumes. To restart the simulator and keep its database, run the same command with `--resume` followed by the printed workspace path. It reuses the saved port and pairing key, and generates a fresh connection credential.

For a future permitted HTTPS page, use the desktop **Chrome collection** tab. Enter the exact authorized URL and a Game ID, confirm permission, start the desktop listener, and use its local address and token in the extension. Keep one game per database. The Chrome worker checks the receiver's game, source, and page fingerprint before injecting the reader. If the table shows a Game ID, it must match the pairing. The legacy upload format is still available for an unnamed game with a table that omits a Game ID column.

## History layouts (version 0.6.0)

The reader recognizes two layouts. It reads only rows that are visible, and only after you authorize the tab:

| Layout | How it is found |
| --- | --- |
| HTML table | A `<table>` with a header row naming Period, Number, Colour and Big/Small. This is unchanged from earlier versions and is the default (`table` selector). |
| Repeated rows | Any element, such as a `div` list. Inside the container, the first visible row whose cells name the four fields is the header. The rows after it with the same shape are the history. |

Open **History layout** in the popup to configure it:

- **Container selector:** the element that holds the history. For example, `.history` for a DIV layout.
- **Layout:** Automatic (table or repeated rows), HTML table only, or Repeated rows only.
- **Row and cell selectors:** optional. Use them when the rows or cells cannot be found automatically, for example when separators sit between the values.
- **Colour from:**
  - Automatic: the text when it names a colour, otherwise visual indicators.
  - Text only.
  - Visual indicators only. These are colour words in a mark's `data-colour`, `aria-label`, `title` or class names (`dot red`, `bg-green`), or a strongly red, green or violet fill on a small mark without text. Two marks give two colours, such as `red+violet`.
- **Column order:** for rows without a header, one label per displayed column, left to right. For example, `period, number, big/small, colour`. Any other label skips a column.

**Field validation.** Text fields are checked exactly as before and sent as shown. A colour read from indicators is a visual inference, so it is kept only when it matches the number under the standard 0–9 profile (0 red+violet, 5 green+violet, other even red, other odd green). Conflicting marks, such as red and green together, are rejected.

**Duplicate prevention.**
- Hidden and off-screen rows are skipped.
- Nested matches count once.
- Identical rows in one scan count once.
- Rows already queued or sent are not queued again.
- A period shown with two different results is sent both ways, so the desktop records the conflict.

**Diagnostics.** The popup's **Layout** line shows the layout found, the fields recognized, the rows read and the colours read from indicators. It also counts each kind of rejection: period, number, colour missing or not recognised, conflicting indicators, indicator colour not matching the number, Big/Small, status, game and time. When nothing is read, the status says why: no visible container, not an HTML table, no recognizable header, or no repeated rows.

The layout settings do not change what may be collected. Collection still needs your click on the tab and both permission confirmations. The desktop must also have the exact authorized address. Pages other than the local simulator stay unauthorized until permission to collect from them is verified. The synthetic test pages are in `tests/fixtures` and are not part of the installed extension.

## Recovery and permissions

The extension asks for temporary tab access and scripting access, plus storage for the session and a bounded retry queue. The only standing host permission is IPv4 loopback. The current tab is checked again when it sends a scan. A reload, route change, or closing the tab ends collection. Start again from the intended tab to authorize it. The Chrome permissions and storage behavior are documented in [Chrome's activeTab guide](https://developer.chrome.com/docs/extensions/develop/concepts/activeTab) and [storage API](https://developer.chrome.com/docs/extensions/reference/api/storage).

The popup shows the listener connection, last synchronization, queued records, database count, latest completed period, and both visible and database gaps. The polling interval controls scans while the authorized tab is visible. The collector sends newly observed results and retains conflicting observations for the desktop to resolve. Missing periods stay visible as gaps.

Versioned collection saves batches in Chrome's local, extension-only queue. Temporary local failures trigger automatic retries while the same session remains authorized. After a browser restart, HTTPS tab reload, or new receiver token, pair again from the authorized page. Recovery requires the same local endpoint, exact source page, game, and source. Stable batch IDs let the receiver recognize a batch it already committed if its earlier acknowledgment was lost. The queue contains no pairing token or full page URL. The token stays in session storage. **Stop Collection** stops new collection and retains queued work for a later authorized Start. An upload the receiver already accepted may finish after Stop. [Transactional batch receipts](../docs/phase4e-receiver.md)

The local queue holds up to 8 MiB. If it fills during an interruption, the popup reports it and later scans can capture additional rows that are still visible once space becomes available. The popup also shows recent batches rejected by the receiver. Those are held separately so subsequent valid batches can synchronize.

The desktop commits accepted records to SQLite, refreshes historical features, wakes the existing training controller when enough results are available, and keeps its automatic local backups. Model evaluation uses offline historical data. The simulator keeps automatic retraining off and uses a separate temporary database.

## Focused checks

~~~sh
node --test chrome_extension/tests/*.test.js   # layout tests run the fixtures in headless Chrome when it is installed
python -m pytest tests/test_collection.py
~~~

# Read-only displayed-history Chrome extension

This optional Manifest V3 extension reads **visible completed rows in a standard HTML history table** on one explicitly authorized HTTPS page. It sends them only to the local WinGo desktop bridge. It never clicks, changes a form, paginates, reloads a website, calls website APIs, reads cookies/tokens, or bypasses a login or website restriction. Use it only where the website permits this collection. Unsupported page layouts should use authorized CSV/JSON/HTML exports or screenshot import instead.

## Set up

1. In the desktop application enter the **exact current HTTPS history URL** and confirm you have permission. Click **Start Collection**. Copy the displayed local address and session token.
2. In Chrome open `chrome://extensions`, enable **Developer mode**, choose **Load unpacked**, and select this `chrome_extension` folder. No paid service or Chrome debugger flags are needed.
3. Open the authorized history page yourself. Display the relevant completed history table. Click the extension action while that tab is active.
4. Paste the desktop bridge address and session token. Leave the selector as `table` for automatic supported-table detection, or enter a CSS selector targeting the visible HTML table, such as `table.history`.
5. Confirm the permission checkbox and click **Start displayed collection**. The popup shows accepted rows, duplicates, conflicts, and collection errors. The desktop shows persisted totals.
6. Use **Stop** in the extension or **Stop Collection** in the desktop to finish. Restarting desktop collection generates a new token; paste that new token when starting the extension again.

The reader checks every 10 seconds **while the authorized tab is visible**; browser scheduling can delay this. It reads only rows/cells intersecting the viewport. Scroll manually to display other authorized history. A header needs explicit period, number, colour/color, and size/big-small fields. A timestamp is optional; the importer records collection time separately and does not claim it is a game event time. Current/pending rows without a single completed number 0–9 are skipped. Colours and size are never inferred from the number or CSS.

Any change to the complete URL, including query or hash route, stops that session. Reauthorize the changed page. Reloading can remove the injected reader; use the extension action to start again. The full URL is used only in browser session memory and desktop scope checks. Stored source provenance omits query and fragment values to avoid persisting private URL parameters. Event timestamp/number/colour/size are validated again in the desktop importer.

## Permissions and failures

`activeTab` temporarily authorizes the selected page after the user invokes the action; `scripting` reads its displayed DOM in Chrome's isolated extension world. There are **no website host permissions**, broad URL grants, content scripts installed on every page, debugger permissions, or request interception. The sole host permission is `http://127.0.0.1/*`, allowing the extension service worker to send to the local application. `storage.session` retains the chosen session across worker suspension, disappears when the browser closes, and is not exposed to page scripts. The token is cleared on Stop and is never sent to the website.

The Python listener binds to `127.0.0.1`, checks the HTTP Host and Chrome-extension Origin, requires the random bearer token, bounds payload size and row count, and accepts only the authorized exact page URL. Imports are serialized. The extension retries transient local errors up to three attempts; repeat rows remain safe because SQLite deduplicates period IDs. Permission or validation errors stop collection with an actionable status. Nothing resumes automatically after an application/browser restart. A transaction already accepted before Stop may finish; committed history stays saved.

Chrome may request permission for local network access, and managed browsers can disable unpacked extensions or site access. Respect those restrictions; use file imports when collection is unavailable. Never expose the listener through a public interface, proxy, or tunnel. The session token authorizes local imports, so paste it only in this extension.

Official implementation references: [activeTab](https://developer.chrome.com/docs/extensions/develop/concepts/activeTab), [programmatic content scripts](https://developer.chrome.com/docs/extensions/develop/concepts/content-scripts), and [extension cross-origin requests](https://developer.chrome.com/docs/extensions/develop/concepts/network-requests).

## Tests

From the project directory:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_collection.py
node --test chrome_extension\tests\*.test.js
```

The Python tests use actual temporary localhost listeners with mocked import callbacks. JavaScript tests cover plain-text extraction rules, pending rows, header ambiguity, narrow manifest permissions, worker authorization/scope, retries, and Stop behavior. Live Chrome/site behavior must be checked on the user's permitted page; tests do not access or log into a real game website.

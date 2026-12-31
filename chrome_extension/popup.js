"use strict";

const field = id => document.getElementById(id);
const optional = id => document.getElementById(id) || null;
const LAYOUT_KEY = "wingoLayoutSettings";
const LAYOUT_INPUTS = ["selector", "layout-mode", "row-selector", "cell-selector", "colour-source", "columns"];
const FIELD_NAMES = {period_id: "Period", number: "Number", colour: "Colour", size: "Big/Small",
  timestamp: "Time", completed: "Status", game_id: "Game"};
const REASON_NAMES = {
  period: "period not a whole number", number: "number not 0–9", colour: "colour not recognised",
  colour_missing: "colour missing", colour_conflict: "conflicting colour indicators",
  colour_unconfirmed: "indicator colour does not match the number", size: "Big/Small missing or unclear",
  completed: "not marked completed", game: "different game", timestamp: "time too long",
};

// Layout settings are not secret; the popup keeps them in its own extension storage.
function restoreLayout() {
  try {
    const saved = JSON.parse(globalThis.localStorage?.getItem(LAYOUT_KEY) || "{}");
    for (const id of LAYOUT_INPUTS) {
      const input = optional(id);
      if (input && typeof saved[id] === "string" && saved[id].length <= 500) input.value = saved[id];
    }
  } catch {
    // Damaged saved settings are ignored; the defaults remain.
  }
}

function saveLayout() {
  try {
    const values = {};
    for (const id of LAYOUT_INPUTS) if (optional(id)) values[id] = optional(id).value;
    globalThis.localStorage?.setItem(LAYOUT_KEY, JSON.stringify(values));
  } catch {
    // Saving is a convenience only.
  }
}

function layoutChoice() {
  const value = id => String(optional(id)?.value ?? "");
  const order = value("columns").trim();
  const extractor = globalThis.WinGoHistoryExtractor;
  return {
    mode: value("layout-mode") || "auto",
    rowSelector: value("row-selector").trim(),
    cellSelector: value("cell-selector").trim(),
    colourSource: value("colour-source") || "auto",
    columns: order && extractor ? extractor.columnsFromText(order) : null,
  };
}

function describeLayout(layout) {
  if (!layout) return "—";
  if (layout.kind === "none") return "Not found";
  const parts = [layout.kind === "table" ? "HTML table" : "Repeated rows",
    layout.fields.map(name => FIELD_NAMES[name] || name).join(", "),
    layout.rows.toLocaleString() + " visible rows read"];
  if (Number.isSafeInteger(layout.candidates)) {
    parts.push((layout.visibleCandidates ?? "?") + " / " + layout.candidates + " visible candidates; " +
      (layout.selectedRows ?? "?") + " selected rows");
  }
  if (layout.colourFromIndicators) {
    parts.push(layout.colourFromIndicators.toLocaleString() + " colours from indicators");
  }
  if (layout.conflicts) parts.push(layout.conflicts.toLocaleString() + " periods shown with different results");
  for (const [reason, count] of Object.entries(layout.reasons || {})) {
    parts.push(count.toLocaleString() + " invalid: " + (REASON_NAMES[reason] || reason));
  }
  return parts.join(" · ");
}
restoreLayout();
const start = field("start");
const stop = field("stop");
let busy = false;
let actionError = "";
let intervalEdited = false;
let livePanel = null;
const liveContainer = optional("live-panel");
if (liveContainer && globalThis.WinGoPanelUI) {
  const ui = globalThis.WinGoPanelUI;
  const style = document.createElement("style");
  let dark = true;
  try { dark = globalThis.localStorage?.getItem("wingoTheme") !== "light"; } catch { /* ignore */ }
  style.textContent = dark ? ui.darkStyle : ui.lightStyle;
  document.head.append(style);
  livePanel = ui.create(document);
  if (!dark) {
    livePanel.dataset.theme = "light";
    const toggle = livePanel.querySelector(".wingo-theme-toggle");
    toggle.textContent = "\u2600";
    toggle.setAttribute("aria-label", "Switch to the dark theme");
  }
  livePanel.addEventListener("wingothemechange", event => {
    style.textContent = event.detail.dark ? ui.darkStyle : ui.lightStyle;
    try { globalThis.localStorage?.setItem("wingoTheme", event.detail.dark ? "dark" : "light"); } catch { /* ignore */ }
  });
  liveContainer.append(livePanel);
}
field("interval").addEventListener("input", () => { intervalEdited = true; });

function render(current) {
  globalThis.WinGoPanelUI?.render(livePanel, current);
  const settings = optional("collection-settings");
  if (settings && !current.running && !settings.dataset.initialized) {
    settings.open = true;
    settings.dataset.initialized = "true";
  }
  field("connection").textContent = current.connection || "Stopped";
  if (optional("collection")) optional("collection").textContent = current.collection || "No batch acknowledged";
  field("pairing").textContent = current.game
    ? current.game + " · " + current.source + (current.demo ? " · Simulation" : "")
    : current.running ? "Game ID unset" : "—";
  field("status").textContent = current.status || "Not started";
  field("last-sync").textContent = current.lastSync ? new Date(current.lastSync).toLocaleString() : "—";
  field("database-count").textContent = current.database?.count?.toLocaleString() ?? "—";
  field("latest-period").textContent = current.database?.latest ?? "—";
  field("database-gaps").textContent = current.database?.gaps?.toLocaleString() ?? "—";
  if (!busy && !intervalEdited && current.intervalSeconds) field("interval").value = current.intervalSeconds;
  const stats = current.stats;
  field("counts").textContent = stats
    ? stats.inserted + " new · " + stats.duplicates + " duplicates · " +
      stats.conflicts + " conflicts · " + stats.invalid_rows + " rejected" +
      (current.replayed ? " · confirmed retry" : "")
    : "—";
  const scan = current.scan;
  field("visible").textContent = scan
    ? scan.pending + " pending · " + scan.invalid + " invalid · " + scan.repeats +
      " repeats skipped · " + scan.gaps + " period gaps"
    : "—";
  const diagnostics = optional("layout-diagnostics");
  if (diagnostics) diagnostics.textContent = describeLayout(scan?.layout);
  const queue = [];
  if (current.pending) queue.push(current.pending.toLocaleString() + " queued records");
  if (current.rejected) queue.push(current.rejected.toLocaleString() + " rejected records held");
  field("pending").textContent = queue.join(" · ") || "Empty";
  const error = actionError || current.error || (current.rejected
    ? "The receiver rejected a batch. Check collection errors in the desktop app." : "");
  field("error").textContent = error || "";
  field("error").hidden = !error;
  start.disabled = busy;
  stop.disabled = busy || !current.running;
}

async function refresh() {
  try {
    const current = await chrome.runtime.sendMessage({type: "wingo:status"});
    if (current?.demo && current.running) {
      field("endpoint").value = current.endpoint;
      field("selector").value = current.selector;
    }
    render(current || {});
  } catch {
    render({error: "The extension worker is not available. Reopen the popup to retry."});
  }
}
start.addEventListener("click", async () => {
  if (busy) return;
  const intervalSeconds = Number(field("interval").value);
  if (!Number.isInteger(intervalSeconds) || intervalSeconds < 2 || intervalSeconds > 300) {
    actionError = "Enter a sync interval from 2 to 300 seconds.";
    await refresh();
    return;
  }
  let layout;
  try {
    layout = layoutChoice();
  } catch (error) {
    actionError = error.message.replace(/^Layout: (.)/, (_, first) => first.toUpperCase());
    await refresh();
    return;
  }
  saveLayout();
  busy = true;
  start.disabled = true;
  stop.disabled = true;
  actionError = "";
  try {
    const result = await chrome.runtime.sendMessage({
      type: "wingo:start",
      endpoint: field("endpoint").value.trim(),
      token: field("token").value.trim(),
      selector: field("selector").value,
      layout,
      intervalSeconds,
      authorized: field("authorized").checked,
    });
    actionError = result?.error || "";
    if (result?.ok) intervalEdited = false;
  } catch {
    actionError = "Could not reach the extension worker.";
  } finally {
    field("token").value = "";
    busy = false;
    await refresh();
  }
});
stop.addEventListener("click", async () => {
  if (busy) return;
  actionError = "";
  try {
    await chrome.runtime.sendMessage({type: "wingo:stop-request"});
  } catch {
    actionError = "Could not stop the extension worker. Reopen the popup to retry.";
  }
  await refresh();
});
void refresh();
setInterval(() => { if (!busy) void refresh(); }, 1000);

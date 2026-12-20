"use strict";
/* Universal layout adapter: synthetic local fixtures only, read in a real headless Chrome. */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const vm = require("node:vm");
const {execFileSync} = require("node:child_process");
const {pathToFileURL} = require("node:url");
const {webcrypto} = require("node:crypto");
const parser = require("../extraction.js");

const CHROME = [
  process.env.CHROME_PATH,
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
  "/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser",
  "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
].find(candidate => candidate && fs.existsSync(candidate));
const browser = {skip: CHROME ? false : "Chrome is not installed"};

/* Opens a local fixture, lets the harness run the reader, and returns its results. */
function read(fixture, ...reads) {
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), "wingo-layout-"));
  try {
    const page = pathToFileURL(path.join(__dirname, "fixtures", fixture)).href + "#" +
      encodeURIComponent(JSON.stringify({reads}));
    const dom = execFileSync(CHROME, [
      "--headless", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
      "--user-data-dir=" + profile, "--window-size=1200,1600", "--virtual-time-budget=2000",
      "--dump-dom", page,
    ], {encoding: "utf8", timeout: 60000, stdio: ["ignore", "pipe", "ignore"]});
    const output = /<pre id="result">([^]*?)<\/pre>/.exec(dom);
    assert.ok(output, "the fixture page did not report a result");
    return JSON.parse(output[1].replace(/&lt;/g, "<").replace(/&gt;/g, ">")
      .replace(/&quot;/g, "\"").replace(/&#39;/g, "'").replace(/&amp;/g, "&"));
  } finally {
    assert.ok(path.resolve(profile).startsWith(path.resolve(os.tmpdir()) + path.sep));
    fs.rmSync(profile, {recursive: true, force: true});
  }
}

const row = (period_id, number, colour, size) => ({period_id, number, colour, size});
const recorded = require("../../tests/fixtures/visible-history-v071.json");

test("recorded body layout selects visible history instead of hidden SVG sprite symbols", browser, () => {
  const [result, explicit] = read("recorded-body-sprites.html", {layout: recorded.layout},
    {layout: {...recorded.layout, rowSelector: ".record-body > .van-row"}});
  assert.deepEqual(explicit.rows, recorded.rows);
  assert.deepEqual(result.rows, recorded.rows);
  assert.equal(result.scan.layout.rows, 10);
  assert.equal(result.scan.layout.selectedRows, 10);
  assert.equal(result.scan.invalid, 0);
  assert.ok(result.scan.layout.visibleCandidates >= 10);
});

test("configured row discovery ignores sprites, unrelated groups, hidden and offscreen rows", browser, () => {
  const layout = {selector: "body", mode: "rows", columns: {period_id: 0, number: 1, size: 2, colour: 3}};
  const [result, scoped, empty, hidden, wrongOrder] = read("configured-row-guards.html",
    {layout}, {layout: {...layout, selector: ".history"}}, {layout: {...layout, selector: ".empty"}},
    {layout: {...layout, rowSelector: "#offscreen-rows .entry"}},
    {layout: {...layout, selector: ".history", columns: {period_id: 3, number: 1, size: 2, colour: 0}}});
  const expected = [row("8101", "5", "green+violet", "big"), row("8104", "8", "red", "big")];
  assert.deepEqual(result.rows, expected);
  assert.deepEqual(scoped.rows, expected);
  assert.equal(result.scan.pending, 1);
  assert.equal(result.scan.invalid, 1);
  assert.equal(result.scan.layout.reasons.colour, 1);
  assert.equal(result.scan.layout.selectedRows, 4);
  assert.deepEqual(empty.rows, []);
  assert.equal(empty.scan.layout.problem, "rows");
  assert.deepEqual(hidden.rows, []);
  assert.equal(hidden.scan.layout.problem, "rows_hidden");
  assert.deepEqual(wrongOrder.rows, []);
  assert.equal(wrongOrder.scan.layout.problem, "rows_unmatched");
});
const DIV_ROWS = [
  row("202612170010", "0", "red+violet", "small"),
  row("202612170009", "5", "green+violet", "big"),
  row("202612170008", "7", "green", "big"),
  row("202612170007", "2", "red", "small"),
  row("202612170007", "4", "red", "small"),
];

test("DIV rows: text fields, colour dots, pending, hidden, off-screen, repeats and conflicts", browser, () => {
  const layout = {selector: ".history"};
  const [first, again] = read("div-rows.html", {layout}, {layout});
  assert.deepEqual(first.rows, DIV_ROWS);
  assert.deepEqual({...first.scan, layout: undefined}, {pending: 1, invalid: 3, repeats: 1, gaps: "0",
    tableFound: true, layout: undefined});
  assert.deepEqual(first.scan.layout, {kind: "rows", problem: "", rows: 10, conflicts: 1,
    colourFromText: 0, colourFromIndicators: 5,
    reasons: {colour_unconfirmed: 1, colour_conflict: 1, colour_missing: 1},
    fields: ["period_id", "number", "size", "colour"]});
  assert.deepEqual(again, first);  // the remembered header gives the same reading
});

test("colour comes from fill colours, data attributes, labels or text", browser, () => {
  const [result] = read("styled-dots.html", {layout: {selector: "#results"}});
  assert.deepEqual(result.rows, [
    row("301", "1", "green", "small"), row("302", "0", "red+violet", "small"),
    row("303", "8", "red", "big"), row("304", "5", "green+violet", "big"),
  ]);
  assert.equal(result.scan.layout.colourFromText, 1);
  assert.equal(result.scan.layout.colourFromIndicators, 3);
  // A grey mark and a faint mark are not read as colours.
  assert.deepEqual(result.scan.layout.reasons, {colour_missing: 2});
});

test("the original HTML table layout reads exactly as before", browser, () => {
  const expected = [row("000105", "0", "red+violet", "small"), row("000104", "9", "green", "big")];
  for (const layout of [undefined, {mode: "table"}, {selector: "table.history", colourSource: "text"}]) {
    const [result] = read("table.html", {layout});
    assert.deepEqual(result.rows, expected);
    assert.deepEqual([result.scan.pending, result.scan.invalid, result.scan.repeats], [1, 1, 1]);
    assert.equal(result.scan.layout.kind, "table");
    assert.deepEqual(result.scan.layout.reasons, {colour: 1});
  }
});

test("rows without a header use the configured column order", browser, () => {
  const expected = [row("7001", "6", "red", "big"), row("7002", "5", "green+violet", "big"),
    row("7004", "1", "green", "small")];
  const [cells, positions, unconfigured] = read("no-header.html",
    {layout: {selector: ".feed", cellSelector: ".v",
      columns: parser.columnsFromText("period, number, big/small, colour")}},
    {layout: {selector: ".feed", columns: parser.columnsFromText("period,,number,,size,,colour")}},
    {layout: {selector: ".feed"}});
  assert.deepEqual(cells.rows, expected);
  assert.deepEqual(positions.rows, expected);
  assert.equal(cells.scan.gaps, "1");
  assert.deepEqual(unconfigured.rows, []);
  assert.equal(unconfigured.scan.tableFound, false);
  assert.equal(unconfigured.scan.layout.problem, "header");
});

test("layout settings are respected and every refusal is explained", browser, () => {
  const [missing, notTable, textOnly, rowSelector, badCell, badContainer] = read("div-rows.html",
    {layout: {selector: ".absent", mode: "rows"}},
    {layout: {selector: ".history", mode: "table"}},
    {layout: {selector: ".history", colourSource: "text"}},
    {layout: {selector: ".history", mode: "rows", rowSelector: ".history-body > .row"}},
    {layout: {selector: ".history", cellSelector: "[["}},
    {layout: {selector: "[["}});
  assert.equal(missing.scan.layout.problem, "container");
  assert.equal(notTable.scan.layout.problem, "not_table");
  assert.deepEqual(textOnly.rows, []);
  assert.deepEqual(textOnly.scan.layout.reasons, {colour_missing: 9});
  assert.deepEqual(rowSelector.rows, DIV_ROWS);
  assert.equal(badCell.error, "The history row or cell selector is invalid.");
  assert.equal(badContainer.error, "The history table CSS selector is invalid.");
});

test("colour words, fills and the standard profile", () => {
  assert.deepEqual(parser.colourWords("record-origin-I red bg-purple greenhouse"), ["red", "violet"]);
  assert.equal(parser.combineColours(["violet", "red", "red"]), "red+violet");
  assert.equal(parser.combineColours(["red", "green"]), null);
  assert.equal(parser.hueColour("rgb(229, 72, 77)"), "red");
  assert.equal(parser.hueColour("rgb(48 164 108)"), "green");
  assert.equal(parser.hueColour("rgba(142, 78, 198, 1)"), "violet");
  for (const css of ["rgb(156, 163, 175)", "rgba(229, 72, 77, 0.2)", "rgb(59, 130, 246)", "transparent", ""]) {
    assert.equal(parser.hueColour(css), null, css);
  }
  assert.deepEqual([0, 5, 2, 7].map(number => parser.expectedLabels(String(number))), [
    {colour: "red+violet", size: "small"}, {colour: "green+violet", size: "big"},
    {colour: "red", size: "small"}, {colour: "green", size: "big"},
  ]);
});

test("layout settings are checked before use", () => {
  assert.deepEqual(parser.normalizeLayout(undefined), {selector: "table", mode: "auto", rowSelector: "",
    cellSelector: "", colourSource: "auto", columns: null});
  assert.throws(() => parser.normalizeLayout({mode: "canvas"}), /^Error: Layout:/);
  assert.throws(() => parser.normalizeLayout({colourSource: "ocr"}), /^Error: Layout:/);
  assert.throws(() => parser.normalizeLayout({rowSelector: "x".repeat(501)}), /^Error: Layout:/);
  assert.throws(() => parser.normalizeLayout({columns: {period_id: 0, number: 0, size: 1, colour: 2}}),
    /not valid/);
  assert.deepEqual(parser.columnsFromText("period, number, size"),
    {period_id: 0, number: 1, size: 2, colour: -1});
  assert.throws(() => parser.columnsFromText("number, size"), /must name/);
  assert.throws(() => parser.columnsFromText("period, issue, number, size, colour"), /Ambiguous/);
  assert.equal(parser.classifyCells(["12", "3", "Blue", "Small"],
    parser.columnMapping(["Period", "Number", "Colour", "Size"])).reason, "colour");
});

const origin = `chrome-extension://${"a".repeat(32)}/`;
const page = "https://example.test/history";
const popupSender = {url: `${origin}popup.html`};

function worker() {
  const state = {session: {}, local: {}, injections: [], tabMessages: []};
  const chrome = {
    storage: {
      session: {get: async key => ({[key]: structuredClone(state.session[key])}),
        set: async value => { Object.assign(state.session, structuredClone(value)); }},
      local: {setAccessLevel: async () => {}, get: async key => ({[key]: structuredClone(state.local[key])}),
        set: async value => { Object.assign(state.local, structuredClone(value)); },
        remove: async key => { delete state.local[key]; }},
    },
    runtime: {getURL: suffix => origin + suffix, onMessage: {addListener: () => {}}},
    tabs: {query: async () => [{id: 7, url: page}],
      sendMessage: async (tabId, message) => { state.tabMessages.push(message); return {ok: true}; },
      onRemoved: {addListener: () => {}}, onUpdated: {addListener: () => {}}},
    scripting: {executeScript: async details => { state.injections.push(details); }},
  };
  const context = vm.createContext({chrome, URL, AbortSignal, AbortController, TextEncoder, Date,
    crypto: webcrypto, setTimeout: callback => { queueMicrotask(callback); return 1; },
    fetch: async url => url.endsWith("/health")
      ? {ok: true, json: async () => ({running: true, protocol_version: 1, game_id: "g", source_id: "s"})}
      : {ok: false, status: 503, json: async () => ({error: "offline"})}});
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../background.js"), "utf8"), context);
  state.message = (message, sender = popupSender) => context.handleMessage(message, sender);
  state.start = layout => state.message({type: "wingo:start", authorized: true, token: "s".repeat(43),
    endpoint: "http://127.0.0.1:8765", selector: ".history", layout});
  return state;
}

test("the worker passes only checked layout settings to the authorized tab", async () => {
  const current = worker();
  await assert.rejects(current.start({mode: "canvas"}), /Automatic, HTML table or Repeated rows/);
  await assert.rejects(current.start({columns: {period_id: 0, number: 1, size: 2}}), /must name/);
  await assert.rejects(current.start({columns: {period_id: 0, number: 0, size: 1, colour: 2}}), /not valid/);
  assert.equal(current.injections.length, 0);
  assert.equal((await current.start({mode: "rows", rowSelector: " .row ", colourSource: "indicator",
    columns: {period_id: 0, number: 1, size: 2, colour: 3}, script: "alert(1)"})).ok, true);
  assert.deepEqual(Array.from(current.injections[0].files), ["extraction.js", "panel-ui.js", "content.js"]);
  assert.deepEqual(JSON.parse(JSON.stringify(current.tabMessages[0].session.layout)), {mode: "rows", rowSelector: ".row",
    cellSelector: "", colourSource: "indicator", columns: {period_id: 0, number: 1, size: 2, colour: 3}});
  assert.equal(current.tabMessages[0].session.selector, ".history");
});

test("page diagnostics reach the popup only as known names and counts", async () => {
  const current = worker();
  await current.start();
  const session = current.session.wingoCollectionSession;
  const sender = {tab: {id: 7}, frameId: 0, url: page};
  await current.message({type: "wingo:batch", sessionId: session.id, collectedAt: "2026-12-17T00:00:00.000Z",
    rows: [], scan: {tableFound: false, layout: {kind: "<b>", problem: "header", rows: 4, conflicts: -1,
      fields: ["period_id", "<img src=x>", "number"], reasons: {colour_missing: 2, injected: 9}}}}, sender);
  const status = await current.message({type: "wingo:status"});
  assert.deepEqual(JSON.parse(JSON.stringify(status.scan.layout)), {kind: "none", problem: "header", fields: ["period_id", "number"],
    rows: 4, conflicts: 0, colourFromText: 0, colourFromIndicators: 0, reasons: {colour_missing: 2}});
  assert.match(status.status, /no Period, Number, Colour and Big\/Small header/);
});

test("the popup sends the layout and describes what was read", async () => {
  const ids = ["status", "start", "stop", "endpoint", "token", "selector", "authorized", "interval",
    "connection", "pairing", "last-sync", "database-count", "database-gaps", "latest-period", "counts",
    "visible", "pending", "error", "layout-mode", "row-selector", "cell-selector", "colour-source",
    "columns", "layout-diagnostics"];
  const elements = Object.fromEntries(ids.map(id => [id, {listeners: {}, value: "", checked: false,
    textContent: "", addEventListener(type, listener) { this.listeners[type] = listener; }}]));
  elements.endpoint.value = "http://127.0.0.1:8765";
  elements.token.value = "s".repeat(43);
  elements.selector.value = ".history";
  elements.interval.value = "10";
  elements.authorized.checked = true;
  elements["layout-mode"].value = "rows";
  elements["colour-source"].value = "auto";
  elements.columns.value = "period, number, big/small, colour";
  const messages = [];
  let reply = {};
  const context = vm.createContext({document: {getElementById: id => elements[id]}, setInterval: () => 1,
    chrome: {runtime: {sendMessage: async message => {
      messages.push(message);
      return message.type === "wingo:status" ? reply : {ok: true};
    }}}});
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../extraction.js"), "utf8"), context);
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../popup.js"), "utf8"), context);
  await elements.start.listeners.click();
  const start = messages.find(message => message.type === "wingo:start");
  assert.deepEqual(JSON.parse(JSON.stringify(start.layout)), {mode: "rows", rowSelector: "", cellSelector: "",
    colourSource: "auto", columns: {period_id: 0, number: 1, size: 2, colour: 3}});

  elements.columns.value = "period, number";
  messages.length = 0;
  await elements.start.listeners.click();
  assert.equal(messages.some(message => message.type === "wingo:start"), false);
  assert.match(elements.error.textContent, /^The column order must name/);

  reply = {running: true, scan: {pending: 0, invalid: 1, repeats: 0, gaps: "0", layout: {kind: "rows",
    fields: ["period_id", "number", "size", "colour"], rows: 6, conflicts: 1, colourFromText: 0,
    colourFromIndicators: 4, reasons: {colour_unconfirmed: 1}}}};
  elements.columns.value = "";
  await elements.start.listeners.click();
  assert.equal(elements["layout-diagnostics"].textContent, "Repeated rows · Period, Number, Big/Small, " +
    "Colour · 6 visible rows read · 4 colours from indicators · 1 periods shown with different results · " +
    "1 invalid: indicator colour does not match the number");
});

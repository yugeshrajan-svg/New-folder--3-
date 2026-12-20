"use strict";
// Test-only: recorded local DOM -> real worker/outbox -> isolated loopback receiver.
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const {execFileSync} = require("node:child_process");
const {pathToFileURL} = require("node:url");
const {webcrypto} = require("node:crypto");

async function main() {
  const config = JSON.parse(fs.readFileSync(0, "utf8"));
  const profile = fs.mkdtempSync(path.join(config.temp, "fixture-chrome-"));
  let extracted;
  try {
    const url = pathToFileURL(path.join(__dirname, "recorded-body-sprites.html")).href + "#" +
      encodeURIComponent(JSON.stringify({layout: config.layout}));
    const dom = execFileSync(config.chrome, ["--headless", "--disable-gpu", "--no-first-run",
      "--no-default-browser-check", "--user-data-dir=" + profile, "--window-size=1200,1600",
      "--virtual-time-budget=2000", "--dump-dom", url],
    {encoding: "utf8", timeout: 60000, stdio: ["ignore", "pipe", "ignore"]});
    const match = /<pre id="result">([^]*?)<\/pre>/.exec(dom);
    assert.ok(match, "Recorded fixture produced a browser result");
    extracted = JSON.parse(match[1].replace(/&lt;/g, "<").replace(/&gt;/g, ">")
      .replace(/&quot;/g, "\"").replace(/&#39;/g, "'").replace(/&amp;/g, "&"))[0];
    assert.equal(extracted.rows.length, 10);
  } finally {
    assert.ok(fs.realpathSync(profile).startsWith(fs.realpathSync(config.temp) + path.sep));
    fs.rmSync(profile, {recursive: true, force: true});
  }
  const origin = "chrome-extension://" + "a".repeat(32) + "/";
  const session = {}, local = {};
  const chrome = {
    storage: {
      session: {get: async key => ({[key]: structuredClone(session[key])}),
        set: async value => Object.assign(session, structuredClone(value))},
      local: {setAccessLevel: async () => {}, get: async key => ({[key]: structuredClone(local[key])}),
        set: async value => Object.assign(local, structuredClone(value)),
        remove: async key => { delete local[key]; }},
    },
    runtime: {getURL: suffix => origin + suffix, onMessage: {addListener() {}}},
    scripting: {executeScript: async () => []},
    tabs: {query: async () => [{id: 7, url: config.page}], sendMessage: async () => ({ok: true}),
      onUpdated: {addListener() {}}, onRemoved: {addListener() {}}},
  };
  const context = vm.createContext({chrome, URL, Date, TextEncoder, crypto: webcrypto,
    AbortSignal, AbortController, setTimeout, console: {warn() {}},
    fetch: (url, options) => fetch(url, {...options,
      headers: {...options.headers, Origin: origin.slice(0, -1)}})});
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../../background.js"), "utf8"), context);
  const started = await context.handleMessage({type: "wingo:start", authorized: true,
    endpoint: config.endpoint, token: config.token, selector: "body", layout: config.layout},
  {url: origin + "popup.html"});
  assert.equal(started.ok, true);
  const deliveries = [];
  // Deliver the most recent recorded row second, to prove a later result refreshes the UI.
  for (const rows of [extracted.rows.slice(1), extracted.rows.slice(0, 1)]) {
    const reply = await context.handleMessage({type: "wingo:batch", rows, scan: extracted.scan,
      sessionId: session.wingoCollectionSession.id, collectedAt: new Date().toISOString()},
    {url: config.page, tab: {id: 7}, frameId: 0});
    assert.equal(reply.continue, true);
    let delivery;
    while ((delivery = vm.runInContext("delivery", context))) await delivery;
    deliveries.push({...session.wingoCollectionSession.stats});
    assert.equal(local.wingoHistoricalOutbox, undefined);
  }
  process.stdout.write(JSON.stringify({rows: extracted.rows, scan: extracted.scan, deliveries,
    outbox_empty: local.wingoHistoricalOutbox === undefined}));
}
main().catch(error => { process.stderr.write(error.stack); process.exitCode = 1; });

"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {randomUUID} = require("node:crypto");

test("all shipped extension scripts pass JavaScript syntax compilation", () => {
  for (const script of ["background.js", "content.js", "popup.js", "extraction.js"]) {
    const code = fs.readFileSync(path.join(__dirname, "..", script), "utf8");
    assert.doesNotThrow(() => new vm.Script(code, {filename: script}));
  }
});

test("popup forwards explicit confirmation and clears token after Start", async () => {
  const messages = [];
  const elements = Object.fromEntries(["status", "start", "stop", "endpoint", "token", "selector", "authorized"]
    .map(id => [id, {listeners: {}, value: "", checked: false,
      addEventListener(type, listener) { this.listeners[type] = listener; }}]));
  elements.endpoint.value = "http://127.0.0.1:8765";
  elements.token.value = "s".repeat(43);
  elements.selector.value = "table.history";
  elements.authorized.checked = true;
  const context = vm.createContext({document: {getElementById: id => elements[id]},
    chrome: {runtime: {sendMessage: async message => {
      messages.push(message);
      return message.type === "wingo:status" ? {status: "Listening"} : {ok: true};
    }}}, setInterval: () => 1});
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../popup.js"), "utf8"), context);
  await elements.start.listeners.click();
  const start = messages.find(message => message.type === "wingo:start");
  assert.equal(start.authorized, true);
  assert.equal(start.selector, "table.history");
  assert.equal(elements.token.value, "");
  await elements.stop.listeners.click();
  assert.equal(messages.some(message => message.type === "wingo:stop-request"), true);
});

const origin = `chrome-extension://${"a".repeat(32)}/`;
const page = "https://example.test/history?game=1#/completed";
const popup = {url: `${origin}popup.html`};
const token = "s".repeat(43);
const row = {period_id: "000123", number: "5", colour: "green+violet", size: "big"};

function worker(fetchImplementation = async () => ({ok: true, json: async () => ({counts: {inserted: 1}})})) {
  const state = {storage: {}, injections: [], tabMessages: [], fetches: [], listeners: {}};
  const chrome = {
    storage: {session: {
      get: async key => ({[key]: structuredClone(state.storage[key])}),
      set: async value => { Object.assign(state.storage, structuredClone(value)); }
    }},
    runtime: {getURL: suffix => `${origin}${suffix}`,
      onMessage: {addListener: listener => { state.listeners.message = listener; }}},
    tabs: {
      query: async () => [{id: 7, url: page}],
      sendMessage: async (tabId, message) => { state.tabMessages.push({tabId, message}); return {ok: true}; },
      onRemoved: {addListener: listener => { state.listeners.removed = listener; }},
      onUpdated: {addListener: listener => { state.listeners.updated = listener; }}
    },
    scripting: {executeScript: async details => { state.injections.push(details); }}
  };
  const context = vm.createContext({
    chrome, URL, AbortSignal, crypto: {randomUUID},
    fetch: async (...args) => { state.fetches.push(args); return fetchImplementation(...args); },
    setTimeout: callback => { queueMicrotask(callback); return 1; }
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../background.js"), "utf8"), context);
  state.message = (message, sender = popup) => context.handleMessage(message, sender);
  state.start = overrides => state.message({
    type: "wingo:start", authorized: true, token,
    endpoint: "http://127.0.0.1:8765", selector: "table", ...overrides
  });
  state.session = () => state.storage.wingoCollectionSession;
  state.batch = overrides => state.message({
    type: "wingo:batch", sessionId: state.session().id, skipped: 0,
    payload: {source_url: page, collected_at: "2026-12-16T00:00:00Z", rows: [row]}, ...overrides
  }, {tab: {id: 7}, frameId: 0, url: page});
  return state;
}

test("background worker requires explicit permission and narrow loopback destination", async () => {
  const current = worker();
  await assert.rejects(current.start({authorized: false}), /Confirm/);
  await assert.rejects(current.start({endpoint: "https://attacker.test"}), /local address/);
  await assert.rejects(current.start({endpoint: "http://localhost:8765"}), /local address/);
  assert.equal(current.injections.length, 0);
});
test("only selected tab is injected; page receives no desktop token", async () => {
  const current = worker();
  assert.equal((await current.start()).ok, true);
  assert.equal(current.injections[0].target.tabId, 7);
  assert.deepEqual(Array.from(current.injections[0].files), ["extraction.js", "content.js"]);
  assert.equal(current.session().token, token);
  assert.equal(JSON.stringify(current.tabMessages).includes(token), false);
  const status = await current.message({type: "wingo:status"});
  assert.equal(JSON.stringify(status).includes(token), false);
});
test("batch requires the selected tab, main frame, session, and exact URL", async () => {
  const current = worker();
  await current.start();
  const message = {type: "wingo:batch", sessionId: current.session().id,
    payload: {source_url: page, collected_at: "2026-12-16T00:00:00Z", rows: [row]}};
  for (const sender of [
    {tab: {id: 9}, frameId: 0, url: page}, {tab: {id: 7}, frameId: 1, url: page},
    {tab: {id: 7}, frameId: 0, url: `${page}/changed`}, popup
  ]) assert.equal((await current.message(message, sender)).continue, false);
  assert.equal(current.fetches.length, 0);
  assert.equal((await current.batch()).continue, true);
  assert.equal(current.fetches.length, 1);
  assert.equal(current.fetches[0][0], "http://127.0.0.1:8765/collect");
  assert.equal(current.fetches[0][1].headers.Authorization, `Bearer ${token}`);
  assert.equal(current.fetches[0][1].credentials, "omit");
});
test("validation/authentication failures stop without retry and clear token", async () => {
  const current = worker(async () => ({ok: false, status: 401,
    json: async () => ({error: "Invalid collection session token."})}));
  await current.start();
  assert.equal((await current.batch()).continue, false);
  assert.equal(current.fetches.length, 1);
  assert.equal(current.session().running, false);
  assert.equal(current.session().token, "");
  assert.match(current.session().status, /Invalid collection session/);
});
test("transient connection failures have at most three attempts", async () => {
  const current = worker(async () => { throw new Error("Local bridge is unavailable."); });
  await current.start();
  assert.equal((await current.batch()).continue, false);
  assert.equal(current.fetches.length, 3);
  assert.equal(current.session().running, false);
});
test("in-flight response cannot overwrite a user's Stop status", async () => {
  let finish;
  const current = worker(() => new Promise(resolve => { finish = resolve; }));
  await current.start();
  const pending = current.batch();
  while (!finish) await new Promise(resolve => setImmediate(resolve));
  await current.message({type: "wingo:stop-request"});
  finish({ok: true, json: async () => ({counts: {inserted: 1}})});
  assert.equal((await pending).continue, false);
  assert.equal(current.session().status, "Stopped by user");
  assert.equal(current.session().token, "");
});
test("URL change and tab close stop collection", async () => {
  const current = worker();
  await current.start();
  current.listeners.updated(7, {url: "https://example.test/history?game=2#/completed"});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(current.session().running, false);
  assert.match(current.session().status, /URL changed/);
  await current.start();
  current.listeners.removed(7);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(current.session().running, false);
  assert.match(current.session().status, /closed/);
});

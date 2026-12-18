"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {webcrypto} = require("node:crypto");

test("all shipped extension scripts pass JavaScript syntax compilation", () => {
  for (const script of ["background.js", "content.js", "popup.js", "extraction.js"]) {
    const code = fs.readFileSync(path.join(__dirname, "..", script), "utf8");
    assert.doesNotThrow(() => new vm.Script(code, {filename: script}));
  }
});

test("popup forwards explicit confirmation and clears token after Start", async () => {
  const messages = [];
  const elements = Object.fromEntries(["status", "start", "stop", "endpoint", "token", "selector",
    "authorized", "interval", "connection", "pairing", "last-sync", "database-count", "database-gaps",
    "latest-period", "counts", "visible", "pending", "error"]
    .map(id => [id, {listeners: {}, value: "", checked: false,
      addEventListener(type, listener) { this.listeners[type] = listener; }}]));
  elements.endpoint.value = "http://127.0.0.1:8765";
  elements.token.value = "s".repeat(43);
  elements.selector.value = "table.history";
  elements.interval.value = "4";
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
  assert.equal(start.intervalSeconds, 4);
  assert.equal(elements.token.value, "");
  await elements.stop.listeners.click();
  assert.equal(messages.some(message => message.type === "wingo:stop-request"), true);
});

const origin = `chrome-extension://${"a".repeat(32)}/`;
const page = "https://example.test/history?game=1#/completed";
const popup = {url: `${origin}popup.html`};
const token = "s".repeat(43);
const row = {period_id: "000123", number: "5", colour: "green+violet", size: "big"};

function worker(fetchImplementation = async (_, options) => response(JSON.parse(options.body)), {
  local = {}, pairing = {running: true, protocol_version: 1, game_id: "wingo-30s", source_id: "test-chrome"},
} = {}) {
  const state = {storage: {}, local, injections: [], tabMessages: [], fetches: [],
    healthRequests: [], listeners: {}, now: Date.now()};
  const clock = class extends Date { static now() { return state.now; } };
  const chrome = {
    storage: {
      session: {
        get: async key => ({[key]: structuredClone(state.storage[key])}),
        set: async value => { Object.assign(state.storage, structuredClone(value)); }
      },
      local: {
        setAccessLevel: async () => {},
        get: async key => ({[key]: structuredClone(state.local[key])}),
        set: async value => { Object.assign(state.local, structuredClone(value)); },
        remove: async key => { delete state.local[key]; }
      }
    },
    runtime: {getURL: suffix => origin + suffix,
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
    chrome, URL, AbortSignal, AbortController, TextEncoder, crypto: webcrypto, Date: clock,
    fetch: async (...args) => {
      if (args[0].endsWith("/health")) {
        state.healthRequests.push(args);
        return {ok: true, json: async () => pairing};
      }
      state.fetches.push(args);
      return fetchImplementation(...args);
    },
    setTimeout: callback => { queueMicrotask(callback); return 1; }
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../background.js"), "utf8"), context);
  state.message = (message, sender = popup) => context.handleMessage(message, sender);
  state.start = overrides => state.message({
    type: "wingo:start", authorized: true, token,
    endpoint: "http://127.0.0.1:8765", selector: "table", ...overrides
  });
  state.session = () => state.storage.wingoCollectionSession;
  state.pending = () => state.local.wingoHistoricalOutbox;
  state.settle = async () => {
    let work;
    while ((work = vm.runInContext("delivery", context))) await work;
  };
  state.batch = overrides => state.message({
    type: "wingo:batch", sessionId: state.session().id, scan: {tableFound: true},
    collectedAt: "2026-12-16T00:00:00.000Z", rows: [row], ...overrides
  }, {tab: {id: 7}, frameId: 0, url: page});
  return state;
}

function response(payload, replayed = false) {
  return {ok: true, json: async () => ({ok: true, version: payload.version,
    batch_id: payload.batch_id, replayed, counts: {inserted: 1}})};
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
    popup
  ]) assert.equal((await current.message(message, sender)).continue, false);
  assert.equal(current.fetches.length, 0);
  assert.equal((await current.batch()).continue, true);
  await current.settle();
  assert.equal(current.fetches.length, 1);
  assert.equal(current.fetches[0][0], "http://127.0.0.1:8765/collect");
  assert.equal(current.fetches[0][1].headers.Authorization, `Bearer ${token}`);
  assert.equal(current.fetches[0][1].credentials, "omit");
  const payload = JSON.parse(current.fetches[0][1].body);
  assert.equal(payload.version, 1);
  assert.equal(payload.game_id, "wingo-30s");
  assert.equal(payload.source_id, "test-chrome");
  assert.equal(payload.rows[0].period_id, "000123");
  assert.equal(current.healthRequests.length, 2);
  assert.equal((await current.message(message, {
    tab: {id: 7}, frameId: 0, url: page + "/changed",
  })).continue, false);
  assert.equal(current.session().running, false);
  assert.equal(current.fetches.length, 1);
});
test("validation/authentication failures stop without retry and clear token", async () => {
  const current = worker(async () => ({ok: false, status: 401,
    json: async () => ({error: "Invalid collection session token."})}));
  await current.start();
  assert.equal((await current.batch()).continue, true);
  await current.settle();
  assert.equal(current.fetches.length, 1);
  assert.equal(current.session().running, false);
  assert.equal(current.session().token, "");
  assert.match(current.session().error, /token/);
  assert.ok(current.pending());
});
test("transient retries keep an identical batch across re-pairing", async () => {
  const current = worker(async () => { throw new Error("Local bridge is unavailable."); });
  await current.start();
  assert.equal((await current.batch()).continue, true);
  await current.settle();
  assert.equal(current.fetches.length, 3);
  assert.equal(current.session().connection, "Retrying");
  const body = current.fetches[0][1].body;
  assert.equal(new Set(current.fetches.map(([, options]) => options.body)).size, 1);
  assert.ok(current.pending());
  assert.equal(JSON.stringify(current.local).includes(token), false);
  assert.equal(JSON.stringify(current.local).includes(page), false);

  const restarted = worker(async (_, options) => response(JSON.parse(options.body), true),
    {local: {wingoHistoricalOutbox: structuredClone(current.pending()[0])}});
  await restarted.start({token: "r".repeat(43)});
  assert.equal((await restarted.batch()).continue, true);
  await restarted.settle();
  assert.equal(restarted.fetches[0][1].body, body);
  assert.equal(restarted.pending(), undefined);
  assert.equal(restarted.session().replayed, true);
  await restarted.batch();
  await restarted.settle();
  assert.equal(restarted.fetches.length, 1);
});
test("in-flight response cannot overwrite a user's Stop status", async () => {
  let finish;
  const current = worker(() => new Promise(resolve => { finish = resolve; }));
  await current.start();
  const pending = current.batch();
  while (!finish) await new Promise(resolve => setImmediate(resolve));
  await current.message({type: "wingo:stop-request"});
  finish(response(JSON.parse(current.fetches[0][1].body)));
  assert.equal((await pending).continue, true);
  await current.settle();
  assert.equal(current.session().status, "Stopped by user");
  assert.equal(current.pending().length, 1);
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

test("a different desktop page scope is rejected before injection", async () => {
  const current = worker(undefined, {
    pairing: {running: true, protocol_version: 1, game_id: "g", source_id: "s", page_sha256: "0".repeat(64)},
  });
  await assert.rejects(current.start(), /different history page/);
  assert.equal(current.injections.length, 0);
});


test("visible scans stage newly seen and conflicting outcomes during retry backoff", async () => {
  let online = false;
  const current = worker(async (_, options) => {
    if (!online) throw new Error("Local bridge unavailable");
    return response(JSON.parse(options.body));
  });
  await current.start();
  await current.batch();
  await current.settle();
  const next = {...row, period_id: "000124"};
  const conflict = {...row, number: "1"};
  await current.batch({rows: [row, next, conflict]});
  await current.settle();
  assert.equal(current.fetches.length, 3);
  assert.equal(current.pending().length, 2);
  assert.deepEqual(current.pending()[1].rows.map(item => item.number), ["5", "1"]);
  const ids = current.pending().map(item => item.id);
  online = true;
  current.now += 21000;
  await current.batch({rows: [row, next, conflict]});
  await current.settle();
  assert.equal(current.session().connection, "Connected");
  assert.equal(current.pending(), undefined);
  assert.deepEqual(current.fetches.slice(3).map(([, options]) => JSON.parse(options.body).batch_id), ids);
  assert.equal(current.fetches[3][1].body, current.fetches[0][1].body);
});

test("the configured interval and exact receiver database facts reach the popup", async () => {
  const pairing = {running: true, protocol_version: 1, game_id: "g", source_id: "s",
    database_count: 42, latest_completed_period: "00000000000000001234", missing_periods: "99"};
  const current = worker(undefined, {pairing});
  await assert.rejects(current.start({intervalSeconds: 1}), /2 to 300/);
  await current.start({intervalSeconds: 3});
  assert.equal(current.tabMessages[0].message.session.intervalSeconds, 3);
  const status = await current.message({type: "wingo:status"});
  assert.equal(status.intervalSeconds, 3);
  assert.equal(status.database.count, 42);
  assert.equal(status.database.latest, "00000000000000001234");
  assert.equal(status.database.gaps, "99");
});

test("a definitively rejected batch stays local and later valid batches are sent", async () => {
  const current = worker(async (_, options) => {
    const payload = JSON.parse(options.body);
    return payload.rows[0].timestamp ? {ok: false, status: 422} : response(payload);
  });
  await current.start();
  await current.batch({rows: [{...row, timestamp: "invalid"}]});
  await current.settle();
  assert.equal(current.pending()[0].rejected, true);
  assert.equal(current.session().running, true);
  await current.batch({rows: [row]});
  await current.settle();
  assert.equal(current.fetches.length, 2);
  assert.equal(current.pending().length, 1);
  const restarted = worker(undefined, {local: current.local});
  await restarted.start();
  await restarted.settle();
  assert.equal(restarted.fetches.length, 0);
  const status = await restarted.message({type: "wingo:status"});
  assert.equal(status.pending, 0);
  assert.equal(status.rejected, 1);
});

test("the simulator authenticates a restarted receiver at a new port without reusing the bearer", async () => {
  const {createHmac} = require("node:crypto");
  const signer = value => createHmac("sha256", token).update(value).digest("hex");
  const initial = "http://127.0.0.1:8765";
  let address = initial;
  let generation = "1".repeat(32);
  let healthAvailable = true;
  const demoPath = "/phase5a-demo.html";
  const state = {
    saved: {}, current: {}, injected: [], alarm: null, bearerRequests: [],
    tab: {id: 10, url: initial + demoPath},
  };
  const local = {
    setAccessLevel: async () => {},
    get: async key => ({[key]: structuredClone(state.saved[key])}),
    set: async values => Object.assign(state.saved, structuredClone(values)),
    remove: async key => { delete state.saved[key]; },
  };
  const observe = () => ({addListener() {}});
  const context = vm.createContext({
    URL, AbortSignal, AbortController, TextEncoder, crypto: webcrypto, Date, setTimeout,
    chrome: {
      storage: {local, session: {
        get: async key => ({[key]: structuredClone(state.current[key])}),
        set: async values => Object.assign(state.current, structuredClone(values)),
      }},
      alarms: {onAlarm: observe(), create: async name => {state.alarm = name;},
        clear: async () => {state.alarm = null;}},
      tabs: {
        query: async options => options.url && options.url !== state.tab.url ? [] : [state.tab],
        create: async ({url}) => (state.tab = {id: 11, url}),
        sendMessage: async () => ({ok: true}), onUpdated: observe(), onRemoved: observe(),
      },
      runtime: {getURL: suffix => origin + suffix, onMessage: observe(),
        sendNativeMessage: async () => ({key: token})},
      scripting: {executeScript: async ({target}) => state.injected.push(target.tabId)},
    },
    fetch: async (url, options) => {
      const parsed = new URL(url);
      if (parsed.origin !== address) throw new Error("Unavailable");
      if (parsed.pathname.startsWith("/simulator-proof/")) {
        assert.equal(options.headers.Authorization, undefined);
        const nonce = parsed.pathname.split("/").at(-1);
        return {ok: true, json: async () => ({generation,
          proof: signer(`wingo-simulator-proof:${parsed.host}:${nonce}:${generation}`)})};
      }
      state.bearerRequests.push(options.headers.Authorization);
      assert.equal(options.headers.Authorization, "Bearer " + signer("wingo-simulator-bearer:" + generation));
      if (!healthAvailable) return {ok: false, status: 503};
      return {ok: true, json: async () => ({
        running: true, demo: true, protocol_version: 1, game_id: "demo", source_id: "simulator",
      })};
    },
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../background.js"), "utf8"), context);
  const started = await context.handleMessage({
    type: "wingo:start", authorized: true, token: "", selector: "table", intervalSeconds: 10,
  }, popup);
  assert.equal(started.ok, true);
  assert.equal(state.current.wingoCollectionSession.selector, "table.history, .history-rows");
  assert.equal(state.alarm, "wingoSimulatorReconnect");
  const originalScope = state.current.wingoCollectionSession.scope;
  const savedPairing = structuredClone(state.saved.wingoPairedSimulator);
  healthAvailable = false;
  await assert.rejects(context.handleMessage({
    type: "wingo:start", authorized: true, token: "", selector: "table", intervalSeconds: 10,
  }, popup), /receiver is unavailable/i);
  assert.deepEqual(state.saved.wingoPairedSimulator, savedPairing);

  healthAvailable = true;
  state.current = {}; // Chrome has ended the prior extension session.
  address = "http://127.0.0.1:8766";
  generation = "2".repeat(32); // A new desktop listener now owns the pairing.
  await context.restoreSimulator();
  const restored = state.current.wingoCollectionSession;
  assert.equal(restored.endpoint, address);
  assert.equal(restored.scope, originalScope);
  assert.notEqual(state.bearerRequests[0], state.bearerRequests.at(-1));
  assert.deepEqual(state.injected, [10, 11]);

  await context.handleMessage({type: "wingo:stop-request"}, popup);
  await context.restoreSimulator();
  assert.equal(state.saved.wingoPairedSimulator, undefined);
  assert.equal(state.current.wingoCollectionSession.running, false);
  assert.equal(state.alarm, null);
});

"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {webcrypto} = require("node:crypto");

test("all shipped extension scripts pass JavaScript syntax compilation", () => {
  for (const script of ["background.js", "content.js", "popup.js", "extraction.js", "panel-ui.js"]) {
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
  sessionStorage = {},
  signals = AbortSignal,
} = {}) {
  const state = {storage: sessionStorage, local, injections: [], tabMessages: [], fetches: [],
    healthRequests: [], listeners: {}, now: Date.now()};
  const clock = class extends Date {
    constructor(...args) { super(...(args.length ? args : [state.now])); }
    static now() { return state.now; }
  };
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
    chrome, URL, AbortSignal: signals, AbortController, TextEncoder, crypto: webcrypto, Date: clock,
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
  state.resume = () => context.resumeCollection();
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

test("floating panel receives only the selected session's public prediction fields", async () => {
  const current = worker(undefined, {pairing: {running: true, protocol_version: 1,
    game_id: "wingo-30s", source_id: "test-chrome", latest_completed_period: "000123",
    prediction: {period_id: "000124", number: 0, colour: "red+violet", size: "small",
      state: "ready", expires_at: new Date(Date.now() + 30000).toISOString()}}});
  await current.start();
  const message = {type: "wingo:panel", sessionId: current.session().id};
  const sender = {tab: {id: 7}, frameId: 0, url: page};
  const panel = await current.message(message, sender);
  assert.equal(panel.prediction.number, 0);
  assert.equal(panel.prediction.period_id, "000124");
  assert.equal(JSON.stringify(panel).includes(token), false);
  assert.equal(panel.endpoint, undefined);
  assert.equal(panel.url, undefined);
  assert.equal((await current.message(message, {...sender, frameId: 1})).continue, false);
  assert.equal((await current.message(message, {...sender, tab: {id: 8}})).continue, false);
  await current.batch({rows: [{...row, period_id: "000124", number: "0",
    colour: "red+violet", size: "small"}]});
  const completed = await current.message(message, sender);
  assert.equal(completed.prediction.state, "waiting");
  assert.equal(completed.prediction.period_id, "000125");
  current.now += 31000;
  assert.equal((await current.message(message, sender)).prediction.state, "waiting");
});

test("panel refreshes live predictions without collecting new website rows", async () => {
  const pairing = {running: true, protocol_version: 1, game_id: "wingo-30s",
    source_id: "test-chrome", latest_completed_period: "000123"};
  const current = worker(undefined, {pairing});
  await current.start();
  await current.settle();
  pairing.prediction = {period_id: "000124", number: 7, colour: "green", size: "big",
    state: "ready", expires_at: new Date(current.now + 30000).toISOString()};
  current.now += 2100;
  const panel = await current.message({type: "wingo:panel", sessionId: current.session().id},
    {tab: {id: 7}, frameId: 0, url: page});
  assert.equal(panel.prediction.number, 7);
  assert.equal(current.healthRequests.length, 2);
  assert.equal(current.fetches.length, 0);
});

test("Research Preview keeps its authoritative independent categories, scores and expired snapshot", async () => {
  const preview = {mode: "research_preview", validation: "unvalidated_research",
    model_name: "Selected Features", model_version: 4, snapshot_id: 42,
    state: "ready", period_id: "000124", after_period: "000123", number: 0, colour: "green", size: "big",
    probabilities: {number: 0.11, colour: 0.46, size: 0.52},
    probability_text: {number: "11.00%", colour: "46.00%", size: "52.00%"},
    expires_at: new Date(Date.now() + 30000).toISOString(),
    wrong_streaks: {number: {minimum: 1, maximum: 3, average: 2, current: 2}},
    results: [], last_result: null};
  const current = worker(undefined, {pairing: {running: true, protocol_version: 1,
    game_id: "wingo-30s", source_id: "test-chrome", latest_completed_period: "000123", prediction: preview}});
  await current.start();
  await current.settle();
  const sender = {tab: {id: 7}, frameId: 0, url: page};
  const message = {type: "wingo:panel", sessionId: current.session().id};
  const read = await current.message(message, sender);
  assert.equal(read.prediction.number, 0);
  assert.equal(read.prediction.colour, "green");
  assert.equal(read.prediction.size, "big");
  assert.equal(read.prediction.snapshot_id, 42);
  assert.equal(read.prediction.probability_text.colour, "46.00%");
  assert.equal(read.prediction.wrong_streaks.number.current, 2);
  current.now += 31000;
  const expired = await current.message(message, sender);
  assert.equal(expired.prediction.state, "expired");
  assert.equal(expired.prediction.number, 0);
  assert.equal(expired.prediction.probabilities.number, 0.11);
});

test("One model per category keeps each category's model and track record, and drops unsafe names", async () => {
  const record = {accuracy: 0.434, chance: 0.4, evaluated: 479, current_win: 0, longest_win: 7,
    current_loss: 2, longest_loss: 7};
  const preview = {mode: "research_preview", validation: "unvalidated_research",
    model_name: "One model per category", model_version: null, snapshot_id: 42,
    models: {colour: "Bayesian v6", size: "<b>x</b>", number: "Big/Small pattern v9"},
    track: {colour: record, size: {...record, accuracy: 9}, number: record},
    state: "ready", period_id: "000124", after_period: "000123", number: 0, colour: "green", size: "big",
    probabilities: {number: 0.11, colour: 0.46, size: 0.52},
    expires_at: new Date(Date.now() + 30000).toISOString(),
    wrong_streaks: {}, results: [], last_result: null};
  const current = worker(undefined, {pairing: {running: true, protocol_version: 1,
    game_id: "wingo-30s", source_id: "test-chrome", latest_completed_period: "000123", prediction: preview}});
  await current.start();
  await current.settle();
  const read = await current.message({type: "wingo:panel", sessionId: current.session().id},
    {tab: {id: 7}, frameId: 0, url: page});
  assert.equal(read.prediction.state, "ready");
  assert.equal(read.prediction.model_name, "One model per category");
  assert.equal(read.prediction.colour, "green");
  assert.equal(read.prediction.models.colour, "Bayesian v6");
  assert.equal(read.prediction.models.number, "Big/Small pattern v9");
  assert.equal(read.prediction.models.size, undefined);
  assert.equal(read.prediction.track.colour.longest_loss, 7);
  assert.equal(read.prediction.track.size.accuracy, null);
});

function readyPreview(model_name, model_version) {
  const record = {accuracy: 0.434, chance: 0.4, evaluated: 479, current_win: 0, longest_win: 7,
    current_loss: 2, longest_loss: 7};
  return {mode: "research_preview", validation: "unvalidated_research", model_name, model_version,
    snapshot_id: 42, models: {}, track: {colour: record, size: record, number: record},
    state: "ready", period_id: "000124", after_period: "000123", number: 0, colour: "green", size: "big",
    probabilities: {number: 0.11, colour: 0.46, size: 0.52},
    expires_at: new Date(Date.now() + 30000).toISOString(),
    wrong_streaks: {}, results: [], last_result: null};
}

async function panelRead(prediction) {
  const current = worker(undefined, {pairing: {running: true, protocol_version: 1,
    game_id: "wingo-30s", source_id: "test-chrome", latest_completed_period: "000123", prediction}});
  await current.start();
  await current.settle();
  return current.message({type: "wingo:panel", sessionId: current.session().id},
    {tab: {id: 7}, frameId: 0, url: page});
}

test("Both research models reach the panel as two validated panes", async () => {
  const v4 = {...readyPreview("Selected Features", 4), number: 7, colour: "green", size: "big"};
  const category = {...readyPreview("One model per category", null), number: 3, colour: "green",
    size: "small", models: {colour: "Bayesian v6", size: "Bayesian v6", number: "Big/Small pattern v9"}};
  const both = {...v4, view: "both", panes: {selected_features: v4, per_category: category}};
  const read = await panelRead(both);
  assert.equal(read.prediction.pane_title, "Selected Features v4");
  assert.equal(read.prediction.number, 7);
  assert.equal(read.prediction.second.pane_title, "Bayesian + number");
  assert.equal(read.prediction.second.number, 3);
  assert.equal(read.prediction.second.models.number, "Big/Small pattern v9");
  assert.equal(read.prediction.track.colour.longest_loss, 7); // v4 keeps its track record now.
  const broken = await panelRead({...both, panes: {selected_features: v4,
    per_category: {model_name: "<b>x</b>"}}});
  assert.equal(broken.prediction.number, 7);
  assert.equal(broken.prediction.second, undefined);
  assert.equal(broken.prediction.pane_title, undefined);
});

test("Research Preview uses the authoritative database latest period when a cached preview is stale", async () => {
  const preview = {mode: "research_preview", validation: "unvalidated_research",
    model_name: "Selected Features", model_version: 4, snapshot_id: 42,
    state: "expired", period_id: "20261219100052617", after_period: "20261219100052616",
    number: 7, colour: "green", size: "big",
    probabilities: {number: 0.11, colour: 0.46, size: 0.52},
    expires_at: new Date(Date.now() - 1000).toISOString(),
    reason: "Estimate expired · awaiting a fresh original result.",
    wrong_streaks: {}, results: [], last_result: null};
  const current = worker(undefined, {pairing: {running: true, protocol_version: 1,
    game_id: "wingo-30s", source_id: "test-chrome",
    latest_completed_period: "20261219100052648", prediction: preview}});
  await current.start();
  await current.settle();
  const panel = await current.message({type: "wingo:panel", sessionId: current.session().id},
    {tab: {id: 7}, frameId: 0, url: page});
  assert.equal(panel.prediction.period_id, "20261219100052649");
  assert.equal(panel.prediction.after_period, "20261219100052648");
  assert.equal(panel.prediction.number, null);
  assert.equal(panel.prediction.state, "waiting");
  assert.match(panel.prediction.reason, /stored preview target is stale/);
});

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
  assert.deepEqual(Array.from(current.injections[0].files), ["extraction.js", "panel-ui.js", "content.js"]);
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
test("the next prediction is read while the desktop is still checking the batch", async () => {
  let finish;
  const current = worker(() => new Promise(resolve => { finish = resolve; }));
  await current.start();
  await current.batch();
  while (!finish) await new Promise(resolve => setImmediate(resolve));
  const before = current.healthRequests.length;
  await current.message({type: "wingo:status"});
  assert.equal(current.healthRequests.length, before + 1);
  assert.equal(current.pending().length, 1); // Still waiting for its acknowledgement.
  finish(response(JSON.parse(current.fetches[0][1].body)));
  await current.settle();
  assert.equal((current.pending() ?? []).length, 0);
  assert.equal(current.session().running, true);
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


test("healthy receiver and historical database sync never imply a current collection", async () => {
  const current = worker(undefined, {pairing: {running: true, protocol_version: 1,
    game_id: "wingo-30s", source_id: "test-chrome", last_successful_sync: "2026-12-19T00:00:00Z"}});
  await current.start();
  let status = await current.message({type: "wingo:status"});
  assert.equal(status.connection, "Connected");
  assert.match(status.collection, /waiting for the first visible scan/);
  current.now += 100000;
  status = await current.message({type: "wingo:status"});
  assert.equal(status.connection, "Connected");
  assert.match(status.collection, /Collector stale/);
  await current.batch();
  await current.settle();
  status = await current.message({type: "wingo:status"});
  assert.match(status.collection, /Collection verified/);
});

test("suspended worker resumes durable outbox without another DOM scan or new authorization", async () => {
  const offline = worker(async () => { throw new Error("offline"); });
  await offline.start();
  await offline.batch();
  await offline.settle();
  const saved = structuredClone(offline.storage);
  saved.wingoCollectionSession.retryAfter = 0;
  const batchId = offline.pending()[0].id;
  const restarted = worker(undefined, {local: offline.local, sessionStorage: saved});
  await restarted.resume();
  await restarted.settle();
  assert.equal(restarted.pending(), undefined);
  assert.equal(restarted.fetches.length, 1);
  assert.equal(JSON.parse(restarted.fetches[0][1].body).batch_id, batchId);
  assert.equal(restarted.injections.length, 0);
  assert.equal(restarted.tabMessages[0].message.type, "wingo:ping");
});

test("unexpected scan failure is visible while preserving the authorized session", async () => {
  const current = worker();
  await current.start();
  const sender = {tab: {id: 7}, frameId: 0, url: page};
  await current.message({type: "wingo:scan-error", sessionId: current.session().id}, sender);
  assert.match((await current.message({type: "wingo:status"})).collection, /scan failed/);
  assert.equal(current.session().running, true);
  await current.batch();
  await current.settle();
  assert.equal(current.session().captureError, "");
  assert.equal(current.fetches.length, 1);
});

test("runtime listener ignores unrelated internal messages", () => {
  const current = worker();
  let replied = false;
  const result = current.listeners.message({type: "unrelated"}, popup, () => { replied = true; });
  assert.equal(result, false);
  assert.equal(replied, false);
});


test("hidden tabs pause visible collection while their durable queue remains usable", async () => {
  const current = worker();
  await current.start();
  const sender = {tab: {id: 7}, frameId: 0, url: page};
  await current.message({type: "wingo:sync", sessionId: current.session().id, visibility: "hidden"}, sender);
  const paused = await current.message({type: "wingo:status"});
  assert.equal(paused.connection, "Connected");
  assert.match(paused.collection, /paused.*hidden/);
  await current.batch();
  await current.settle();
  assert.match((await current.message({type: "wingo:status"})).collection, /Collection verified/);
});

test("row-selection failure is actionable and discovery counters are sanitized", async () => {
  const current = worker();
  await current.start();
  await current.batch({rows: [], scan: {tableFound: true, layout: {
    kind: "rows", problem: "rows_unmatched", fields: ["period_id", "number"], rows: 0,
    candidates: 400, visibleCandidates: 12, groups: 3, selectedRows: 0,
    token: "must not appear", arbitrary: "must not appear"}}});
  await current.settle();
  const status = await current.message({type: "wingo:status"});
  assert.match(status.status, /Period column/);
  assert.match(status.collection, /row selector and column order/);
  assert.equal(status.scan.layout.candidates, 400);
  assert.equal(status.scan.layout.visibleCandidates, 12);
  assert.equal(status.scan.layout.selectedRows, 0);
  assert.equal(JSON.stringify(status).includes("must not appear"), false);
  assert.equal(current.fetches.length, 0);
  await current.batch();
  await current.settle();
  assert.match((await current.message({type: "wingo:status"})).collection, /Collection verified/);
});

test("an acknowledgement timeout retains the exact batch and identifies the failed stage", async () => {
  const current = worker(async (_, options) => {
    options.signal.throwIfAborted();
  }, {signals: {any: AbortSignal.any.bind(AbortSignal),
    timeout: () => AbortSignal.abort(new DOMException("Delayed acknowledgement", "TimeoutError"))}});
  await current.start();
  await current.batch();
  await current.settle();
  const ids = current.fetches.map(([, options]) => JSON.parse(options.body).batch_id);
  assert.equal(ids.length, 3);
  assert.equal(new Set(ids).size, 1);
  assert.equal(current.pending()[0].id, ids[0]);
  assert.match(current.session().error, /acknowledge within 25 seconds.*kept locally/);
  assert.equal(current.session().connection, "Retrying");
});

test("reconnection prioritizes new visible periods while retaining every captured batch", async () => {
  const offline = worker(async () => { throw new Error("offline"); });
  await offline.start();
  for (const period_id of ["000123", "000124", "000125"]) {
    await offline.batch({rows: [{...row, period_id}]});
    await offline.settle();
  }
  const queued = structuredClone(offline.pending());
  assert.equal(queued.length, 3);
  const saved = structuredClone(offline.storage);
  saved.wingoCollectionSession.retryAfter = 0;
  const recovered = worker(undefined, {local: offline.local, sessionStorage: saved});
  await recovered.resume();
  await recovered.settle();
  const delivered = recovered.fetches.map(([, options]) => JSON.parse(options.body));
  assert.deepEqual(delivered.map(batch => batch.rows[0].period_id), ["000125", "000124", "000123"]);
  assert.deepEqual(delivered.map(batch => batch.batch_id), queued.map(batch => batch.id).reverse());
  assert.equal(recovered.pending(), undefined);
});

test("a long queue refreshes the public snapshot before its last acknowledgement", async () => {
  const offline = worker(async () => { throw new Error("offline"); });
  await offline.start();
  for (const period_id of ["000123", "000124", "000125"]) {
    await offline.batch({rows: [{...row, period_id}]});
    await offline.settle();
  }
  const saved = structuredClone(offline.storage);
  saved.wingoCollectionSession.retryAfter = 0;
  const healthCounts = [];
  const online = worker(async (_, options) => {
    healthCounts.push(online.healthRequests.length);
    online.now += 31000;
    return response(JSON.parse(options.body));
  }, {local: offline.local, sessionStorage: saved});
  await online.resume();
  await online.settle();
  assert.equal(healthCounts.length, 3);
  assert.ok(healthCounts[1] > healthCounts[0]);
  assert.ok(healthCounts[2] > healthCounts[1]);
  assert.equal(online.pending(), undefined);
});

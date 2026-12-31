"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function collector({panelFailure = false, scanFailure = false, hidden = false} = {}) {
  const rows = [{period_id: "000123", number: "5", colour: "green+violet", size: "big"}];
  const intervals = [];
  let listener;
  let fail = scanFailure;
  const messages = [], timers = new Map();
  let timerId = 0;
  const context = vm.createContext({
    location: {href: "https://example.test/history", protocol: "https:"},
    document: {visibilityState: hidden ? "hidden" : "visible", addEventListener() {},
      createElement() { throw new Error("panel initialization failed"); }},
    WinGoPanelUI: panelFailure ? {} : null,
    WinGoHistoryExtractor: {normalizeLayout: value => value,
      readLayout() {
        if (fail) { fail = false; throw new TypeError("unexpected DOM failure"); }
        return {rows: [...rows],
          scan: {tableFound: true}};
      }},
    chrome: {runtime: {id: "fixture", onMessage: {addListener(fn) { listener = fn; }},
      sendMessage: async message => { messages.push(message); return {continue: true}; }}},
    Date, BigInt, performance, addEventListener() {},
    setInterval(fn) { intervals.push(fn); return intervals.length; },
    setTimeout(fn) { timers.set(++timerId, fn); return timerId; },
    clearTimeout(id) { timers.delete(id); }, clearInterval() {},
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../content.js"), "utf8"), context);
  const send = message => listener(message, {id: "fixture"}, () => {});
  return {messages, timers, rows, intervals, send, begin: () => send({type: "wingo:begin", session: {
    id: "authorized", url: "https://example.test/history", selector: "table", intervalSeconds: 2,
  }})};
}
const settle = async () => { for (let i = 0; i < 5; i++) await Promise.resolve(); };

test("floating panel initialization failure cannot stop authorized visible collection", async () => {
  const current = collector({panelFailure: true});
  assert.doesNotThrow(current.begin);
  await settle();
  assert.deepEqual(current.messages.map(message => message.type), ["wingo:panel-error", "wingo:batch"]);
  assert.equal(current.messages[1].rows[0].period_id, "000123");
});

test("unexpected extraction failure reports an internal error and the next scan recovers", async () => {
  const current = collector({scanFailure: true});
  current.begin();
  await settle();
  assert.equal(current.messages[0].type, "wingo:scan-error");
  assert.equal(current.messages[0].error, undefined); // No arbitrary page contents in diagnostics.
  [...current.timers.values()][0]();
  await settle();
  assert.equal(current.messages[1].type, "wingo:batch");
});

test("watchdog respects the configured interval and never reads a hidden page", async () => {
  const current = collector({hidden: true});
  current.begin();
  await settle();
  assert.equal(current.messages[0].type, "wingo:sync");
  current.send({type: "wingo:ping", sessionId: "authorized"});
  await settle();
  assert.equal(current.messages.length, 1);
  assert.equal(current.messages.some(message => message.type === "wingo:batch"), false);
});
test("a new result is sent at the next one-second look, and an unchanged table is not", async () => {
  const current = collector();
  current.begin();
  await settle();
  const look = current.intervals.at(-1);
  look();
  await settle();
  assert.equal(current.messages.length, 1);
  current.rows.unshift({period_id: "000124", number: "2", colour: "red", size: "small"});
  await new Promise(resolve => setTimeout(resolve, 30));
  look();
  await settle();
  assert.equal(current.messages.length, 2);
  assert.equal(current.messages[1].rows[0].period_id, "000124");
  assert.equal(current.timers.size, 1); // The scheduled scan is replaced, not doubled.
});

test("the one-second look never reads a hidden page", async () => {
  const current = collector({hidden: true});
  current.begin();
  await settle();
  current.intervals.at(-1)();
  await settle();
  assert.deepEqual(current.messages.map(message => message.type), ["wingo:sync"]);
});

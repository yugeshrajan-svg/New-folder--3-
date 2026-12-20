"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const parser = require("../extraction.js");

test("header aliases identify only explicit fields", () => {
  assert.deepEqual(parser.columnMapping(["Period ID", "Number", "Color", "Big/Small", "Time"]),
    {period_id: 0, number: 1, colour: 2, size: 3, timestamp: 4});
  assert.equal(parser.columnMapping(["Period ID", "Number"]), null);
  assert.throws(() => parser.columnMapping(["Period", "Period ID", "Number", "Colour", "Size"]),
    /Ambiguous/);
});
test("completed plain text preserves leading-zero periods and combines stated colour words", () => {
  const mapping = parser.columnMapping(["Period", "Number", "Colour", "Size"]);
  assert.deepEqual(parser.parseCells(["000123", "5", "Green Violet", "BIG"], mapping),
    {period_id: "000123", number: "5", colour: "green+violet", size: "big"});
  assert.equal(parser.parseCells(["000123", "5", "", ""], mapping), null);
});
test("pending or malformed results never become completed historical rows", () => {
  const mapping = parser.columnMapping(["Period", "Number", "Colour", "Size"]);
  for (const number of ["Pending", "?", "", "10", "5.0", "-1"]) {
    assert.equal(parser.parseCells(["123", number, "Red", "Small"], mapping), null);
  }
});
test("zero is a completed number while a zero status remains pending", () => {
  const mapping = parser.columnMapping(["Period", "Number", "Colour", "Size", "Completed"]);
  assert.deepEqual(parser.parseCells(["000108", "0", "Red Violet", "Small", "1"], mapping),
    {period_id: "000108", number: "0", colour: "red+violet", size: "small", completed: true});
  assert.equal(parser.classifyCells(["000108", "0", "Red Violet", "Small", "0"], mapping).status, "pending");
});
test("event timestamps are preserved only when explicitly shown", () => {
  const mapping = parser.columnMapping(["Period", "Number", "Colour", "Size", "Timestamp"]);
  assert.equal(parser.parseCells(["1", "2", "Red", "Small", "2026-12-16T00:00:00Z"], mapping).timestamp,
    "2026-12-16T00:00:00Z");
});
test("manifest has no website-wide access or browser-control privileges", () => {
  const manifest = JSON.parse(fs.readFileSync(path.join(__dirname, "../manifest.json"), "utf8"));
  assert.equal(manifest.manifest_version, 3);
  assert.deepEqual(manifest.permissions, ["activeTab", "scripting", "storage", "alarms", "nativeMessaging"]);
  assert.deepEqual(manifest.host_permissions, ["http://127.0.0.1/*"]);
  assert.equal(manifest.content_scripts, undefined);
});

test("game and completion fields come from visible cells and gaps keep exact period IDs", () => {
  const mapping = parser.columnMapping(["Period", "Number", "Colour", "Size", "Status", "Game ID"]);
  const seen = ["90071992547409930", "90071992547409932"];
  const row = parser.parseCells([seen[0], "5", "Purple Green", "Big", "Finished", "wingo-30s"], mapping);
  assert.deepEqual(row, {period_id: seen[0], number: "5", colour: "green+violet", size: "big",
    completed: true, game_id: "wingo-30s"});
  assert.equal(parser.classifyCells([seen[1], "8", "Red", "Big", "Pending", "wingo-30s"], mapping).status,
    "pending");
  assert.equal(parser.visibleGaps([...seen, seen[1]].map(period_id => ({period_id}))), "1");
});


test("date and series rollover never produces numeric backfill gaps", () => {
  const {visibleGaps} = require("../extraction.js");
  for (const [left, right] of [
    ["20261218100052880", "20261219100050001"],
    ["20261231100052880", "20270101100050001"],
    ["20280229100052880", "20280301100050001"],
    ["20261219100050001", "20261219100060001"],
  ]) assert.equal(visibleGaps([{period_id: left}, {period_id: right}]), "0");
  assert.equal(visibleGaps(["20261218100052878", "20261218100052880",
    "20261219100050001", "20261219100050004"].map(period_id => ({period_id}))), "3");
});

test("recorded incident gap endpoints agree with the desktop count", () => {
  const {visibleGaps} = require("../extraction.js");
  const fixture = require("../../tests/fixtures/sync-period-gaps.json");
  const total = fixture.gaps.reduce((count, pair) => count + BigInt(visibleGaps([
    {period_id: pair.left}, {period_id: pair.right},
  ])), 0n);
  assert.equal(total.toString(), String(fixture.within_scope_missing));
});

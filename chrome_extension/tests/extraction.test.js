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
  assert.deepEqual(parser.parseCells(["000123", "5", "", ""], mapping),
    {period_id: "000123", number: "5", colour: "", size: ""}); // never infer missing values
});
test("pending or malformed results never become completed historical rows", () => {
  const mapping = parser.columnMapping(["Period", "Number", "Colour", "Size"]);
  for (const number of ["Pending", "?", "", "10", "5.0", "-1"]) {
    assert.equal(parser.parseCells(["123", number, "Red", "Small"], mapping), null);
  }
});
test("event timestamps are preserved only when explicitly shown", () => {
  const mapping = parser.columnMapping(["Period", "Number", "Colour", "Size", "Timestamp"]);
  assert.equal(parser.parseCells(["1", "2", "Red", "Small", "2026-12-16T00:00:00Z"], mapping).timestamp,
    "2026-12-16T00:00:00Z");
});
test("manifest has no website-wide access or browser-control privileges", () => {
  const manifest = JSON.parse(fs.readFileSync(path.join(__dirname, "../manifest.json"), "utf8"));
  assert.equal(manifest.manifest_version, 3);
  assert.deepEqual(manifest.permissions, ["activeTab", "scripting", "storage"]);
  assert.deepEqual(manifest.host_permissions, ["http://127.0.0.1/*"]);
  assert.equal(manifest.content_scripts, undefined);
});

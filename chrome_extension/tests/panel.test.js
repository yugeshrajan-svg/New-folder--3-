"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const {values} = require("../panel-ui.js");
const fs = require("node:fs");
const path = require("node:path");
const os = require("node:os");
const {execFileSync} = require("node:child_process");
const {pathToFileURL} = require("node:url");

function state(number = 0) {
  return {running: true, connection: "Connected", prediction: {
    period_id: "20261220000000001", number, state: "ready",
    expires_at: new Date(Date.now() + 30000).toISOString(),
  }};
}

test("a pane title names its model in the panel header", () => {
  const view = values({running: true, connection: "Connected", prediction: {
    mode: "research_preview", validation: "unvalidated_research", pane_title: "Bayesian + number",
    period_id: "000124", number: 3, colour: "green", size: "small", state: "ready",
    probabilities: {colour: .4, size: .5, number: .1},
    expires_at: new Date(Date.now() + 30000).toISOString()}});
  assert.equal(view.paneTitle, "Bayesian + number");
  assert.equal(values(state()).paneTitle, null);
  const unknown = values({running: true, connection: "Connected", prediction: {
    mode: "research_preview", validation: "unvalidated_research", pane_title: "<b>x</b>"}});
  assert.equal(unknown.paneTitle, null);
});

test("three cards share the exact period and handle zero and overlapping violet", () => {
  const zero = values(state());
  assert.equal(zero.number, "0");
  assert.equal(zero.colour, "Red + Violet");
  assert.equal(zero.size, "Small");
  assert.equal(zero.period, "20261220000000001");
  assert.equal(values(state(5)).colour, "Green + Violet");
  assert.equal(values(state(5)).size, "Big");
});

test("expired, disconnected and invalid predictions clear all three cards", () => {
  const expired = state();
  expired.prediction.expires_at = new Date(Date.now() - 1).toISOString();
  const invalid = state(20);
  const unsafePeriod = state();
  unsafePeriod.prediction.period_id = "<script>unsafe</script>";
  for (const sample of [expired, invalid, unsafePeriod, {...state(), running: false},
    {...state(), connection: "Retrying"}]) {
    const view = values(sample);
    assert.equal(view.ready, false);
    for (const key of ["number", "size", "colour"]) assert.equal(view[key], "No estimate");
  }
});

test("Preview renders low-score candidate categories without champion gating or recomputing labels", () => {
  const raw = state(0);
  Object.assign(raw.prediction, {mode: "research_preview", validation: "unvalidated_research",
    model_name: "Selected Features", model_version: 4, colour: "green", size: "big",
    probabilities: {number: 0.11, colour: 0.46, size: 0.52},
    probability_text: {number: "11.00%", colour: "46.00%", size: "52.00%"}});
  const view = values(raw);
  assert.equal(view.number, "0");
  assert.equal(view.colour, "Green");
  assert.equal(view.size, "Big");
  assert.equal(view.probability_text.colour, "46.00%");
  const expired = values(raw, Date.now() + 31000);
  assert.equal(expired.number, "No estimate");
  assert.equal(expired.ready, false);
  assert.match(expired.reason, /Expired preview/);
  raw.prediction.number = null;
  raw.prediction.state = "waiting";
  assert.equal(values(raw).number, "Waiting");
});

const chrome = [process.env.CHROME_PATH,
  "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
  "/usr/bin/google-chrome", "/usr/bin/chromium",
].find(file => file && fs.existsSync(file));

test("real floating panel isolates history, collapses, expires and stops cleanly", {
  skip: chrome ? false : "Chrome is not installed",
}, () => {
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), "wingo-panel-"));
  try {
    const page = pathToFileURL(path.join(__dirname, "fixtures/content-panel.html")).href;
    const dom = execFileSync(chrome, ["--headless", "--disable-gpu", "--no-first-run",
      "--no-default-browser-check", "--user-data-dir=" + profile, "--window-size=360,900",
      "--virtual-time-budget=2000", "--dump-dom", page],
    {encoding: "utf8", timeout: 60000, stdio: ["ignore", "pipe", "ignore"]});
    const match = /<pre id="result">([^]*?)<\/pre>/.exec(dom);
    assert.ok(match, "the floating panel fixture completed");
    const result = JSON.parse(match[1]);
    assert.deepEqual(result.values, ["Red + Violet", "Small", "0"]);
    assert.deepEqual(result.periods, ["000101", "000101", "000101"]);
    for (const key of ["closed", "isolated", "fits", "collapsed", "expired", "removed",
      "orphanRemoved", "singlePanel"]) {
      assert.equal(result[key], true, key);
    }
    assert.deepEqual(result.collectedPeriods, ["000100"]);
  } finally {
    assert.ok(path.resolve(profile).startsWith(path.resolve(os.tmpdir()) + path.sep));
    fs.rmSync(profile, {recursive: true, force: true});
  }
});

function twoPanels(width) {
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), "wingo-two-panels-"));
  try {
    const page = pathToFileURL(path.join(__dirname, "fixtures/two-panels.html")).href;
    const dom = execFileSync(chrome, ["--headless", "--disable-gpu", "--no-first-run",
      "--no-default-browser-check", "--user-data-dir=" + profile, `--window-size=${width},900`,
      "--virtual-time-budget=5000", "--dump-dom", page],
    {encoding: "utf8", timeout: 60000, stdio: ["ignore", "pipe", "ignore"]});
    const match = /<pre id="result">([^]*?)<\/pre>/.exec(dom);
    assert.ok(match, "the two-panel fixture completed");
    return JSON.parse(match[1]);
  } finally {
    assert.ok(path.resolve(profile).startsWith(path.resolve(os.tmpdir()) + path.sep));
    fs.rmSync(profile, {recursive: true, force: true});
  }
}

test("Both research models open a second panel beside the first, each with its own model", {
  skip: chrome ? false : "Chrome is not installed",
}, () => {
  const result = twoPanels(900);
  assert.equal(result.panels, 2);
  assert.deepEqual(result.brands, ["SELECTED FEATURES V4", "BAYESIAN + NUMBER"]);
  assert.deepEqual(result.numbers, ["7", "3"]);
  assert.equal(result.secondHasHistory, false);
  for (const key of ["firstTrack", "sideBySide", "noOverlap", "fits", "bothLight",
    "onlyFirstCollapsed", "secondRemoved", "secondBack", "allRemoved"]) {
    assert.equal(result[key], true, key);
  }
});

test("on a narrow window the second panel sits above the first and both stay on screen", {
  skip: chrome ? false : "Chrome is not installed",
}, () => {
  const result = twoPanels(360);
  assert.equal(result.panels, 2);
  assert.equal(result.sideBySide, false);
  assert.equal(result.noOverlap, true, "noOverlap");
  assert.equal(result.fits, true, "fits");
});

test("real Preview panel keeps prediction history visible with no visible original rows", {
  skip: chrome ? false : "Chrome is not installed",
}, () => {
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), "wingo-preview-panel-"));
  try {
    const page = pathToFileURL(path.join(__dirname, "fixtures/research-preview.html")).href;
    const dom = execFileSync(chrome, ["--headless", "--disable-gpu", "--no-first-run",
      "--no-default-browser-check", "--user-data-dir=" + profile, "--window-size=360,900",
      "--dump-dom", page], {encoding: "utf8", timeout: 60000, stdio: ["ignore", "pipe", "ignore"]});
    const match = /<pre id="result">([^]*?)<\/pre>/.exec(dom);
    assert.ok(match, "the Preview fixture completed");
    const result = JSON.parse(match[1]);
    assert.deepEqual(result.values, ["Green", "Big", "0"]);
    assert.deepEqual(result.periods, ["000124", "000124", "000124"]);
    assert.deepEqual(result.probabilities, ["Estimated p: 46.00%", "Estimated p: 52.00%", "Estimated p: 11.00%"]);
    assert.equal(result.historyRows, 2);
    assert.equal(result.lastRows, 3);
    assert.equal(result.streakRows, 3);
    assert.match(result.model, /Selected Features v4.*Unvalidated/);
    for (const key of ["historyVisible", "researchVisible", "visibleOriginalHistoryHidden", "fits"]) {
      assert.equal(result[key], true, key);
    }
  } finally {
    assert.ok(path.resolve(profile).startsWith(path.resolve(os.tmpdir()) + path.sep));
    fs.rmSync(profile, {recursive: true, force: true});
  }
});

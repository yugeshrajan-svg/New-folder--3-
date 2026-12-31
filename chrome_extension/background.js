"use strict";

const SESSION_KEY = "wingoCollectionSession";
const OUTBOX_KEY = "wingoHistoricalOutbox";
const INTERVAL_KEY = "wingoSyncInterval";
const DEMO_PATH = "/phase5a-demo.html";
const DEFAULT_INTERVAL = 10;
const SIMULATOR_HOST = "local.wingo_ai_research.simulator";
const SIMULATOR_KEY = "wingoPairedSimulator";
const SIMULATOR_ALARM = "wingoSimulatorReconnect";
const COLLECTION_ALARM = "wingoCollectionResume";
const SIMULATOR_PORTS = [8765, 8766, 8767, 8768];
const SIMULATOR_SELECTOR = "table.history, .history-rows";
const OUTBOX_LIMIT = 8 * 1024 * 1024;
const REJECTED_LIMIT = 1024 * 1024;
const ROWS_PER_BATCH = 500;
const RECENT_LIMIT = 10000;
// Imports also refresh existing research/feature state. Stay below Chrome's
// 30-second fetch-response limit without abandoning a durably saved batch at 5s.
const REQUEST_TIMEOUT = 25000;
const IDENTIFIER = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/;
const COLOURS = new Set(["red", "green", "violet", "red+violet", "green+violet"]);
const EMPTY_SCAN = {pending: 0, invalid: 0, repeats: 0, gaps: "0", tableFound: false};
const LAYOUT_MODES = new Set(["auto", "table", "rows"]);
const COLOUR_SOURCES = new Set(["auto", "text", "indicator"]);
const LAYOUT_FIELDS = new Set(["period_id", "number", "colour", "size", "timestamp", "completed", "game_id"]);
const LAYOUT_KINDS = new Set(["table", "rows"]);
const LAYOUT_REASONS = ["period", "number", "colour", "colour_missing", "colour_conflict",
  "colour_unconfirmed", "size", "completed", "game", "timestamp"];
const LAYOUT_PROBLEMS = {
  container: "Waiting for a supported visible history: nothing visible matches the container selector",
  not_table: "The history container is not an HTML table. Choose Automatic or Repeated rows",
  header: "History rows are visible, but no Period, Number, Colour and Big/Small header. Set the column order",
  rows: "No repeated history rows are visible in the container",
  rows_hidden: "History row candidates are outside the visible area. Bring completed Game History rows into view",
  rows_unmatched: "No visible rows match the configured Period column. Show completed history rows or check the row selector and column order",
};
let operations = Promise.resolve();
let privateOutbox;
let requestInFlight;
let delivery;
let deliveryRequested;
let deliveryPreview = null;
let reconnecting;
let lastPopupReconnect = 0;
let panelRefresh;

function exclusive(task) {
  const next = operations.then(task);
  operations = next.catch(() => {});
  return next;
}
async function getSession() {
  return (await chrome.storage.session.get(SESSION_KEY))[SESSION_KEY] || null;
}
async function saveSession(session) {
  await chrome.storage.session.set({[SESSION_KEY]: session});
}
async function outbox() {
  privateOutbox ??= chrome.storage.local.setAccessLevel({accessLevel: "TRUSTED_CONTEXTS"});
  await privateOutbox;
  return chrome.storage.local;
}
async function pendingBatches() {
  const saved = (await (await outbox()).get(OUTBOX_KEY))[OUTBOX_KEY];
  // Phase 5A saved one batch object. Preserve it as the first batch in the queue.
  return Array.isArray(saved) ? saved : saved ? [saved] : [];
}
async function savePending(batches) {
  const storage = await outbox();
  if (batches.length) await storage.set({[OUTBOX_KEY]: batches});
  else await storage.remove(OUTBOX_KEY);
}
function keepRecentRejections(batches) {
  const encoder = new TextEncoder();
  let remaining = REJECTED_LIMIT - 2;
  const retained = [];
  for (const batch of batches.slice().reverse()) {
    if (batch.rejected) {
      remaining -= encoder.encode(JSON.stringify(batch)).length + 1;
      if (remaining < 0) continue;
    }
    retained.push(batch);
  }
  return retained.reverse();
}
async function syncInterval() {
  return (await (await outbox()).get(INTERVAL_KEY))[INTERVAL_KEY] ?? DEFAULT_INTERVAL;
}
async function digest(value) {
  const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(value));
  return Array.from(new Uint8Array(bytes), byte => byte.toString(16).padStart(2, "0")).join("");
}
function validEndpoint(endpoint) {
  const parsed = new URL(endpoint);
  if (parsed.protocol !== "http:" || parsed.hostname !== "127.0.0.1" ||
      parsed.username || parsed.password || parsed.pathname !== "/" || parsed.search || parsed.hash) {
    throw new Error("Use a local address such as http://127.0.0.1:8765.");
  }
  return parsed.origin;
}
function validPage(url, endpoint) {
  const page = new URL(url);
  if (page.username || page.password || page.href.length > 8192 ||
      (page.protocol !== "https:" && page.href !== endpoint + DEMO_PATH)) {
    throw new Error("Open an authorized HTTPS history page or the paired local simulation.");
  }
  return page.href;
}

async function stopSession(reason, {id, error = "", forgetSimulator = false} = {}) {
  await exclusive(async () => {
    if (forgetSimulator) {
      await (await outbox()).remove(SIMULATOR_KEY);
      await chrome.alarms?.clear(SIMULATOR_ALARM);
    }
    const current = await getSession();
    if (!current || (id && current.id !== id)) return;
    await chrome.alarms?.clear(COLLECTION_ALARM);
    if (requestInFlight?.id === current.id) requestInFlight.controller.abort();
    await saveSession({...current, running: false, connection: "Stopped", status: reason,
      token: "", error});
    if (current.running) await chrome.tabs.sendMessage(current.tabId, {
      type: "wingo:stop", sessionId: current.id
    }).catch(() => {});
  });
}
async function updateSession(id, fields) {
  return exclusive(async () => {
    const current = await getSession();
    if (current?.id !== id || !current.running) return false;
    await saveSession({...current, ...fields});
    return true;
  });
}

class ReceiverError extends Error {
  constructor(message, code = 0) {
    super(message);
    this.code = code;
  }
}
function responseError(code) {
  if (code === 401) return "The session token expired or changed. Pair again with the desktop token.";
  if (code === 403) return "The desktop rejected this extension session. Check the pairing.";
  if (code === 409) return "The receiver already used this batch ID for different data.";
  if (code === 422 || code === 400) return "The receiver rejected the batch. Check collection errors in the desktop app.";
  if (code >= 400 && code < 500) return "The receiver could not accept this request. Check the local address and pairing.";
  return "The local receiver is unavailable. Keep the desktop listener open.";
}
function permanent(error) {
  return !(error instanceof ReceiverError) ||
    (error.code >= 400 && error.code < 500 && ![408, 429].includes(error.code));
}
async function request(session, path, payload, tracked = true) {
  const controller = new AbortController();
  const deadline = AbortSignal.timeout(REQUEST_TIMEOUT);
  if (tracked) requestInFlight = {controller, id: session.id};
  try {
    let response;
    try {
      response = await fetch(session.endpoint + path, {
        method: "POST", credentials: "omit", cache: "no-store", redirect: "error",
        headers: {"Content-Type": "application/json", Authorization: "Bearer " + session.token},
        body: JSON.stringify(payload),
        signal: AbortSignal.any([controller.signal, deadline]),
      });
    } catch {
      if (deadline.aborted) throw new ReceiverError(path === "/collect"
        ? "The receiver did not acknowledge within 25 seconds. The batch is kept locally for a safe retry."
        : "The receiver health response timed out after 25 seconds. Check whether the desktop is busy.");
      throw new ReceiverError(responseError(0));
    }
    if (!response.ok) throw new ReceiverError(responseError(response.status), response.status);
    try {
      return await response.json();
    } catch {
      throw new ReceiverError("The local receiver did not return a collection response.");
    }
  } finally {
    if (requestInFlight?.controller === controller) requestInFlight = null;
  }
}

function nonnegative(value) {
  return Number.isSafeInteger(value) && value >= 0 ? value : null;
}

const CATEGORY_NAME = "One model per category";

function previewProjection(raw, period) {
  const targets = ["colour", "size", "number"];
  const probability = value => typeof value === "number" && Number.isFinite(value) &&
    value >= 0 && value <= 1 ? value : null;
  const validLabels = row => row && Number.isInteger(row.number) && row.number >= 0 &&
    row.number <= 9 && COLOURS.has(row.colour) && ["small", "big"].includes(row.size);
  const scores = values => Object.fromEntries(targets.map(key => [key, probability(values?.[key])]));
  const cleanRow = row => {
    if (!validLabels(row) || typeof row.period_id !== "string" || !/^\d{1,64}$/.test(row.period_id)) return null;
    const actual = {};
    for (const target of targets) {
      const value = row.actual?.[target];
      actual[target] = target === "number" ? (Number.isInteger(value) && value >= 0 && value <= 9 ? value : null)
        : target === "colour" ? (COLOURS.has(value) ? value : null)
        : ["small", "big"].includes(value) ? value : null;
    }
    return {period_id: row.period_id, number: row.number, colour: row.colour, size: row.size,
      probability_text: Object.fromEntries(targets.map(key => [key,
        typeof row.probability_text?.[key] === "string" && /^\d{1,3}\.\d{2}%$/.test(row.probability_text[key])
          ? row.probability_text[key] : null])),
      probabilities: scores(row.probabilities), actual,
      status: Object.fromEntries(targets.map(key => [key, actual[key] !== null
        ? (actual[key] === row[key] ? "Correct" : "Wrong")
        : Date.parse(row.expires_at) <= Date.now() ? "Expired" : "Pending"]))};
  };
  const metrics = {};
  for (const target of targets) {
    const row = raw.wrong_streaks?.[target] || {};
    metrics[target] = Object.fromEntries(["minimum", "maximum", "average", "current", "evaluated", "completed_runs"]
      .map(key => [key, typeof row[key] === "number" && Number.isFinite(row[key]) && row[key] >= 0
        ? row[key] : null]));
  }
  const perCategory = raw.model_name === CATEGORY_NAME;
  const count = value => Number.isSafeInteger(value) && value >= 0 ? value : null;
  const models = {}, track = {};
  for (const target of targets) {
    const name = raw.models?.[target], row = raw.track?.[target];
    if (perCategory && typeof name === "string" && /^[A-Za-z0-9 .()+\/-]{1,60}$/.test(name)) {
      models[target] = name;
    }
    track[target] = {accuracy: probability(row?.accuracy), chance: probability(row?.chance),
      evaluated: count(row?.evaluated), current_win: count(row?.current_win),
      longest_win: count(row?.longest_win), current_loss: count(row?.current_loss),
      longest_loss: count(row?.longest_loss)};
  }
  const projection = {mode: "research_preview", validation: "unvalidated_research",
    model_name: perCategory ? CATEGORY_NAME : "Selected Features",
    model_version: perCategory ? null : 4, models, track,
    notice: "Research Preview · Unvalidated model estimates", period_id: period,
    after_period: period ? (BigInt(period) - 1n).toString().padStart(period.length, "0") : null,
    number: null, colour: null, size: null, probabilities: {}, state: "waiting", expires_at: null,
    reason: typeof raw.reason === "string" ? raw.reason.slice(0, 240) : "Waiting for a fresh original result.",
    results: (Array.isArray(raw.results) ? raw.results : []).slice(0, 10).map(cleanRow).filter(Boolean),
    last_result: cleanRow(raw.last_result), wrong_streaks: metrics,
    snapshot_id: nonnegative(raw.snapshot_id)};
  const chances = scores(raw.probabilities);
  if (period && raw.period_id !== period && raw.state === "expired") {
    projection.reason = "The stored preview target is stale; waiting for a fresh research estimate.";
  }
  if (period && raw.period_id === period && validLabels(raw) && ["ready", "expired"].includes(raw.state) &&
      typeof raw.expires_at === "string" && Number.isFinite(Date.parse(raw.expires_at)) &&
      targets.every(key => chances[key] !== null)) {
    Object.assign(projection, {number: raw.number, colour: raw.colour, size: raw.size,
      probability_text: Object.fromEntries(targets.map(key => [key,
        typeof raw.probability_text?.[key] === "string" && /^\d{1,3}\.\d{2}%$/.test(raw.probability_text[key])
          ? raw.probability_text[key] : (chances[key] * 100).toFixed(2) + "%"])),
      tied: Object.fromEntries(targets.map(key => [key, raw.tied?.[key] === true])),
      probabilities: chances, expires_at: raw.expires_at,
      state: raw.state === "expired" || Date.parse(raw.expires_at) <= Date.now() ? "expired" : "ready"});
  }
  return projection;
}

const PANE_TITLES = {selected_features: "Selected Features v4", per_category: "Bayesian + number"};

function knownPreview(raw) {
  const known = raw?.model_name === "Selected Features" ? raw.model_version === 4
    : raw?.model_name === CATEGORY_NAME;
  return raw?.mode === "research_preview" && known && raw.validation === "unvalidated_research";
}

function panelPrediction(raw, latest) {
  let period = null;
  if (typeof latest === "string" && /^\d{1,64}$/.test(latest)) {
    const next = (BigInt(latest) + 1n).toString().padStart(latest.length, "0");
    if (next.length <= 64) period = next;
  }
  // "Both research models": each pane is one model's own payload; both must check out,
  // or the panel falls back to the single v4 payload the top level always carries.
  // A stored projection carries the second pane as ``second`` and is projected again here.
  const panes = raw?.view === "both" ? raw.panes
    : raw?.second ? {selected_features: raw, per_category: raw.second} : null;
  const first = panes?.selected_features, second = panes?.per_category;
  if (knownPreview(first) && first.model_name === "Selected Features" &&
      knownPreview(second) && second.model_name === CATEGORY_NAME) {
    return {...previewProjection(first, period), pane_title: PANE_TITLES.selected_features,
      second: {...previewProjection(second, period), pane_title: PANE_TITLES.per_category}};
  }
  if (knownPreview(raw)) return previewProjection(raw, period);
  const waiting = {period_id: period, number: null, colour: null, size: null,
    expires_at: null, state: "waiting", reason: raw?.state === "waiting" &&
      typeof raw.reason === "string" ? raw.reason.slice(0, 180)
      : "Waiting for a fresh, qualified model estimate."};
  if (!period || !raw || raw.state !== "ready" || raw.period_id !== period ||
      !Number.isInteger(raw.number) || raw.number < 0 || raw.number > 9 ||
      typeof raw.expires_at !== "string" || !Number.isFinite(Date.parse(raw.expires_at)) ||
      Date.parse(raw.expires_at) <= Date.now()) return waiting;
  const colour = raw.number === 0 ? "red+violet" : raw.number === 5 ? "green+violet"
    : raw.number % 2 ? "green" : "red";
  const size = raw.number < 5 ? "small" : "big";
  if (raw.colour !== colour || raw.size !== size) return waiting;
  return {...waiting, number: raw.number, colour, size, expires_at: raw.expires_at,
    state: "ready", reason: "Waiting for the matching result."};
}

function panelState(session) {
  const history = session?.panelHistory || [];
  let latest = session?.database?.latest;
  const visible = history[0]?.period_id;
  const preview = session?.prediction?.mode === "research_preview";
  if (!preview && typeof visible === "string" && /^\d{1,64}$/.test(visible) &&
      (!latest || BigInt(visible) > BigInt(latest))) latest = visible;
  return {running: session?.running === true, connection: session?.connection || "Stopped",
    collection: collectionStatus(session),
    prediction: panelPrediction(preview || (session?.running && session.connection === "Connected")
      ? session.prediction : null, latest),
    lastSync: session?.database?.lastSync || session?.lastSync || null,
    history};
}

function collectionStatus(session) {
  if (!session?.running) return "Stopped";
  const limit = Math.max(90000, (session.intervalSeconds || DEFAULT_INTERVAL) * 2000);
  if (Date.now() - (session.lastContentContactAt || session.lastScanAt || session.startedAt || session.checkedAt) > limit) {
    return "Collector stale — reopen the authorized tab or start collection again";
  }
  if (session.captureError) return session.captureError;
  if (session.pageVisibility === "hidden") return "Collection paused — authorized tab is hidden";
  if (!session.lastScanAt) return "Receiver reachable — waiting for the first visible scan";
  if (LAYOUT_PROBLEMS[session.scan?.layout?.problem]) return LAYOUT_PROBLEMS[session.scan.layout.problem];
  if (session.scan?.invalid && session.scan.invalid >= (session.scan.layout?.rows || session.scan.invalid)) {
    return "Visible history rows failed validation — check layout diagnostics";
  }
  if (!session.lastSync) return "Scanning — no batch acknowledged in this session";
  if (Date.now() - Date.parse(session.lastSync) > limit) return "Scanning — no recent batch acknowledged";
  return "Collection verified — batch acknowledged";
}

// Layout settings come from the popup; only known keys and plain values reach the page.
function layoutSettings(raw) {
  if (raw === undefined || raw === null) {
    return {mode: "auto", rowSelector: "", cellSelector: "", colourSource: "auto", columns: null};
  }
  if (typeof raw !== "object" || Array.isArray(raw)) throw new Error("Choose a supported history layout.");
  const mode = raw.mode ?? "auto";
  const colourSource = raw.colourSource ?? "auto";
  if (!LAYOUT_MODES.has(mode)) throw new Error("Choose Automatic, HTML table or Repeated rows.");
  if (!COLOUR_SOURCES.has(colourSource)) throw new Error("Choose where the colour is read from.");
  const selector = value => {
    if (value === undefined || value === null) return "";
    if (typeof value !== "string" || value.length > 500) {
      throw new Error("Enter short CSS selectors for the history rows and cells.");
    }
    return value.trim();
  };
  let columns = null;
  if (raw.columns !== undefined && raw.columns !== null) {
    if (typeof raw.columns !== "object" || Array.isArray(raw.columns)) {
      throw new Error("The column order is not valid.");
    }
    const used = new Set();
    columns = {};
    for (const [field, index] of Object.entries(raw.columns)) {
      const derivedColour = field === "colour" && index === -1;
      if (!LAYOUT_FIELDS.has(field) || !Number.isInteger(index) ||
          (!derivedColour && (index < 0 || index > 49)) || used.has(index)) {
        throw new Error("The column order is not valid.");
      }
      if (!derivedColour) used.add(index);
      columns[field] = index;
    }
    if (!["period_id", "number", "colour", "size"].every(field => Object.hasOwn(columns, field))) {
      throw new Error("The column order must name Period, Number, Colour and Big/Small.");
    }
  }
  return {mode, rowSelector: selector(raw.rowSelector), cellSelector: selector(raw.cellSelector),
    colourSource, columns};
}

// Page-reported diagnostics are reduced to known names and counts before they are shown.
function layoutDiagnostics(raw) {
  if (!raw || typeof raw !== "object") return undefined;
  const reasons = {};
  for (const reason of LAYOUT_REASONS) {
    const count = nonnegative(raw.reasons?.[reason]);
    if (count) reasons[reason] = count;
  }
  const diagnostics = {
    kind: LAYOUT_KINDS.has(raw.kind) ? raw.kind : "none",
    problem: Object.hasOwn(LAYOUT_PROBLEMS, raw.problem) ? raw.problem : "",
    fields: Array.isArray(raw.fields) ? [...new Set(raw.fields.filter(field => LAYOUT_FIELDS.has(field)))] : [],
    rows: nonnegative(raw.rows) ?? 0,
    conflicts: nonnegative(raw.conflicts) ?? 0,
    colourFromText: nonnegative(raw.colourFromText) ?? 0,
    colourFromIndicators: nonnegative(raw.colourFromIndicators) ?? 0,
    reasons,
  };
  for (const key of ["candidates", "visibleCandidates", "groups", "selectedRows"]) {
    const count = nonnegative(raw[key]);
    if (count !== null) diagnostics[key] = count;
  }
  return diagnostics;
}
async function health(session, tracked = true) {
  const data = await request(session, "/health", {version: 1}, tracked);
  if (data?.running !== true ||
      (data.protocol_version !== undefined && data.protocol_version !== 1)) {
    throw new ReceiverError("The desktop collection listener is not ready.", 400);
  }
  if (data.page_sha256 && data.page_sha256 !== await digest(session.url)) {
    throw new ReceiverError("The desktop is paired with a different history page. Check the exact URL.", 403);
  }
  const demo = session.url === session.endpoint + DEMO_PATH;
  if (demo !== (data.demo === true)) {
    throw new ReceiverError("The local simulation must use its own paired demo receiver.", 403);
  }
  const version = data.protocol_version === 1 && IDENTIFIER.test(data.game_id || "") &&
    IDENTIFIER.test(data.source_id || "") ? 1 : 0;
  if (demo && !version) throw new ReceiverError("The simulated receiver has no game pairing.", 400);
  const syncError = data.last_error || data.sync_error?.message || data.sync_error;
  return {
    version, demo, game: version ? data.game_id : null, source: version ? data.source_id : null,
    prediction: panelPrediction(data.prediction, data.latest_completed_period),
    database: {
      count: nonnegative(data.database_count),
      latest: typeof data.latest_completed_period === "string" && /^\d{1,64}$/.test(data.latest_completed_period)
        ? data.latest_completed_period : null,
      gaps: typeof data.missing_periods === "string" && /^\d{1,64}$/.test(data.missing_periods)
        ? data.missing_periods : nonnegative(data.missing_periods),
      lastSync: typeof data.last_successful_sync === "string" && Number.isFinite(Date.parse(data.last_successful_sync))
        ? data.last_successful_sync : null,
      error: typeof syncError === "string" ? syncError.slice(0, 400) : "",
    },
  };
}
async function checkPairing(session) {
  const pairing = await health(session);
  if (pairing.game !== session.game || pairing.source !== session.source ||
      pairing.version !== session.version) {
    throw new ReceiverError("The receiver's game or source changed. Authorize the pairing again.", 403);
  }
  return updateSession(session.id, {database: pairing.database, prediction: pairing.prediction,
    checkedAt: Date.now(),
    connection: "Connected", error: "", retryAfter: 0});
}

// The receiver has the next prediction before it finishes checking a batch. Read it meanwhile;
// any problem is left to the delivery itself.
async function previewDuringDelivery(session) {
  deliveryPreview ??= health(session, false).then(async pairing => {
    if (pairing.game === session.game && pairing.source === session.source &&
        pairing.version === session.version) {
      await updateSession(session.id, {database: pairing.database, prediction: pairing.prediction});
    }
  }).catch(() => {}).finally(() => { deliveryPreview = null; });
  await deliveryPreview;
  return getSession();
}

async function freshPanelSession(session) {
  if (session?.running && session.scope && delivery && session.connection === "Connected") {
    return previewDuringDelivery(session);
  }
  if (!session?.running || !session.scope || delivery || requestInFlight ||
      Date.now() - session.checkedAt < 900) return session;
  panelRefresh ??= checkPairing(session).catch(async error => {
    if (permanent(error)) await stopSession("Collection stopped", {id: session.id, error: error.message});
    else await updateSession(session.id, {connection: "Retrying", prediction: null,
      error: error.message, checkedAt: Date.now()});
  }).finally(() => {
    panelRefresh = null;
    const next = deliveryRequested;
    deliveryRequested = null;
    if (next) kickDelivery(next);
  });
  await panelRefresh;
  return getSession();
}

async function simulatorProof(endpoint, pairingKey) {
  const encoder = new TextEncoder();
  const key = await crypto.subtle.importKey("raw", encoder.encode(pairingKey),
    {name: "HMAC", hash: "SHA-256"}, false, ["sign", "verify"]);
  const nonce = crypto.randomUUID().replaceAll("-", "");
  let response;
  try {
    response = await fetch(endpoint + "/simulator-proof/" + nonce, {
      method: "POST", credentials: "omit", cache: "no-store", redirect: "error",
      headers: {"Content-Type": "application/json"}, body: "{}",
      signal: AbortSignal.timeout(5000),
    });
  } catch {
    throw new Error("Chrome could not reach the local simulator.");
  }
  if (!response.ok) throw new Error(`The simulator rejected the identity check (HTTP ${response.status}).`);
  const {generation, proof} = await response.json();
  if (!/^[a-f0-9]{32}$/.test(generation) || !/^[a-f0-9]{64}$/.test(proof)) {
    throw new Error("The simulator returned an invalid proof.");
  }
  const address = new URL(endpoint).host;
  const proofBytes = Uint8Array.from(proof.match(/../g), pair => parseInt(pair, 16));
  if (!await crypto.subtle.verify("HMAC", key, proofBytes,
    encoder.encode(`wingo-simulator-proof:${address}:${nonce}:${generation}`))) {
    throw new Error("The simulator identity could not be verified.");
  }
  const bearer = await crypto.subtle.sign("HMAC", key, encoder.encode("wingo-simulator-bearer:" + generation));
  return Array.from(new Uint8Array(bearer), byte => byte.toString(16).padStart(2, "0")).join("");
}

async function attach(session) {
  await chrome.scripting.executeScript({target: {tabId: session.tabId},
    files: ["extraction.js", "panel-ui.js", "content.js"]});
  const latest = await getSession();
  if (!latest?.running || latest.id !== session.id) return false;
  const {id, url, selector, layout, game, demo, intervalSeconds} = session;
  const response = await chrome.tabs.sendMessage(session.tabId, {
    type: "wingo:begin", session: {id, url, selector, layout, game, demo, intervalSeconds},
  });
  if (!response?.ok) throw new Error("The page changed before collection could start. Authorize it again.");
  return true;
}

async function findSimulator(saved) {
  const endpoints = new Set([saved.endpoint, ...SIMULATOR_PORTS.map(port => `http://127.0.0.1:${port}`)]);
  return Promise.any([...endpoints].map(async endpoint => {
    const token = await simulatorProof(endpoint, saved.key);
    const url = endpoint + DEMO_PATH;
    const pairing = await health({endpoint, token, url});
    if (pairing.game !== saved.game || pairing.source !== saved.source) throw new Error("Simulator changed.");
    return {endpoint, token, url, ...pairing};
  }));
}

async function reconnectSimulator() {
  const storage = await outbox();
  const saved = (await storage.get(SIMULATOR_KEY))[SIMULATOR_KEY];
  if (!saved) return;
  const current = await getSession();
  if (current?.running && !current.demo) return;
  let found;
  try {
    found = await findSimulator(saved);
  } catch {
    if (current?.demo && current.running) {
      await updateSession(current.id, {
        connection: "Retrying", status: "Waiting for the paired simulator",
      });
    }
    return;
  }
  const session = await exclusive(async () => {
    const latest = await getSession();
    const pairing = (await storage.get(SIMULATOR_KEY))[SIMULATOR_KEY];
    if (pairing?.id !== saved.id || (latest?.running && !latest.demo)) return null;
    if (latest?.running && latest.token === found.token && latest.endpoint === found.endpoint &&
        latest.connection === "Connected") return latest;
    const tabs = await chrome.tabs.query({url: found.url});
    const tab = tabs.find(item => item.url === found.url) ||
      await chrome.tabs.create({url: found.url, active: false});
    const next = {...found, id: crypto.randomUUID(), running: true, tabId: tab.id,
      scope: saved.scope, selector: saved.selector, layout: saved.layout,
      intervalSeconds: saved.intervalSeconds, scan: EMPTY_SCAN, checkedAt: Date.now(),
      connection: "Connected", status: "Local simulator paired"};
    await saveSession(next);
    await storage.set({[SIMULATOR_KEY]: {...saved, endpoint: found.endpoint}});
    return next;
  });
  if (session) {
    try {
      if (session.id !== current?.id || !current.attached) {
        if (await attach(session)) await updateSession(session.id, {attached: true});
      }
    } finally {
      kickDelivery(session.id);
    }
  }
}

function recoverSimulator() {
  reconnecting ??= reconnectSimulator().catch(() => {}).finally(() => { reconnecting = null; });
  return reconnecting;
}

async function startSession(message, setupTab = false) {
  if (message.authorized !== true) throw new Error("Confirm that you may collect this displayed history.");
  const intervalSeconds = message.intervalSeconds ?? await syncInterval();
  if (!Number.isInteger(intervalSeconds) || intervalSeconds < 2 || intervalSeconds > 300) {
    throw new Error("Enter a sync interval from 2 to 300 seconds.");
  }
  const tabs = await chrome.tabs.query(setupTab
    ? {currentWindow: true, url: "http://127.0.0.1/*"}
    : {active: true, currentWindow: true});
  const tab = setupTab ? tabs.find(item => item.url === validEndpoint(message.endpoint) + DEMO_PATH)
    : tabs[0];
  if (tab?.id == null || !tab.url) throw new Error("Open the extension from the authorized tab.");
  const page = new URL(tab.url);
  const localSimulator = page.hostname === "127.0.0.1" &&
    page.protocol === "http:" && page.href === page.origin + DEMO_PATH;
  if (setupTab && !localSimulator) throw new Error("The setup page only pairs the local simulator.");
  const endpoint = validEndpoint(localSimulator ? page.origin : message.endpoint);
  const url = validPage(tab.url, endpoint);
  if (typeof message.selector !== "string" || message.selector.length > 500) {
    throw new Error("Enter a short CSS selector for the visible table.");
  }
  const layout = layoutSettings(localSimulator ? {mode: "auto"} : message.layout);
  let pairingKey = message.token;
  if (localSimulator && !pairingKey && chrome.runtime.sendNativeMessage) {
    const result = await chrome.runtime.sendNativeMessage(SIMULATOR_HOST, {
      type: "pairLocalSimulator",
    }).catch(() => null);
    pairingKey = result?.key;
    if (!pairingKey) throw new Error(result?.error || "Paste the pairing key from the running desktop app.");
  }
  if (!/^[A-Za-z0-9_-]{32,256}$/.test(pairingKey || "")) throw new Error("Paste the desktop session token.");
  const token = localSimulator ? await simulatorProof(endpoint, pairingKey) : pairingKey;
  const storage = await outbox();
  await stopSession("Replaced by a new authorized session");
  const session = {
    id: crypto.randomUUID(), tabId: tab.id, url, endpoint, token,
    selector: localSimulator ? SIMULATOR_SELECTOR : (message.selector.trim() || "table"), layout, running: true, connection: "Pairing",
    status: "Checking the desktop receiver…", scan: EMPTY_SCAN, intervalSeconds, startedAt: Date.now(),
  };
  await exclusive(() => saveSession(session));
  try {
    const pairing = await health(session);
    const scope = await digest(JSON.stringify(localSimulator
      ? ["local-simulator", pairingKey, pairing.game, pairing.source]
      : [endpoint, url, pairing.game, pairing.source]));
    if (!await updateSession(session.id, {
      ...pairing, scope, connection: "Connected", status: "Reading displayed history…",
      checkedAt: Date.now(),
    })) return {ok: false};
    const legacyScope = localSimulator
      ? await digest(JSON.stringify([endpoint, url, pairing.game, pairing.source])) : null;
    if (!await attach({...session, ...pairing})) return {ok: false};
    await chrome.alarms?.create(COLLECTION_ALARM, {periodInMinutes: 0.5});
    await exclusive(async () => {
      const latest = await getSession();
      if (!latest?.running || latest.id !== session.id) return;
      await storage.set({[INTERVAL_KEY]: intervalSeconds});
      if (localSimulator) {
        // Explicit pairing adopts the older queue for this exact synthetic endpoint.
        const batches = await pendingBatches();
        if (batches.some(batch => batch.scope === legacyScope)) {
          await savePending(batches.map(batch => batch.scope === legacyScope ? {...batch, scope} : batch));
        }
        await storage.set({[SIMULATOR_KEY]: {
          id: session.id, endpoint, key: pairingKey, scope, intervalSeconds,
          selector: session.selector, layout, game: pairing.game, source: pairing.source,
        }});
        await chrome.alarms.create(SIMULATOR_ALARM, {periodInMinutes: 0.5});
        await saveSession({...latest, attached: true});
      } else {
        await storage.remove(SIMULATOR_KEY);
        await chrome.alarms?.clear(SIMULATOR_ALARM);
      }
    });
    kickDelivery(session.id);
    return {ok: true};
  } catch (error) {
    const messageText = error instanceof ReceiverError ? error.message :
      "Could not start the read-only collector. Check the page and extension access.";
    await stopSession("Collection stopped", {id: session.id, error: messageText});
    throw new Error(messageText);
  }
}

function validateScan(message, session) {
  if (!Array.isArray(message.rows) || message.rows.length > 5000 ||
      typeof message.collectedAt !== "string" ||
      !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/.test(message.collectedAt) ||
      Number.isNaN(Date.parse(message.collectedAt))) {
    throw new Error("The displayed table scan contained an invalid batch.");
  }
  const scan = {
    pending: nonnegative(message.scan?.pending) ?? 0,
    invalid: nonnegative(message.scan?.invalid) ?? 0,
    repeats: nonnegative(message.scan?.repeats) ?? 0,
    tableFound: message.scan?.tableFound === true,
    gaps: typeof message.scan?.gaps === "string" && /^\d{1,64}$/.test(message.scan.gaps)
      ? message.scan.gaps : "0",
  };
  const layout = layoutDiagnostics(message.scan?.layout);
  if (layout) scan.layout = layout;
  const rows = [];
  for (const row of message.rows) {
    if (!row || typeof row.period_id !== "string" || !/^\d{1,64}$/.test(row.period_id) ||
        typeof row.number !== "string" || !/^\d$/.test(row.number) || !COLOURS.has(row.colour) ||
        !["small", "big"].includes(row.size) || (row.game_id && row.game_id !== session.game) ||
        (row.timestamp !== undefined && (typeof row.timestamp !== "string" || row.timestamp.length > 80))) {
      scan.invalid++;
      continue;
    }
    const clean = {period_id: row.period_id, number: row.number, colour: row.colour, size: row.size};
    if (row.timestamp) clean.timestamp = row.timestamp;
    if (session.version && row.completed === true) clean.completed = true;
    rows.push(clean);
  }
  return {scan, rows};
}

// Do not suppress different outcomes for the same period. The receiver records conflicts.
function rowKey(row) {
  return JSON.stringify([row.period_id, String(row.number), row.colour, row.size, row.timestamp || ""]);
}
async function stage(session, message) {
  const {rows, scan} = validateScan(message, session);
  return exclusive(async () => {
    const current = await getSession();
    if (!current?.running || current.id !== session.id) return false;
    const batches = await pendingBatches();
    const alreadySeen = new Set(current.recent || []);
    for (const batch of batches) {
      if (batch.scope === current.scope) for (const row of batch.rows) alreadySeen.add(rowKey(row));
    }
    const fresh = [];
    for (const row of rows) {
      const key = rowKey(row);
      if (alreadySeen.has(key)) continue;
      fresh.push(row);
      alreadySeen.add(key);
    }

    const encoder = new TextEncoder();
    let used = encoder.encode(JSON.stringify(batches.filter(batch => !batch.rejected))).length;
    let accepted = 0;
    for (let offset = 0; offset < fresh.length; offset += ROWS_PER_BATCH) {
      const batch = {scope: current.scope, id: crypto.randomUUID(),
        collectedAt: message.collectedAt, rows: fresh.slice(offset, offset + ROWS_PER_BATCH)};
      const bytes = encoder.encode(JSON.stringify(batch)).length + 1;
      if (used + bytes > OUTBOX_LIMIT) break;
      batches.push(batch);
      used += bytes;
      accepted += batch.rows.length;
    }
    if (accepted) await savePending(batches);
    const captureError = accepted < fresh.length
      ? "The local queue is full. Some new visible rows are waiting for queue space."
      : "";
    let status = current.status;
    if (accepted && current.connection === "Connected") status = "New results queued";
    else if (!rows.length && !batches.some(batch => batch.scope === current.scope && !batch.rejected) &&
        current.connection === "Connected") {
      status = LAYOUT_PROBLEMS[scan.layout?.problem] || (scan.invalid
        ? "Visible history rows failed validation. Check the column order and colour diagnostics."
        : scan.pending ? "Only pending history rows are visible"
        : scan.tableFound ? "No completed visible rows" : "Waiting for a supported visible table");
    }
    if (scan.layout?.problem && scan.layout.problem !== current.scan?.layout?.problem) {
      console.warn("WinGo collector: " + (LAYOUT_PROBLEMS[scan.layout.problem] || "Check history layout diagnostics."));
    }
    const history = new Map();
    const conflicts = new Set();
    for (const row of rows) {
      const previous = history.get(row.period_id);
      if (previous && (previous.number !== row.number || previous.colour !== row.colour ||
          previous.size !== row.size)) conflicts.add(row.period_id);
      history.set(row.period_id, {period_id: row.period_id, number: row.number,
        colour: row.colour, size: row.size});
    }
    const panelHistory = [...history.values()].filter(row => !conflicts.has(row.period_id))
      .sort((a, b) => BigInt(a.period_id) > BigInt(b.period_id) ? -1 : 1).slice(0, 10);
    await saveSession({...current, scan, status, captureError, lastScanAt: Date.now(),
      lastContentContactAt: Date.now(), pageVisibility: "visible",
      panelHistory: rows.length ? panelHistory : current.panelHistory || []});
    return true;
  });
}

async function upload(session, batch) {
  const payload = {source_url: session.url, collected_at: batch.collectedAt, rows: batch.rows};
  if (session.version) {
    Object.assign(payload, {version: 1, batch_id: batch.id, game_id: session.game, source_id: session.source});
  }
  for (let attempt = 0; attempt < 3; attempt++) {
    const current = await getSession();
    if (!current?.running || current.id !== session.id) return false;
    try {
      const data = await request(session, "/collect", payload);
      if (data?.ok !== true || !data.counts ||
          (session.version && (data.version !== 1 || data.batch_id !== batch.id))) {
        throw new ReceiverError("The receiver did not confirm this batch.");
      }
      const counts = Object.fromEntries(["inserted", "duplicates", "conflicts", "invalid_rows"]
        .map(key => [key, nonnegative(data.counts[key]) ?? 0]));
      return exclusive(async () => {
        const latest = await getSession();
        if (!latest?.running || latest.id !== session.id) return false;
        const recent = [...new Set([...(latest.recent || []), ...batch.rows.map(rowKey)])].slice(-RECENT_LIMIT);
        await saveSession({...latest, connection: "Connected", status: "Synchronized",
          lastSync: new Date().toISOString(), recent, retryAfter: 0, error: "",
          stats: counts, replayed: data.replayed === true});
        // Leave the durable batch intact until the receiver acknowledges its exact ID.
        await savePending((await pendingBatches()).filter(item => item.id !== batch.id));
        return true;
      });
    } catch (error) {
      if (error instanceof ReceiverError && error.code === 422) {
        return exclusive(async () => {
          const latest = await getSession();
          if (!latest?.running || latest.id !== session.id) return false;
          // A definitive validation rejection must not block later valid batches.
          const batches = (await pendingBatches()).map(item => item.id === batch.id
            ? {...item, rejected: true} : item);
          await savePending(keepRecentRejections(batches));
          await saveSession({...latest, status: "Invalid batch held locally"});
          return true;
        });
      }
      if (permanent(error) || attempt === 2) throw error;
      await new Promise(resolve => setTimeout(resolve, 300 * (attempt + 1)));
    }
  }
  return false;
}

function nextPendingBatch(batches, scope) {
  let selected;
  let newest = -1n;
  const earlier = new Set();
  for (const batch of batches) {
    if (batch.scope !== scope || batch.rejected) continue;
    const periods = batch.rows.map(row => row.period_id);
    // Preserve first-observed order when two batches disagree about a period.
    const blocked = periods.some(period => earlier.has(period));
    const latest = periods.reduce((high, period) => {
      const value = BigInt(period);
      return value > high ? value : high;
    }, -1n);
    if (!blocked && latest > newest) { selected = batch; newest = latest; }
    for (const period of periods) earlier.add(period);
  }
  return selected;
}

async function drain(id) {
  let session = await getSession();
  if (!session?.running || session.id !== id || !session.scope || session.retryAfter > Date.now()) return;
  try {
    if (session.connection === "Retrying" || Date.now() - session.checkedAt >= 30000) {
      if (!await checkPairing(session)) return;
    }
    let delivered = false;
    while (session?.running && session.id === id) {
      // A backlog may take minutes to drain. Refresh the public database and
      // preview snapshot during delivery, rather than showing the first period
      // until every older batch has finished.
      if (Date.now() - session.checkedAt >= 30000) {
        if (!await checkPairing(session)) return;
        session = await getSession();
        if (!session?.running || session.id !== id) return;
      }
      // Keep every captured batch, but let newly visible history catch up first.
      // Receiver idempotency is per batch ID and does not require FIFO delivery.
      const next = nextPendingBatch(await pendingBatches(), session.scope);
      if (!next) break;
      if (!await upload(session, next)) return;
      delivered = true;
      session = await getSession();
    }
    if (delivered && session?.running && session.id === id) await checkPairing(session);
  } catch (error) {
    if (session?.demo && error instanceof ReceiverError && [0, 401, 403].includes(error.code)) {
      await updateSession(id, {connection: "Retrying", status: "Waiting for the paired simulator",
        error: "", retryAfter: Date.now() + 20000});
      void recoverSimulator();
    } else if (permanent(error)) {
      await stopSession("Collection stopped", {id, error: error instanceof ReceiverError ? error.message :
        "The collector could not read or update its local queue."});
    } else {
      await updateSession(id, {connection: "Retrying", status: "Waiting to reconnect",
        error: error.message, retryAfter: Date.now() + 20000});
    }
  }
}
function kickDelivery(id) {
  if (delivery || panelRefresh) {
    deliveryRequested = id;
    return;
  }
  delivery = drain(id).catch(() => {}).finally(() => {
    delivery = null;
    const next = deliveryRequested;
    deliveryRequested = null;
    if (next) kickDelivery(next);
  });
}

async function handleMessage(message, sender) {
  const fromPopup = sender.url === chrome.runtime.getURL("popup.html");
  if (fromPopup && message.type === "wingo:status") {
    let current = await getSession();
    current = await freshPanelSession(current);
    if (current?.running && current.scope) kickDelivery(current.id);
    const batches = await pendingBatches();
    let pending = 0;
    let rejected = 0;
    for (const batch of batches) {
      if (batch.rejected) rejected += batch.rows.length;
      else pending += batch.rows.length;
    }
    if (!current?.running) {
      const saved = (await (await outbox()).get(SIMULATOR_KEY))[SIMULATOR_KEY];
      if (saved) {
        if (Date.now() - lastPopupReconnect >= 10000) {
          lastPopupReconnect = Date.now();
          void recoverSimulator();
        }
        return {running: true, status: "Waiting for the paired simulator", connection: "Retrying",
          pending, rejected, demo: true, endpoint: saved.endpoint, selector: saved.selector,
          intervalSeconds: saved.intervalSeconds};
      }
      if (!current) return {running: false, status: "Not started", connection: "Stopped",
        pending, rejected, intervalSeconds: await syncInterval()};
    }
    const {running, status, connection, scan, stats, lastSync, game, source, demo,
      error, replayed, database, intervalSeconds, captureError} = current;
    return {running, status, connection, scan, stats, lastSync: database?.lastSync || lastSync,
      game, source, demo, error: error || captureError || database?.error, replayed, pending, rejected,
      database, endpoint: demo ? current.endpoint : undefined,
      selector: demo ? current.selector : undefined, intervalSeconds: intervalSeconds ?? DEFAULT_INTERVAL,
      ...panelState(current)};
  }
  if (fromPopup && message.type === "wingo:stop-request") {
    await stopSession("Stopped by user", {forgetSimulator: true});
    return {ok: true};
  }
  if (fromPopup && message.type === "wingo:start") return startSession(message, Boolean(sender.tab));

  const session = await getSession();
  if (!session?.running || message.sessionId !== session.id ||
      sender.tab?.id !== session.tabId || sender.frameId !== 0) return {continue: false};
  if (message.type === "wingo:scope-changed" || sender.url !== session.url) {
    await stopSession("Page URL changed. Authorize the new page again.", {id: session.id});
    return {continue: false};
  }
  if (message.type === "wingo:read-error") {
    await stopSession("Collection stopped", {id: session.id,
      error: "Check the history layout selectors and make sure the history headers are unambiguous."});
    return {continue: false};
  }
  if (message.type === "wingo:scan-error" || message.type === "wingo:panel-error") {
    await updateSession(session.id, {captureError: message.type === "wingo:scan-error"
      ? "The visible history scan failed. Check the layout and extension errors."
      : "The floating panel failed. History collection continues."});
    return {continue: true};
  }
  if (!session.scope) return {continue: false};
  if (message.type === "wingo:panel") {
    const current = await freshPanelSession(session);
    if (!current?.running || current.id !== session.id) return {continue: false};
    return {continue: true, ...panelState(current)};
  }
  if (message.type === "wingo:sync") {
    if (message.visibility === "hidden") await updateSession(session.id,
      {pageVisibility: "hidden", lastContentContactAt: Date.now()});
    kickDelivery(session.id);
    return {continue: true};
  }
  if (message.type === "wingo:batch") {
    try {
      if (!await stage(session, message)) return {continue: false};
      kickDelivery(session.id);
      return {continue: true};
    } catch {
      await stopSession("Collection stopped", {id: session.id,
        error: "The displayed history scan could not be saved to the local queue."});
    }
  }
  return {continue: false};
}

chrome.runtime.onMessage.addListener((message, sender, respond) => {
  // Do not claim unrelated internal messages or leave their response ports open.
  if (!message || !["wingo:status", "wingo:start", "wingo:stop-request", "wingo:scope-changed",
    "wingo:read-error", "wingo:scan-error", "wingo:panel-error", "wingo:panel", "wingo:sync",
    "wingo:batch"].includes(message.type)) return false;
  handleMessage(message, sender).then(respond).catch(error => respond({error: error.message}));
  return true;
});
chrome.tabs.onRemoved.addListener(tabId => {
  getSession().then(session => {
    if (session?.running && session.tabId === tabId) {
      return stopSession("Authorized tab was closed.", {id: session.id});
    }
  }).catch(() => {});
});
chrome.tabs.onUpdated.addListener((tabId, changes, tab) => {
  if (changes.status === "complete" && tab?.url?.startsWith("http://127.0.0.1:") &&
      tab.url.endsWith(DEMO_PATH)) void recoverSimulator();
  if (!changes.url && changes.status !== "loading") return;
  getSession().then(session => {
    if (session?.running && session.tabId === tabId) {
      const changed = changes.url && changes.url !== session.url;
      if (changed || changes.status === "loading") {
        return stopSession(changed ? "Page URL changed. Authorize it again." :
          "Page reloaded. Authorize it again.", {id: session.id});
      }
    }
  }).catch(() => {});
});

chrome.alarms?.onAlarm.addListener(alarm => {
  if (alarm.name === SIMULATOR_ALARM) void recoverSimulator();
  if (alarm.name === COLLECTION_ALARM) void resumeCollection().catch(() => {});
});
async function resumeCollection() {
  const session = await getSession();
  if (!session?.running || !session.scope) return;
  // Worker globals vanish on suspension; the durable outbox and session survive.
  kickDelivery(session.id);
  const reply = await chrome.tabs.sendMessage(session.tabId, {
    type: "wingo:ping", sessionId: session.id,
  }).catch(() => null);
  if (!reply?.ok || reply.sessionId !== session.id) {
    await updateSession(session.id, {captureError:
      "Receiver reachable, collector inactive. Reopen the authorized tab and start collection again."});
  }
}
async function restoreSimulator() {
  if (!(await (await outbox()).get(SIMULATOR_KEY))[SIMULATOR_KEY]) return;
  await chrome.alarms.create(SIMULATOR_ALARM, {periodInMinutes: 0.5});
  await recoverSimulator();
}
chrome.runtime.onStartup?.addListener(() => { void restoreSimulator().catch(() => {}); });
chrome.runtime.onInstalled?.addListener(() => { void restoreSimulator().catch(() => {}); });

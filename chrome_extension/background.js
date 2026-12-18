"use strict";

const SESSION_KEY = "wingoCollectionSession";
const OUTBOX_KEY = "wingoHistoricalOutbox";
const INTERVAL_KEY = "wingoSyncInterval";
const DEMO_PATH = "/phase5a-demo.html";
const DEFAULT_INTERVAL = 10;
const SIMULATOR_HOST = "local.wingo_ai_research.simulator";
const SIMULATOR_KEY = "wingoPairedSimulator";
const SIMULATOR_ALARM = "wingoSimulatorReconnect";
const SIMULATOR_PORTS = [8765, 8766, 8767, 8768];
const SIMULATOR_SELECTOR = "table.history, .history-rows";
const OUTBOX_LIMIT = 8 * 1024 * 1024;
const REJECTED_LIMIT = 1024 * 1024;
const ROWS_PER_BATCH = 500;
const RECENT_LIMIT = 10000;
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
};
let operations = Promise.resolve();
let privateOutbox;
let requestInFlight;
let delivery;
let deliveryRequested;
let reconnecting;
let lastPopupReconnect = 0;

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
async function request(session, path, payload) {
  const controller = new AbortController();
  requestInFlight = {controller, id: session.id};
  try {
    let response;
    try {
      response = await fetch(session.endpoint + path, {
        method: "POST", credentials: "omit", cache: "no-store", redirect: "error",
        headers: {"Content-Type": "application/json", Authorization: "Bearer " + session.token},
        body: JSON.stringify(payload),
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(5000)]),
      });
    } catch {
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
      if (!LAYOUT_FIELDS.has(field) || !Number.isInteger(index) || index < 0 || index > 49 || used.has(index)) {
        throw new Error("The column order is not valid.");
      }
      used.add(index);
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
  return {
    kind: LAYOUT_KINDS.has(raw.kind) ? raw.kind : "none",
    problem: Object.hasOwn(LAYOUT_PROBLEMS, raw.problem) ? raw.problem : "",
    fields: Array.isArray(raw.fields) ? [...new Set(raw.fields.filter(field => LAYOUT_FIELDS.has(field)))] : [],
    rows: nonnegative(raw.rows) ?? 0,
    conflicts: nonnegative(raw.conflicts) ?? 0,
    colourFromText: nonnegative(raw.colourFromText) ?? 0,
    colourFromIndicators: nonnegative(raw.colourFromIndicators) ?? 0,
    reasons,
  };
}
async function health(session) {
  const data = await request(session, "/health", {version: 1});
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
  return updateSession(session.id, {database: pairing.database, checkedAt: Date.now(),
    connection: "Connected", error: "", retryAfter: 0});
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
  await chrome.scripting.executeScript({target: {tabId: session.tabId}, files: ["extraction.js", "content.js"]});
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
    status: "Checking the desktop receiver…", scan: EMPTY_SCAN, intervalSeconds,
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
      : accepted ? "" : current.captureError;
    let status = current.status;
    if (accepted && current.connection === "Connected") status = "New results queued";
    else if (!rows.length && !batches.some(batch => batch.scope === current.scope && !batch.rejected) &&
        current.connection === "Connected") {
      status = scan.tableFound ? "No completed visible rows"
        : LAYOUT_PROBLEMS[scan.layout?.problem] || "Waiting for a supported visible table";
    }
    await saveSession({...current, scan, status, captureError});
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

async function drain(id) {
  let session = await getSession();
  if (!session?.running || session.id !== id || !session.scope || session.retryAfter > Date.now()) return;
  try {
    if (session.connection === "Retrying" || Date.now() - session.checkedAt >= 30000) {
      if (!await checkPairing(session)) return;
    }
    let delivered = false;
    while (session?.running && session.id === id) {
      const next = (await pendingBatches()).find(batch => batch.scope === session.scope && !batch.rejected);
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
  if (delivery) {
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
    const current = await getSession();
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
      selector: demo ? current.selector : undefined, intervalSeconds: intervalSeconds ?? DEFAULT_INTERVAL};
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
  if (!session.scope) return {continue: false};
  if (message.type === "wingo:sync") {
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
});
async function restoreSimulator() {
  if (!(await (await outbox()).get(SIMULATOR_KEY))[SIMULATOR_KEY]) return;
  await chrome.alarms.create(SIMULATOR_ALARM, {periodInMinutes: 0.5});
  await recoverSimulator();
}
chrome.runtime.onStartup?.addListener(() => { void restoreSimulator().catch(() => {}); });
chrome.runtime.onInstalled?.addListener(() => { void restoreSimulator().catch(() => {}); });

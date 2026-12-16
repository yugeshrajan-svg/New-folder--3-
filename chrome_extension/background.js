"use strict";
const SESSION_KEY = "wingoCollectionSession";
let sending = false;

async function getSession() {
  return (await chrome.storage.session.get(SESSION_KEY))[SESSION_KEY] || null;
}
async function saveSession(session) {
  await chrome.storage.session.set({[SESSION_KEY]: session});
}
function validPage(url) {
  const parsed = new URL(url);
  if (parsed.protocol !== "https:" || parsed.username || parsed.password) {
    throw new Error("Open an HTTPS history page without embedded credentials.");
  }
  return parsed.href;
}
function validEndpoint(endpoint) {
  const parsed = new URL(endpoint);
  if (parsed.protocol !== "http:" || parsed.hostname !== "127.0.0.1" ||
      parsed.username || parsed.password || parsed.pathname !== "/" || parsed.search || parsed.hash) {
    throw new Error("The local address must be http://127.0.0.1:PORT.");
  }
  return parsed.origin;
}
async function stopSession(reason = "Stopped") {
  const session = await getSession();
  if (!session) return;
  await saveSession({...session, running: false, status: reason, token: ""});
  await chrome.tabs.sendMessage(session.tabId, {type: "wingo:stop"}).catch(() => {});
}
async function updateStatus(id, status, extra = {}) {
  const current = await getSession();
  if (current?.id === id && current.running) await saveSession({...current, status, ...extra});
}
async function transmit(session, payload) {
  for (let attempt = 0; attempt < 3; attempt++) {
    const current = await getSession();
    if (!current?.running || current.id !== session.id) throw new Error("Collection stopped.");
    try {
      const response = await fetch(`${session.endpoint}/collect`, {
        method: "POST", credentials: "omit", cache: "no-store", redirect: "error",
        headers: {"Content-Type": "application/json", Authorization: `Bearer ${session.token}`},
        body: JSON.stringify(payload), signal: AbortSignal.timeout(15000)
      });
      const data = await response.json();
      if (response.ok) return data;
      if (response.status < 500) {
        const error = new Error(data.error || `Local importer rejected the batch (${response.status}).`);
        error.permanent = true;
        throw error;
      }
      throw new Error(data.error || `Local importer unavailable (${response.status}).`);
    } catch (error) {
      if (error.permanent || attempt === 2) throw error;
      await new Promise(resolve => setTimeout(resolve, 500 * (attempt + 1)));
    }
  }
}
async function handleMessage(message, sender) {
  const fromPopup = !sender.tab && sender.url?.startsWith(chrome.runtime.getURL(""));
  if (message.type === "wingo:status" && fromPopup) {
    const session = await getSession();
    return session ? {...session, token: undefined} : {running: false, status: "Not started"};
  }
  if (message.type === "wingo:stop-request" && fromPopup) {
    await stopSession("Stopped by user");
    return {ok: true};
  }
  if (message.type === "wingo:start" && fromPopup) {
    if (message.authorized !== true) throw new Error("Confirm that you may collect this displayed history.");
    if (!/^[A-Za-z0-9_-]{32,256}$/.test(message.token || "")) throw new Error("Paste the desktop session token.");
    const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
    if (!tab?.id || !tab.url) throw new Error("The active page cannot be read.");
    const url = validPage(tab.url);
    const endpoint = validEndpoint(message.endpoint);
    if (typeof message.selector !== "string" || message.selector.length > 500) {
      throw new Error("Enter a short CSS selector for the visible table.");
    }
    await stopSession("Replaced by a new authorized session");
    const session = {
      id: crypto.randomUUID(), tabId: tab.id, url, endpoint, token: message.token,
      selector: message.selector.trim() || "table", running: true, status: "Reading displayed history…"
    };
    await chrome.scripting.executeScript({target: {tabId: tab.id}, files: ["extraction.js", "content.js"]});
    await saveSession(session);
    let response;
    try {
      response = await chrome.tabs.sendMessage(tab.id, {
        type: "wingo:begin", session: {id: session.id, url, selector: session.selector}
      });
    } catch {
      await stopSession("The page changed before collection could start. Authorize it again.");
      throw new Error("The page changed before collection could start. Authorize it again.");
    }
    if (!response?.ok) {
      await stopSession(response?.error || "Could not start the displayed table reader.");
      throw new Error(response?.error || "Could not start the displayed table reader.");
    }
    return {ok: true};
  }
  const session = await getSession();
  if (!session?.running || message.sessionId !== session.id || sender.tab?.id !== session.tabId ||
      sender.frameId !== 0 || sender.url !== session.url) return {continue: false};
  if (message.type === "wingo:scope-changed") {
    await stopSession("Page URL changed; authorize the new history page again.");
    return {continue: false};
  }
  if (message.type === "wingo:read-error") {
    await stopSession(`Stopped: ${String(message.error).slice(0, 400)}`);
    return {continue: false};
  }
  if (message.type !== "wingo:batch" || sending) return {continue: Boolean(session.running)};
  if (!message.payload || message.payload.source_url !== session.url ||
      !Array.isArray(message.payload.rows) || message.payload.rows.length > 5000) {
    await stopSession("Invalid displayed history payload.");
    return {continue: false};
  }
  if (!message.payload.rows.length) {
    await updateStatus(session.id, `No completed visible rows; skipped ${message.skipped || 0}.`);
    return {continue: true};
  }
  sending = true;
  try {
    const data = await transmit(session, message.payload);
    await updateStatus(session.id,
      `Saved: ${data.counts?.inserted || 0} new; ${data.counts?.duplicates || 0} duplicates; ` +
      `${data.counts?.conflicts || 0} conflicts. Skipped ${message.skipped || 0} pending/unreadable rows.`,
      {lastCapture: new Date().toISOString()});
    return {continue: (await getSession())?.running === true};
  } catch (error) {
    await stopSession(`Stopped: ${String(error.message || error).slice(0, 400)}`);
    return {continue: false};
  } finally {
    sending = false;
  }
}
chrome.runtime.onMessage.addListener((message, sender, respond) => {
  handleMessage(message, sender).then(respond).catch(error => respond({error: String(error.message || error)}));
  return true;
});
chrome.tabs.onRemoved.addListener(tabId => {
  getSession().then(session => {
    if (session?.running && session.tabId === tabId) return stopSession("Authorized tab was closed.");
  }).catch(() => {});
});
chrome.tabs.onUpdated.addListener((tabId, changes) => {
  if (!changes.url) return;
  getSession().then(session => {
    if (session?.running && session.tabId === tabId && changes.url !== session.url) {
      return stopSession("Page URL changed; authorize the new history page again.");
    }
  }).catch(() => {});
});

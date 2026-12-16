/* Injected into one user-authorized tab in Chrome's isolated extension world. */
(() => {
  "use strict";
  if (globalThis.__wingoHistoryInstalled) return;
  globalThis.__wingoHistoryInstalled = true;
  let session = null;
  let timer = null;
  let busy = false;
  const extractor = globalThis.WinGoHistoryExtractor;

  function stop() {
    session = null;
    clearTimeout(timer);
    timer = null;
  }
  function isDisplayed(element) {
    if (!element || !element.getClientRects().length) return false;
    for (let current = element; current; current = current.parentElement) {
      const style = getComputedStyle(current);
      if (current.hidden || current.getAttribute("aria-hidden") === "true" ||
          style.display === "none" || style.visibility !== "visible" || Number(style.opacity) === 0) {
        return false;
      }
    }
    const box = element.getBoundingClientRect();
    return box.width > 0 && box.height > 0 && box.bottom > 0 && box.right > 0 &&
      box.top < innerHeight && box.left < innerWidth;
  }
  function readVisibleRows(selector) {
    let tables;
    try {
      tables = [...document.querySelectorAll(selector || "table")].filter(isDisplayed);
    } catch {
      throw new Error("The history table CSS selector is invalid.");
    }
    for (const table of tables) {
      // Stay in this table; never consume a nested/hidden table's values.
      const tableRows = [...table.querySelectorAll("tr")].filter(row => row.closest("table") === table);
      let mapping = null;
      let headerRow = null;
      for (const row of tableRows.slice(0, 10)) {
        if (!isDisplayed(row)) continue;
        const cells = [...row.children].filter(cell => ["TH", "TD"].includes(cell.tagName));
        mapping = extractor.columnMapping(cells.map(cell => cell.innerText));
        if (mapping) { headerRow = row; break; }
      }
      if (!mapping) continue;
      const rows = [];
      let skipped = 0;
      let afterHeader = false;
      for (const row of tableRows) {
        if (row === headerRow) { afterHeader = true; continue; }
        if (!afterHeader || !isDisplayed(row)) continue;
        const cells = [...row.children].filter(cell => ["TH", "TD"].includes(cell.tagName));
        if (!cells.length || !cells.every(isDisplayed)) { skipped++; continue; }
        const parsed = extractor.parseCells(cells.map(cell => cell.innerText), mapping);
        if (parsed) rows.push(parsed); else skipped++;
        if (rows.length >= 5000) break;
      }
      return {rows, skipped};
    }
    throw new Error("No supported visible history table found. Required headers: Period ID, Number, Colour, Size.");
  }
  async function tick() {
    if (!session || busy) return;
    const current = session;
    if (location.href !== current.url) {
      stop();
      chrome.runtime.sendMessage({type: "wingo:scope-changed", sessionId: current.id}).catch(() => {});
      return;
    }
    if (document.visibilityState !== "visible") {
      timer = setTimeout(tick, 10000);
      return;
    }
    busy = true;
    try {
      const visible = readVisibleRows(current.selector);
      const response = await chrome.runtime.sendMessage({
        type: "wingo:batch", sessionId: current.id,
        payload: {source_url: location.href, collected_at: new Date().toISOString(), rows: visible.rows},
        skipped: visible.skipped
      });
      if (!response?.continue) stop();
    } catch (error) {
      await chrome.runtime.sendMessage({
        type: "wingo:read-error", sessionId: current.id, error: String(error.message || error)
      }).catch(() => {});
      stop();
    } finally {
      busy = false;
      if (session?.id === current.id) timer = setTimeout(tick, 10000);
    }
  }
  chrome.runtime.onMessage.addListener((message, _sender, respond) => {
    if (message.type === "wingo:begin") {
      stop();
      if (location.href !== message.session.url || location.protocol !== "https:") {
        respond({ok: false, error: "The authorized page URL changed. Authorize it again."});
        return;
      }
      session = message.session;
      respond({ok: true});
      void tick();
    } else if (message.type === "wingo:stop") {
      stop();
      respond({ok: true});
    }
  });
})();

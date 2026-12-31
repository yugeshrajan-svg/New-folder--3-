/* Injected only into the user-authorized tab's main frame, in Chrome's isolated world. */
(() => {
  "use strict";
  if (globalThis.__wingoHistoryInstalled) return;
  globalThis.__wingoHistoryInstalled = true;
  const extractor = globalThis.WinGoHistoryExtractor;
  let session = null;
  let timer = null;
  let busy = false;
  let panelHost = null;
  let panel = null;
  let secondHost = null;
  let secondPanel = null;
  let secondMoved = false;
  let panelTimer = null;
  let expiryTimer = null;
  let panelBusy = false;
  let panelState = null;
  let peekTimer = null;
  let peekAfter = 0;
  let newestSent = "";

  const EXTRA_CSS = ".wingo-header{cursor:move;touch-action:none}";
  const FULL_HEIGHT = "calc(100vh - 24px)";
  const styles = new Map();

  function readDark() {
    try { return globalThis.localStorage?.getItem("wingoTheme") !== "light"; } catch { return true; }
  }

  function setTheme(ui, view, dark) {
    styles.get(view).textContent = (dark ? ui.darkStyle : ui.lightStyle) + EXTRA_CSS;
    view.dataset.theme = dark ? "" : "light";
    const toggle = view.querySelector(".wingo-theme-toggle");
    toggle.textContent = dark ? "\u263e" : "\u2600";
    toggle.setAttribute("aria-label", dark ? "Switch to the light theme" : "Switch to the dark theme");
  }

  function buildPanel(ui, options) {
    const host = document.createElement("div");
    host.setAttribute("data-wingo-floating-panel", "");
    host.style.cssText = "all:initial;position:fixed;right:16px;bottom:16px;" +
      `width:min(360px,calc(100vw - 24px));max-height:${FULL_HEIGHT};` +
      "overflow:auto;z-index:2147483647;display:block;";
    // Closed shadow DOM keeps page selectors and the history reader out of the panel.
    const shadow = host.attachShadow({mode: "closed"});
    const style = document.createElement("style");
    const view = ui.create(document, {floating: true, ...options});
    styles.set(view, style);
    setTheme(ui, view, readDark());
    // One theme for both panels, whichever panel's button was pressed.
    view.addEventListener("wingothemechange", event => {
      for (const other of [panel, secondPanel]) if (other) setTheme(ui, other, event.detail.dark);
      try { globalThis.localStorage?.setItem("wingoTheme", event.detail.dark ? "dark" : "light"); } catch { /* ignore */ }
    });
    shadow.append(style, view);
    (document.body || document.documentElement).append(host);
    return {host, view};
  }

  function makeDraggable(host, handle, moved = () => {}) {
    let drag = null;
    handle.addEventListener("pointerdown", event => {
      if (event.button !== 0 || event.target.closest("button")) return;
      const rect = host.getBoundingClientRect();
      drag = {x: event.clientX - rect.left, y: event.clientY - rect.top};
      handle.setPointerCapture(event.pointerId);
      event.preventDefault();
    });
    handle.addEventListener("pointermove", event => {
      if (!drag || !host.isConnected) return;
      movePanel(host, event.clientX - drag.x, event.clientY - drag.y);
      moved();
    });
    const endDrag = () => { drag = null; };
    handle.addEventListener("pointerup", endDrag);
    handle.addEventListener("lostpointercapture", endDrag);
  }

  function mountPanel() {
    const ui = globalThis.WinGoPanelUI;
    if (!ui) return;
    // Reloading an extension discards its old context but can leave its DOM
    // widget behind. Keep one current collector view, including after updates.
    for (const previous of document.querySelectorAll("[data-wingo-floating-panel]")) previous.remove();
    ({host: panelHost, view: panel} = buildPanel(ui, {}));
    makeDraggable(panelHost, panel.querySelector(".wingo-header"));
    panelState = {running: true, connection: "Connecting"};
    ui.render(panel, panelState);
    panelTimer = setInterval(() => { void refreshPanel(); }, 1000);
    expiryTimer = setInterval(renderPanels, 500);
    void refreshPanel();
  }

  function renderPanels() {
    const ui = globalThis.WinGoPanelUI;
    if (!panel || !panelState) return;
    ui.render(panel, panelState);
    syncSecondPanel(ui);
  }

  // "Both research models": the second model gets its own panel; any other view removes it.
  function syncSecondPanel(ui) {
    const second = panelState?.prediction?.second;
    if (!second) { removeSecondPanel(); return; }
    if (!secondPanel) {
      ({host: secondHost, view: secondPanel} = buildPanel(ui, {secondary: true}));
      secondMoved = false;
      makeDraggable(secondHost, secondPanel.querySelector(".wingo-header"), () => { secondMoved = true; });
    }
    ui.render(secondPanel, {...panelState, prediction: second, history: []});
    if (!secondMoved) placeSecondPanel();
  }

  function removeSecondPanel() {
    if (secondHost && panelHost) panelHost.style.maxHeight = FULL_HEIGHT;
    secondHost?.remove();
    styles.delete(secondPanel);
    secondHost = secondPanel = null;
  }

  // Left of the first panel when there is room. Otherwise the two share the window's
  // height, the second above the first (or below it, when the first sits at the top).
  // The second stays where the user drags it.
  function placeSecondPanel() {
    if (!panelHost || !secondHost) return;
    const width = secondHost.getBoundingClientRect().width;
    if (panelHost.getBoundingClientRect().left - 12 - width >= 8) {
      panelHost.style.maxHeight = secondHost.style.maxHeight = FULL_HEIGHT;
      const first = panelHost.getBoundingClientRect();
      movePanel(secondHost, first.left - 12 - width,
        first.bottom - secondHost.getBoundingClientRect().height);
      return;
    }
    panelHost.style.maxHeight = secondHost.style.maxHeight =
      Math.max(120, Math.floor((innerHeight - 36) / 2)) + "px";
    const first = panelHost.getBoundingClientRect();
    const height = secondHost.getBoundingClientRect().height;
    movePanel(secondHost, first.left,
      first.top - 12 - height >= 8 ? first.top - 12 - height : first.bottom + 12);
  }

  function movePanel(host, x, y) {
    const rect = host.getBoundingClientRect();
    host.style.left = Math.max(8, Math.min(x, innerWidth - rect.width - 8)) + "px";
    host.style.top = Math.max(8, Math.min(y, innerHeight - rect.height - 8)) + "px";
    host.style.right = "auto";
    host.style.bottom = "auto";
  }

  addEventListener("resize", () => {
    for (const host of [panelHost, secondHost]) {
      if (!host) continue;
      const rect = host.getBoundingClientRect();
      movePanel(host, rect.left, rect.top);
    }
    if (!secondMoved) placeSecondPanel();
  });

  async function refreshPanel() {
    if (!session || !panel || panelBusy) return;
    const current = session;
    if (location.href !== current.url) return;
    panelBusy = true;
    try {
      const state = await chrome.runtime.sendMessage({type: "wingo:panel", sessionId: current.id});
      if (session?.id !== current.id) return;
      if (state?.continue === false) { stop(); return; }
      panelState = state || {running: false, connection: "Disconnected"};
    } catch {
      if (session?.id === current.id) panelState = {running: false, connection: "Disconnected"};
    } finally {
      panelBusy = false;
      renderPanels();
    }
  }

  const newestPeriod = rows => rows.reduce((newest, row) => /^\d{1,64}$/.test(row.period_id) &&
    (!newest || BigInt(row.period_id) > BigInt(newest)) ? row.period_id : newest, "");

  // Between scheduled scans, look for a new result once a second and send it straight away.
  // A page that is slow to read is checked less often, at no more than a tenth of its time.
  function peek() {
    if (!session || busy || timer === null || document.visibilityState !== "visible" ||
        location.href !== session.url || Date.now() < peekAfter) return;
    const started = performance.now();
    try {
      const newest = newestPeriod(extractor.readLayout(document, session.layout, session.game).rows);
      if (newest && newest !== newestSent) {
        clearTimeout(timer);
        void tick();
      }
    } catch { /* The scheduled scan reports layout problems. */ }
    peekAfter = Date.now() + 9 * (performance.now() - started);
  }

  function stop() {
    session = null;
    clearInterval(peekTimer);
    peekTimer = null;
    newestSent = "";
    clearTimeout(timer);
    timer = null;
    clearInterval(panelTimer);
    clearInterval(expiryTimer);
    panelTimer = expiryTimer = null;
    removeSecondPanel();
    panelHost?.remove();
    styles.clear();
    panelHost = panel = panelState = null;
  }

  async function tick() {
    if (!session || busy) return;
    timer = null;
    const current = session;
    if (location.href !== current.url) {
      stop();
      chrome.runtime.sendMessage({type: "wingo:scope-changed", sessionId: current.id}).catch(() => {});
      return;
    }
    busy = true;
    try {
      // A hidden tab may release already captured batches without reading its DOM.
      const message = document.visibilityState === "visible" ? {
        type: "wingo:batch", collectedAt: new Date().toISOString(),
        ...extractor.readLayout(document, current.layout, current.game),
      } : {type: "wingo:sync", visibility: "hidden"};
      if (message.rows) newestSent = newestPeriod(message.rows) || newestSent;
      const response = await chrome.runtime.sendMessage({...message, sessionId: current.id});
      if (response?.continue === false && session?.id === current.id) stop();
    } catch (error) {
      if (error.message === "The history table CSS selector is invalid." ||
          error.message === "The history row or cell selector is invalid." ||
          error.message.startsWith("Ambiguous history header") || error.message.startsWith("Layout:")) {
        chrome.runtime.sendMessage({
          type: "wingo:read-error", sessionId: current.id, error: error.message,
        }).catch(() => {});
        if (session?.id === current.id) stop();
      } else {
        chrome.runtime.sendMessage({type: "wingo:scan-error", sessionId: current.id}).catch(() => {});
      }
      // A transient worker interruption is retried on the next visible scan.
    } finally {
      busy = false;
      if (session) timer = setTimeout(tick, session.id === current.id ? session.intervalMs : 0);
    }
  }

  document.addEventListener("visibilitychange", () => {
    if (session && !busy && document.visibilityState === "visible") {
      clearTimeout(timer);
      void tick();
    }
  });

  chrome.runtime.onMessage.addListener((message, sender, respond) => {
    if (sender.id !== chrome.runtime.id) return;
    if (message.type === "wingo:begin") {
      stop();
      if (location.href !== message.session.url ||
          !(location.protocol === "https:" || message.session.demo === true)) {
        respond({ok: false, error: "The authorized page changed. Authorize it again."});
        return;
      }
      let layout;
      try {
        layout = extractor.normalizeLayout({...message.session.layout, selector: message.session.selector});
      } catch (error) {
        respond({ok: false, error: error.message});
        return;
      }
      const seconds = message.session.intervalSeconds;
      session = {...message.session, layout, intervalMs: Number.isInteger(seconds) &&
        seconds >= 2 && seconds <= 300 ? seconds * 1000 : 10000};
      respond({ok: true});
      try {
        mountPanel();
      } catch {
        chrome.runtime.sendMessage({type: "wingo:panel-error", sessionId: session.id}).catch(() => {});
      }
      peekTimer = setInterval(peek, 1000);
      void tick();
    } else if (message.type === "wingo:ping" && session?.id === message.sessionId) {
      respond({ok: true, sessionId: session.id});
      if (!busy && timer === null) void tick();
    } else if (message.type === "wingo:stop" && session?.id === message.sessionId) {
      stop();
      respond({ok: true});
    }
  });
})();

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
  let panelTimer = null;
  let expiryTimer = null;
  let panelBusy = false;
  let panelState = null;

  function mountPanel() {
    const ui = globalThis.WinGoPanelUI;
    if (!ui) return;
    // Reloading an extension discards its old context but can leave its DOM
    // widget behind. Keep one current collector view, including after updates.
    for (const previous of document.querySelectorAll("[data-wingo-floating-panel]")) previous.remove();
    panelHost = document.createElement("div");
    panelHost.setAttribute("data-wingo-floating-panel", "");
    panelHost.style.cssText = "all:initial;position:fixed;right:16px;bottom:16px;" +
      "width:min(360px,calc(100vw - 24px));max-height:calc(100vh - 24px);" +
      "overflow:auto;z-index:2147483647;display:block;";
    // Closed shadow DOM keeps page selectors and the history reader out of the panel.
    const shadow = panelHost.attachShadow({mode: "closed"});
    const style = document.createElement("style");
    style.textContent = ui.style + ".wingo-header{cursor:move;touch-action:none}";
    panel = ui.create(document, {floating: true});
    shadow.append(style, panel);
    (document.body || document.documentElement).append(panelHost);
    const handle = panel.querySelector(".wingo-header");
    let drag = null;
    handle.addEventListener("pointerdown", event => {
      if (event.button !== 0 || event.target.closest("button")) return;
      const rect = panelHost.getBoundingClientRect();
      drag = {x: event.clientX - rect.left, y: event.clientY - rect.top};
      handle.setPointerCapture(event.pointerId);
      event.preventDefault();
    });
    handle.addEventListener("pointermove", event => {
      if (!drag || !panelHost) return;
      movePanel(event.clientX - drag.x, event.clientY - drag.y);
    });
    const endDrag = () => { drag = null; };
    handle.addEventListener("pointerup", endDrag);
    handle.addEventListener("lostpointercapture", endDrag);
    panelState = {running: true, connection: "Connecting"};
    ui.render(panel, panelState);
    panelTimer = setInterval(() => { void refreshPanel(); }, 2000);
    expiryTimer = setInterval(() => {
      if (panel && panelState) ui.render(panel, panelState);
    }, 500);
    void refreshPanel();
  }

  function movePanel(x, y) {
    if (!panelHost) return;
    const rect = panelHost.getBoundingClientRect();
    panelHost.style.left = Math.max(8, Math.min(x, innerWidth - rect.width - 8)) + "px";
    panelHost.style.top = Math.max(8, Math.min(y, innerHeight - rect.height - 8)) + "px";
    panelHost.style.right = "auto";
    panelHost.style.bottom = "auto";
  }

  addEventListener("resize", () => {
    if (!panelHost) return;
    const rect = panelHost.getBoundingClientRect();
    movePanel(rect.left, rect.top);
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
      if (panel && panelState) globalThis.WinGoPanelUI.render(panel, panelState);
    }
  }

  function stop() {
    session = null;
    clearTimeout(timer);
    timer = null;
    clearInterval(panelTimer);
    clearInterval(expiryTimer);
    panelTimer = expiryTimer = null;
    panelHost?.remove();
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

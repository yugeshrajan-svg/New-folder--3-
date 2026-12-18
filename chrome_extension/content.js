/* Injected only into the user-authorized tab's main frame, in Chrome's isolated world. */
(() => {
  "use strict";
  if (globalThis.__wingoHistoryInstalled) return;
  globalThis.__wingoHistoryInstalled = true;
  const extractor = globalThis.WinGoHistoryExtractor;
  let session = null;
  let timer = null;
  let busy = false;

  function stop() {
    session = null;
    clearTimeout(timer);
    timer = null;
  }

  async function tick() {
    if (!session || busy) return;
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
      } : {type: "wingo:sync"};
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
      void tick();
    } else if (message.type === "wingo:stop" && session?.id === message.sessionId) {
      stop();
      respond({ok: true});
    }
  });
})();

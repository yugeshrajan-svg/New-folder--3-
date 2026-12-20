/* Shared, dependency-free presentation for the popup and isolated on-page panel. */
(() => {
  "use strict";
  const style = `
    :host { all: initial; color-scheme: dark; }
    * { box-sizing: border-box; }
    .wingo-panel { font: 12px/1.5 "Segoe UI", sans-serif; color: #eaf3ff;
      background: #101b2a; border: 1px solid #30465e; border-radius: 14px;
      box-shadow: 0 12px 40px #0005; overflow: hidden; }
    .wingo-header { display: flex; align-items: center; gap: 8px; padding: 12px 14px;
      border-bottom: 1px solid #263a51; }
    .wingo-brand { margin: 0; flex: 1; font-size: 15px; font-weight: 700; }
    .wingo-brand span { color: #8fa7c2; font-size: 10px; margin-left: 6px; font-weight: 500; }
    .wingo-connection { color: #a9bad0; border-radius: 12px; padding: 2px 8px; background: #20314a; }
    .wingo-connection[data-live=true] { color: #80ebc6; background: #173d38; }
    .wingo-toggle { color: #c1d5ed; background: #20314a; border: 1px solid #354c66;
      border-radius: 6px; cursor: pointer; min-width: 28px; min-height: 28px; font: inherit; }
    .wingo-body { padding: 12px; }
    .wingo-cards { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 7px; }
    .wingo-card { background: #17273a; border: 1px solid #2b425b; border-radius: 10px; padding: 10px; }
    .wingo-title { margin: 0; color: #a4b7ce; font-size: 10px; font-weight: 700; letter-spacing: .7px; }
    .wingo-value { min-height: 55px; display: flex; align-items: center; margin: 3px 0 6px;
      color: #a4b7ce; font-size: 14px; font-weight: 600; overflow-wrap: anywhere; }
    .wingo-value[data-ready=true] { color: #7fe8c4; font-size: 24px; font-weight: 700; line-height: 1.2; }
    .wingo-value[data-tone=red] { color: #ffa1ad; }
    .wingo-value[data-tone=violet] { color: #c9b2ff; }
    .wingo-period-title { display: block; font-size: 9px; color: #8fa7c2; }
    .wingo-period { display: block; font-size: 10px; color: #bdd0e7; overflow-wrap: anywhere; }
    .wingo-probability { color: #9ec9dc; font-size: 10px; margin: 0 0 6px; }
    .wingo-model { color: #efc379; font-size: 11px; margin: 8px 0; }
    .wingo-research { border-top: 1px solid #30465e; padding-top: 8px; margin-top: 10px; }
    .wingo-research h3 { font-size: 11px; margin: 9px 0 3px; color: #c3d6ec; }
    .wingo-research td { overflow-wrap: anywhere; }
    .wingo-research .wingo-table td:first-child { max-width: 110px; }
    .wingo-reason { color: #b3c7df; margin: 9px 0 0; font-size: 11px; }
    .wingo-history { margin-top: 10px; border-top: 1px solid #263a51; padding-top: 9px; }
    .wingo-history summary { color: #bdd0e7; cursor: pointer; font-weight: 600; }
    .wingo-table-scroll { overflow: auto; max-height: 285px; margin-top: 8px; }
    .wingo-table { width: 100%; border-collapse: collapse; font: inherit; font-size: 11px; }
    .wingo-table th { text-align: left; font-size: 10px; color: #8fa7c2; padding: 6px 5px; }
    .wingo-table td { padding: 5px; color: #c3d6ec; border-top: 1px solid #263a51; }
    .wingo-table tr:nth-child(even) { background: #17273a; }
    .wingo-table td:first-child { max-width: 132px; overflow: hidden; text-overflow: ellipsis; }
    .wingo-empty { color: #8fa7c2; font-size: 11px; }
    .wingo-foot { display: flex; justify-content: space-between; gap: 8px; color: #8fa7c2;
      font-size: 10px; padding-top: 10px; }
    .wingo-basis { color: #8fa7c2; font-size: 10px; margin: 8px 0 0; }
    .wingo-panel[data-collapsed=true] .wingo-body { display: none; }
    button:focus-visible, summary:focus-visible { outline: 2px solid #7fe8c4; outline-offset: 2px; }
    @media (max-width: 290px) { .wingo-cards { grid-template-columns: 1fr; }
      .wingo-value { min-height: 30px; } }
  `;

  function values(state, now = Date.now()) {
    const raw = state?.prediction;
    const period = typeof raw?.period_id === "string" && /^\d{1,64}$/.test(raw.period_id)
      ? raw.period_id : "—";
    if (raw?.mode === "research_preview" && raw.validation === "unvalidated_research") {
      const available = period !== "—" && Number.isInteger(raw.number) && raw.number >= 0 &&
        raw.number <= 9 && ["red", "green", "violet", "red+violet", "green+violet"].includes(raw.colour) &&
        ["small", "big"].includes(raw.size) && ["ready", "expired"].includes(raw.state) &&
        typeof raw.expires_at === "string" && Number.isFinite(Date.parse(raw.expires_at)) &&
        ["colour", "size", "number"].every(key => typeof raw.probabilities?.[key] === "number" &&
          Number.isFinite(raw.probabilities[key]) && raw.probabilities[key] >= 0 && raw.probabilities[key] <= 1);
      const expired = raw.state === "expired" || (raw.expires_at && Date.parse(raw.expires_at) <= now);
      const text = value => String(value).replaceAll("+", " + ").replace(/\b\w/g, letter => letter.toUpperCase());
      const active = available && !expired;
      return {period, ready: active, preview: true,
        number: active ? String(raw.number) : available ? "No estimate" : "Waiting",
        colour: active ? text(raw.colour) : available ? "No estimate" : "Waiting",
        size: active ? text(raw.size) : available ? "No estimate" : "Waiting",
        tone: raw.colour?.includes("violet") ? "violet" : raw.colour || "",
        probabilities: raw.probabilities || {},
        probability_text: raw.probability_text || {}, tied: raw.tied || {},
        expired: Boolean(expired),
        reason: expired && available ? "Expired preview · awaiting a fresh original result."
          : available && (!state?.running || state.connection !== "Connected")
            ? "Connection inactive · last stored research estimate shown."
          : typeof raw.reason === "string" ? raw.reason : "Waiting for a fresh original result."};
    }
    const ready = state?.running === true && state.connection === "Connected" &&
      raw?.state === "ready" && period !== "—" && Number.isInteger(raw.number) &&
      raw.number >= 0 && raw.number <= 9 && typeof raw.expires_at === "string" &&
      Number.isFinite(Date.parse(raw.expires_at)) && Date.parse(raw.expires_at) > now;
    if (!ready) return {period, ready: false, number: "No estimate", colour: "No estimate",
      size: "No estimate", tone: "", reason: state?.running
        ? (raw?.state === "waiting" && typeof raw.reason === "string"
          ? raw.reason.slice(0, 180) : "Waiting for a fresh, qualified model estimate.")
        : "Start collection in the extension."};
    const colour = raw.number === 0 ? "Red + Violet" : raw.number === 5 ? "Green + Violet"
      : raw.number % 2 ? "Green" : "Red";
    return {period, ready: true, number: String(raw.number), colour,
      size: raw.number < 5 ? "Small" : "Big",
      tone: colour.includes("Violet") ? "violet" : colour.toLowerCase(),
      reason: "Waiting for the matching result."};
  }

  function create(doc, {floating = false} = {}) {
    const panel = doc.createElement("section");
    panel.className = "wingo-panel";
    panel.setAttribute("aria-label", "WinGo live predictions");
    // This markup is constant. All remote text is assigned using textContent below.
    panel.innerHTML = `<header class="wingo-header"><h2 class="wingo-brand">WinGo<span>LIVE VIEW</span></h2>
      <span class="wingo-connection">Stopped</span>${floating
        ? '<button type="button" class="wingo-toggle" aria-label="Collapse predictions" aria-expanded="true">−</button>' : ""}</header>
      <div class="wingo-body"><div class="wingo-cards">${["colour", "size", "number"].map(target => `
        <article class="wingo-card" aria-label="${target} prediction"><h3 class="wingo-title">${target.toUpperCase()}</h3>
          <div class="wingo-value" data-target="${target}">No estimate</div>
          <div class="wingo-probability" data-probability="${target}" hidden></div>
          <span class="wingo-period-title">UPCOMING PERIOD</span><span class="wingo-period" data-period="${target}">—</span></article>`).join("")}</div>
        <p class="wingo-reason" role="status" aria-live="polite"></p>
        <p class="wingo-model" hidden></p>
        <section class="wingo-research" hidden>
          <h3 class="wingo-last-caption">Last resolved prediction</h3>
          <table class="wingo-table wingo-last"><thead><tr><th>Category</th><th>Predicted</th><th>Actual</th><th>Status</th></tr></thead><tbody></tbody></table>
          <h3>Wrong streaks</h3>
          <table class="wingo-table wingo-streaks"><thead><tr><th>Category</th><th>Min</th><th>Max</th><th>Avg</th><th>Current</th></tr></thead><tbody></tbody></table>
          <p class="wingo-basis">Min/max/average: completed nonzero runs. Gaps break streaks.</p>
          <details open><summary>Last 10 prediction results <span class="wingo-preview-count"></span></summary>
            <div class="wingo-table-scroll"><table class="wingo-table wingo-preview-results"><thead><tr><th>Period</th><th>Colour</th><th>Size</th><th>Number</th></tr></thead><tbody></tbody></table></div>
            <p class="wingo-preview-empty">No prospective preview history yet.</p></details>
        </section>
        <details class="wingo-history"><summary>Last 10 visible periods <span class="wingo-count">0 / 10</span></summary>
          <div class="wingo-table-scroll"><table class="wingo-table"><thead><tr><th>Period</th><th>No.</th><th>Colour</th><th>Size</th></tr></thead><tbody></tbody></table></div>
          <p class="wingo-empty">No completed periods collected yet.</p></details>
        <p class="wingo-basis">Colour and size follow the number estimate · Standard 0–9 rules.</p>
        <footer class="wingo-foot"><span>Research estimate only</span><span class="wingo-sync">No sync yet</span></footer></div>`;
    if (floating) panel.querySelector(".wingo-toggle").addEventListener("click", () => {
      const collapsed = panel.dataset.collapsed !== "true";
      panel.dataset.collapsed = String(collapsed);
      const button = panel.querySelector(".wingo-toggle");
      button.textContent = collapsed ? "+" : "−";
      button.setAttribute("aria-expanded", String(!collapsed));
      button.setAttribute("aria-label", collapsed ? "Expand predictions" : "Collapse predictions");
    });
    return panel;
  }

  function render(panel, state) {
    if (!panel) return;
    const view = values(state);
    for (const target of ["colour", "size", "number"]) {
      const field = panel.querySelector(`[data-target="${target}"]`);
      field.textContent = view[target];
      field.dataset.ready = String(view.ready);
      field.dataset.expired = String(view.expired === true);
      field.dataset.tone = target === "colour" ? view.tone : "";
      const period = panel.querySelector(`[data-period="${target}"]`);
      period.textContent = view.period;
      period.title = `Upcoming period ${view.period}`;
      const probability = panel.querySelector(`[data-probability="${target}"]`);
      probability.hidden = !view.preview;
      const score = view.probabilities?.[target];
      probability.textContent = typeof score === "number" && Number.isFinite(score) && score >= 0 && score <= 1
        ? `Estimated p: ${view.probability_text?.[target] || (score * 100).toFixed(2) + "%"}${view.tied?.[target] ? " · tied" : ""}` : "Estimated p: —";
    }
    panel.querySelector(".wingo-brand span").textContent = view.preview ? "RESEARCH PREVIEW" : "LIVE VIEW";
    panel.querySelector(".wingo-model").hidden = !view.preview;
    panel.querySelector(".wingo-model").textContent = view.preview
      ? "Selected Features v4 · Unvalidated model probabilities · Not verified accuracy" : "";
    panel.querySelector(".wingo-body > .wingo-basis").textContent = view.preview
      ? "Category choices use the stored model distributions. Champion validation remains active."
      : "Colour and size follow the number estimate · Standard 0–9 rules.";
    panel.querySelector(".wingo-research").hidden = !view.preview;
    if (view.preview) renderResearch(panel, state.prediction);
    const connection = panel.querySelector(".wingo-connection");
    connection.textContent = state?.connection || "Stopped";
    connection.title = state?.collection || "Receiver connection; collection has not been verified";
    connection.dataset.live = String(state?.running === true && state.connection === "Connected" &&
      state.collection === "Collection verified — batch acknowledged");
    const reason = panel.querySelector(".wingo-reason");
    if (reason.textContent !== view.reason) reason.textContent = view.reason;
    const sync = state?.lastSync && new Date(state.lastSync);
    panel.querySelector(".wingo-sync").textContent = sync && Number.isFinite(sync.getTime())
      ? "Synced " + sync.toLocaleTimeString() : "No sync yet";
    if (state?.collection) panel.querySelector(".wingo-sync").textContent += " · " + state.collection;
    const rows = (Array.isArray(state?.history) ? state.history : []).slice(0, 10).filter(row =>
      /^\d{1,64}$/.test(row.period_id) && /^\d$/.test(String(row.number)) &&
      ["red", "green", "violet", "red+violet", "green+violet"].includes(row.colour) &&
      ["small", "big"].includes(row.size));
    const key = JSON.stringify(rows);
    if (panel._historyKey !== key) {
      panel._historyKey = key;
      const body = panel.querySelector(".wingo-history tbody");
      body.replaceChildren(...rows.map(row => {
        const tr = panel.ownerDocument.createElement("tr");
        for (const value of [row.period_id, row.number, row.colour.replaceAll("+", " + "), row.size]) {
          const td = panel.ownerDocument.createElement("td");
          td.textContent = String(value);
          td.title = String(value);
          tr.append(td);
        }
        return tr;
      }));
    }
    panel.querySelector(".wingo-count").textContent = `${rows.length} / 10`;
    panel.querySelector(".wingo-empty").hidden = rows.length > 0;
    panel.querySelector(".wingo-history .wingo-table-scroll").hidden = rows.length === 0;
  }

  function renderResearch(panel, raw) {
    const targets = [["colour", "Colour"], ["size", "Size"], ["number", "Number"]];
    const text = value => value === null || value === undefined ? "—" : String(value).replaceAll("+", " + ");
    const fill = (selector, rows) => {
      const table = panel.querySelector(selector);
      const key = JSON.stringify(rows);
      if (table._key === key) return;
      table._key = key;
      table.replaceChildren(...rows.map(row => {
        const tr = panel.ownerDocument.createElement("tr");
        for (const value of row) {
          const td = panel.ownerDocument.createElement("td");
          td.textContent = text(value); td.title = text(value); tr.append(td);
        }
        return tr;
      }));
    };
    const last = raw.last_result;
    panel.querySelector(".wingo-last-caption").textContent = "Last resolved prediction · " + (last?.period_id || "none yet");
    fill(".wingo-last tbody", targets.map(([key, title]) =>
      [title, last?.[key], last?.actual?.[key], last?.status?.[key]]));
    fill(".wingo-streaks tbody", targets.map(([key, title]) => {
      const stats = raw.wrong_streaks?.[key];
      return [title, stats?.minimum, stats?.maximum,
        typeof stats?.average === "number" ? stats.average.toFixed(2) : null, stats?.current];
    }));
    const rows = (Array.isArray(raw.results) ? raw.results : []).slice(0, 10);
    fill(".wingo-preview-results tbody", rows.map(row => [row.period_id,
      ...targets.map(([key]) => `${text(row[key])} → ${text(row.actual?.[key])} · ${text(row.status?.[key])} · p ${text(row.probability_text?.[key])}`)]));
    panel.querySelector(".wingo-preview-count").textContent = `${rows.length} / 10`;
    panel.querySelector(".wingo-preview-empty").hidden = rows.length > 0;
  }

  globalThis.WinGoPanelUI = {style, values, create, render};
  if (typeof module !== "undefined") module.exports = globalThis.WinGoPanelUI;
})();

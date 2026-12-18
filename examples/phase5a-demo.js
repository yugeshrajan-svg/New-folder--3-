/* Refresh this local simulator's visible history for the existing read-only collector.
   The same synthetic rounds can be shown as an HTML table or as DIV rows with colour dots. */
(() => {
  "use strict";
  const table = document.querySelector("table.history");
  document.querySelectorAll("body > input, body > label").forEach(control => control.remove());
  Array.from(table.tBodies).forEach(body => body.remove());
  table.caption.textContent = "Completed synthetic rounds";

  const status = document.createElement("p");
  status.setAttribute("role", "status");
  status.textContent = "Waiting for simulated history…";
  table.before(status);
  const history = table.createTBody();
  let displayed = "";

  // Display choice: the address stays the same, so an authorized session is unaffected.
  const style = document.createElement("style");
  style.textContent = `
    .history-rows { background: white; }
    .history-rows .row { display: grid; grid-template-columns: 2fr 1fr 1fr 1fr 1.4fr 2fr; }
    .history-rows .cell { padding: .35rem 1rem; border-bottom: 1px solid #d1dfe8; }
    .history-rows .head { background: #e2edf4; font-weight: 650; }
    .dot { display: inline-block; width: .8rem; height: .8rem; border-radius: 50%; margin-right: .25rem; }
    .dot.red { background: #d93f45; } .dot.green { background: #2f9e64; } .dot.violet { background: #8a4bc4; }`;
  document.head.append(style);
  const choice = document.createElement("label");
  choice.textContent = "Display ";
  const layout = document.createElement("select");
  layout.id = "simulator-layout";
  layout.append(new Option("HTML table", "table"), new Option("DIV rows with colour dots", "rows"));
  choice.append(layout);
  status.before(choice);
  const rows = document.createElement("section");
  rows.className = "history-rows";
  const head = document.createElement("div");
  head.className = "row head";
  for (const label of ["Period ID", "Number", "Big/Small", "Colour", "Status", "Game ID"]) {
    const cell = document.createElement("div");
    cell.className = "cell";
    cell.textContent = label;
    head.append(cell);
  }
  const body = document.createElement("div");
  body.className = "history-body";
  rows.append(head, body);
  table.after(rows);
  const shown = () => {
    table.hidden = layout.value === "rows";
    rows.hidden = layout.value !== "rows";
  };
  try {
    layout.value = localStorage.getItem("simulator-layout") === "rows" ? "rows" : "table";
  } catch {
    layout.value = "table";
  }
  layout.addEventListener("change", () => {
    try {
      localStorage.setItem("simulator-layout", layout.value);
    } catch {
      // The choice still applies to this page.
    }
    shown();
  });
  shown();

  function divRow([period, number, colour, size, state, game]) {
    const row = document.createElement("div");
    row.className = "row";
    for (const value of [period, number, size]) {
      const cell = document.createElement("div");
      cell.className = "cell";
      cell.textContent = value;
      row.append(cell);
    }
    const dots = document.createElement("div");
    dots.className = "cell";
    for (const word of colour.toLowerCase().split(/[^a-z]+/).filter(Boolean)) {
      const dot = document.createElement("span");
      dot.className = "dot " + word;  // colour shown only as a dot, without text
      dots.append(dot);
    }
    row.append(dots);
    for (const value of [state, game]) {
      const cell = document.createElement("div");
      cell.className = "cell";
      cell.textContent = value;
      row.append(cell);
    }
    return row;
  }

  async function refresh() {
    try {
      const response = await fetch("/phase5a-demo-history", {
        cache: "no-store", redirect: "error", signal: AbortSignal.timeout(5000),
      });
      if (!response.ok) throw new Error("Simulator unavailable");
      const batch = await response.json();
      const next = JSON.stringify(batch.rows);
      if (next !== displayed) {
        const tableRows = document.createDocumentFragment();
        for (const row of batch.rows) {
          const tr = document.createElement("tr");
          for (const value of row) tr.insertCell().textContent = value;
          tableRows.append(tr);
        }
        history.replaceChildren(tableRows);
        body.replaceChildren(...batch.rows.map(divRow));
        displayed = next;
      }
      const pace = batch.interval === 1 ? "Accelerated · 1 round per second" : "1 round every 30 seconds";
      const progress = batch.backlog ? "Oldest unsynchronized rounds shown first." : "History is synchronized.";
      const summary = `${pace} · Latest completed period ${batch.latest}. ${progress}`;
      if (status.textContent !== summary) status.textContent = summary;
    } catch {
      // Keep already displayed rows available to the extension during an interruption.
      status.textContent = "Waiting for the local simulator to reconnect…";
    } finally {
      setTimeout(refresh, 1000);
    }
  }

  void refresh();
})();

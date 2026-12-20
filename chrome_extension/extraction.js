/* Reads only what the authorized page already displays. This module never clicks, scrolls,
   navigates, or makes requests. The parsing functions run anywhere; the layout reader needs a DOM. */
(() => {
  "use strict";
  const aliases = {
    period: "period_id", periodid: "period_id", period_id: "period_id",
    period_number: "period_id", issue: "period_id", issue_number: "period_id",
    number: "number", winning_number: "number", result_number: "number", result: "number",
    color: "colour", colour: "colour",
    size: "size", big_small: "size", bigsmall: "size",
    timestamp: "timestamp", datetime: "timestamp", date_time: "timestamp",
    event_timestamp: "timestamp", time: "timestamp",
    status: "completed", completed: "completed", is_completed: "completed",
    game: "game_id", game_id: "game_id", game_code: "game_id",
  };
  const required = ["period_id", "number", "colour", "size"];
  const accepted = new Set([...required, "timestamp", "completed", "game_id"]);
  const colours = new Set(["red", "green", "violet", "red+violet", "green+violet"]);
  const complete = new Set(["true", "1", "yes", "completed", "complete", "finished", "settled"]);
  const pending = new Set(["false", "no", "pending", "current", "open", "waiting",
    "in progress", "running", "not drawn", "cancelled", "canceled", "void"]);
  const identifier = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/;

  function canonicalHeader(value) {
    const label = String(value).trim().toLowerCase().replace(/[\s/\-]+/g, "_");
    return Object.hasOwn(aliases, label) ? aliases[label] : label;
  }

  function columnMapping(headers) {
    const mapping = {};
    for (const [index, label] of headers.entries()) {
      const field = canonicalHeader(label);
      if (!accepted.has(field)) continue;
      if (Object.hasOwn(mapping, field)) throw new Error("Ambiguous history header: " + field);
      mapping[field] = index;
    }
    return required.every(field => Object.hasOwn(mapping, field)) ? mapping : null;
  }

  function classifyCells(cells, mapping) {
    const pick = field => String(cells[mapping[field]] ?? "").trim();
    const number = pick("number");
    const status = pick("completed").toLowerCase();
    if (status === "0" || pending.has(status) || pending.has(number.toLowerCase()) ||
        ["", "-", "—", "--"].includes(number)) {
      return {status: "pending"};
    }
    const period = pick("period_id");
    const colour = mapping.colour === -1 ? expectedLabels(number).colour : pick("colour").toLowerCase().split(/[\s,+/]+/).filter(Boolean)
      .map(word => word === "purple" ? "violet" : word).sort().join("+");
    const size = pick("size").toLowerCase();
    if (!/^[0-9]{1,64}$/.test(period)) return {status: "invalid", reason: "period"};
    if (!/^[0-9]$/.test(number)) return {status: "invalid", reason: "number"};
    if (!colours.has(colour)) return {status: "invalid", reason: colour ? "colour" : "colour_missing"};
    if (!["small", "big"].includes(size)) return {status: "invalid", reason: "size"};
    if (Object.hasOwn(mapping, "completed") && !complete.has(status)) {
      return {status: "invalid", reason: "completed"};
    }
    const row = {period_id: period, number, colour, size};
    if (status) row.completed = true;
    if (Object.hasOwn(mapping, "game_id")) {
      const game = pick("game_id");
      if (!identifier.test(game)) return {status: "invalid", reason: "game"};
      row.game_id = game;
    }
    const timestamp = pick("timestamp");
    if (timestamp) {
      if (timestamp.length > 80) return {status: "invalid", reason: "timestamp"};
      row.timestamp = timestamp;
    }
    return {status: "completed", row};
  }

  function parseCells(cells, mapping) {
    return classifyCells(cells, mapping).row || null;
  }

  function visibleGaps(rows) {
    const scope = value => {
      if (!/^\d{17}$/.test(value)) return null;
      const year = +value.slice(0, 4), month = +value.slice(4, 6), day = +value.slice(6, 8);
      const date = new Date(0);
      date.setUTCFullYear(year, month - 1, day);
      return year >= 1 && date.getUTCFullYear() === year && date.getUTCMonth() === month - 1 &&
        date.getUTCDate() === day ? value.slice(0, 13) : null;
    };
    const periods = [...new Map(rows.map(row => [BigInt(row.period_id), row.period_id])).values()]
      .sort((a, b) => BigInt(a) > BigInt(b) ? 1 : BigInt(a) < BigInt(b) ? -1 : 0);
    let gaps = 0n;
    for (let i = 1; i < periods.length; i++) {
      const left = scope(periods[i - 1]), right = scope(periods[i]);
      if ((left || right) && left !== right) continue;
      gaps += BigInt(periods[i]) - BigInt(periods[i - 1]) - 1n;
    }
    return gaps.toString();
  }

  // --- Layout settings --------------------------------------------------------------------

  const MODES = new Set(["auto", "table", "rows"]);
  const COLOUR_SOURCES = new Set(["auto", "text", "indicator"]);
  const MAX_COLUMN = 49;

  function normalizeLayout(settings) {
    const raw = settings && typeof settings === "object" && !Array.isArray(settings) ? settings : {};
    const selector = (name, value) => {
      if (value === undefined || value === null || value === "") return "";
      if (typeof value !== "string" || value.length > 500) {
        throw new Error("Layout: the " + name + " must be a short CSS selector.");
      }
      return value.trim();
    };
    const mode = raw.mode ?? "auto";
    if (!MODES.has(mode)) throw new Error("Layout: choose Automatic, HTML table or Repeated rows.");
    const colourSource = raw.colourSource ?? "auto";
    if (!COLOUR_SOURCES.has(colourSource)) {
      throw new Error("Layout: colour must come from Automatic, Text or Visual indicators.");
    }
    return {
      selector: selector("container selector", raw.selector) || "table",
      mode,
      rowSelector: selector("row selector", raw.rowSelector),
      cellSelector: selector("cell selector", raw.cellSelector),
      colourSource,
      columns: raw.columns === undefined || raw.columns === null ? null : checkedColumns(raw.columns),
    };
  }

  function checkedColumns(columns) {
    if (!columns || typeof columns !== "object" || Array.isArray(columns)) {
      throw new Error("Layout: the column order is not valid.");
    }
    const used = new Set();
    const clean = {};
    for (const [field, index] of Object.entries(columns)) {
      const derivedColour = field === "colour" && index === -1;
      if (!accepted.has(field) || !Number.isInteger(index) ||
          (!derivedColour && (index < 0 || index > MAX_COLUMN)) ||
          used.has(index)) throw new Error("Layout: the column order is not valid.");
      if (!derivedColour) used.add(index);
      clean[field] = index;
    }
    if (!required.every(field => Object.hasOwn(clean, field))) {
      throw new Error("Layout: the column order must name Period, Number, Colour and Big/Small.");
    }
    return clean;
  }

  /* "period, number, skip, big/small, colour": one label per displayed column, left to right. */
  function columnsFromText(text) {
    const labels = String(text).split(/[,;|]/).map(label => label.trim());
    if (labels.length > MAX_COLUMN + 1) throw new Error("Layout: too many columns in the column order.");
    let mapping = columnMapping(labels);
    if (!mapping) {
      const fields = labels.map(canonicalHeader);
      const found = {};
      for (const [index, field] of fields.entries()) {
        if (accepted.has(field) && !Object.hasOwn(found, field)) found[field] = index;
      }
      if (Object.hasOwn(found, "period_id") && Object.hasOwn(found, "number") &&
          Object.hasOwn(found, "size") && !Object.hasOwn(found, "colour")) {
        mapping = {...found, colour: -1};
      }
    }
    if (!mapping) throw new Error("Layout: the column order must name Period, Number, Colour and Big/Small.");
    return mapping;
  }

  // --- Colour indicators ------------------------------------------------------------------

  const COLOUR_WORDS = {red: "red", green: "green", violet: "violet", purple: "violet"};

  /* Whole colour words in class names or labels: "dot red", "bg-green", "is-violet". */
  function colourWords(text) {
    return String(text).toLowerCase().split(/[^a-z]+/)
      .filter(word => Object.hasOwn(COLOUR_WORDS, word)).map(word => COLOUR_WORDS[word]);
  }

  function combineColours(found) {
    const label = [...new Set(found)].sort().join("+");
    return colours.has(label) ? label : null;
  }

  /* A strongly saturated red, green or violet fill; anything else is left unread. */
  function hueColour(css) {
    const match = /^rgba?\(([^)]+)\)$/.exec(String(css).trim());
    if (!match) return null;
    const parts = match[1].split(/[\s,/]+/).filter(Boolean)
      .map(part => part.endsWith("%") ? Number(part.slice(0, -1)) / 100 : Number(part));
    if (parts.length < 3 || parts.slice(0, 3).some(value => !Number.isFinite(value))) return null;
    const alpha = parts.length > 3 ? parts[3] : 1;
    if (!(alpha >= 0.5)) return null;
    const [r, g, b] = parts.slice(0, 3).map(value => value / 255);
    const max = Math.max(r, g, b);
    const min = Math.min(r, g, b);
    const spread = max - min;
    const lightness = (max + min) / 2;
    if (spread < 0.2 || lightness < 0.15 || lightness > 0.85) return null;
    if (spread / (1 - Math.abs(2 * lightness - 1)) < 0.35) return null;
    let hue = max === r ? ((g - b) / spread) % 6 : max === g ? (b - r) / spread + 2 : (r - g) / spread + 4;
    hue = (hue * 60 + 360) % 360;
    if (hue < 20 || hue >= 340) return "red";
    if (hue >= 80 && hue < 170) return "green";
    if (hue >= 260 && hue < 320) return "violet";
    return null;
  }

  /* The standard 0-9 profile: 0 red+violet, 5 green+violet, other even red, other odd green. */
  function expectedLabels(number) {
    const value = Number(number);
    const colour = value === 0 ? "red+violet" : value === 5 ? "green+violet" : value % 2 ? "green" : "red";
    return {colour, size: value < 5 ? "small" : "big"};
  }

  // --- Visibility (unchanged rules from the table reader) ---------------------------------

  function rendered(element, view) {
    for (let current = element; current; current = current.parentElement) {
      const style = view.getComputedStyle(current);
      if (current.hidden || current.getAttribute("aria-hidden") === "true" ||
          style.display === "none" || style.visibility !== "visible" ||
          style.contentVisibility === "hidden" || Number(style.opacity) === 0) return false;
    }
    return true;
  }

  function inView(box, view) {
    return box.width > 0 && box.height > 0 && box.bottom > 0 && box.right > 0 &&
      box.top < view.innerHeight && box.left < view.innerWidth;
  }

  function displayed(element, view) {
    return Boolean(element) && inView(element.getBoundingClientRect(), view) && rendered(element, view);
  }

  function visibleText(cell, table, view) {
    if (!displayed(cell, view)) return "";
    const doc = cell.ownerDocument;
    const text = doc.createTreeWalker(cell, view.NodeFilter.SHOW_TEXT);
    const parts = [];
    for (let node = text.nextNode(); node; node = text.nextNode()) {
      const parent = node.parentElement;
      if ((table && parent.closest("table") !== table) ||
          parent.closest("script, style, template, textarea, select") || !rendered(parent, view)) continue;
      const range = doc.createRange();
      range.selectNodeContents(node);
      const box = range.getBoundingClientRect();
      if (!inView(box, view) || box.left < 0 || box.right > view.innerWidth ||
          box.top < 0 || box.bottom > view.innerHeight) continue;
      let clipped = false;
      for (let ancestor = parent; ancestor; ancestor = ancestor.parentElement) {
        const style = view.getComputedStyle(ancestor);
        if (style.overflowX === "visible" && style.overflowY === "visible") continue;
        const bounds = ancestor.getBoundingClientRect();
        if ((style.overflowX !== "visible" && (box.left < bounds.left || box.right > bounds.right)) ||
            (style.overflowY !== "visible" && (box.top < bounds.top || box.bottom > bounds.bottom))) {
          clipped = true;
          break;
        }
      }
      if (!clipped) parts.push(node.textContent);
    }
    return parts.join(" ").trim();
  }

  /* Colours shown by visible indicators in one cell: data attributes, labels, class names,
     and, for small text-free marks only, their fill colour. */
  function indicatorColour(cell, view) {
    const found = [];
    const marks = [cell, ...cell.querySelectorAll("*")].slice(0, 40);
    for (const mark of marks) {
      if (mark.closest("script, style, template")) continue;
      if (!displayed(mark, view)) continue;
      let words = colourWords(mark.getAttribute("data-colour") || mark.getAttribute("data-color") || "");
      if (!words.length) words = colourWords(mark.getAttribute("aria-label") || mark.getAttribute("title") || "");
      if (!words.length) words = colourWords(typeof mark.className === "string" ? mark.className : "");
      if (!words.length && mark !== cell && !mark.textContent.trim()) {
        const box = mark.getBoundingClientRect();
        if (box.width <= 64 && box.height <= 64) {
          const hue = hueColour(view.getComputedStyle(mark).backgroundColor);
          if (hue) words = [hue];
        }
      }
      found.push(...words);
    }
    return {found: found.length > 0, label: found.length ? combineColours(found) : null};
  }

  // --- Layout reader ----------------------------------------------------------------------

  // The header found for a container, per layout setting: a scrolled-away header keeps applying.
  const headerCache = new WeakMap();

  function cached(container, layout) {
    return headerCache.get(container)?.get(JSON.stringify(layout)) || null;
  }

  function remember(container, layout, header) {
    if (!headerCache.has(container)) headerCache.set(container, new Map());
    const entries = headerCache.get(container);
    if (header) entries.set(JSON.stringify(layout), header);
    else entries.delete(JSON.stringify(layout));
  }

  function selectAll(root, selector, message) {
    try {
      return [...root.querySelectorAll(selector)];
    } catch {
      throw new Error(message);
    }
  }

  function outermost(elements) {
    const kept = [];
    for (const element of elements) {
      if (kept.length && kept[kept.length - 1].contains(element)) continue;
      kept.push(element);
    }
    return kept;
  }

  function cellsOf(row, cellSelector) {
    if (row.tagName === "TR") return [...row.children].filter(cell => ["TH", "TD"].includes(cell.tagName));
    if (cellSelector) {
      return outermost(selectAll(row, cellSelector, "The history row or cell selector is invalid."));
    }
    return [...row.children].filter(cell => !["SCRIPT", "STYLE", "TEMPLATE"].includes(cell.tagName));
  }

  /* Elements with at least three cells, in document order: the possible rows of a DIV layout. */
  function candidateRows(container, layout) {
    const view = container.ownerDocument.defaultView;
    const walker = container.ownerDocument.createTreeWalker(container, view.NodeFilter.SHOW_ELEMENT, {
      acceptNode(element) {
        // A sprite's <symbol>/<path> descendants are not HTML history rows.
        // Reject the subtree, so a large sprite cannot exhaust the traversal limit.
        return element.namespaceURI !== "http://www.w3.org/1999/xhtml" ||
          ["SCRIPT", "STYLE", "TEMPLATE"].includes(element.tagName)
          ? view.NodeFilter.FILTER_REJECT : view.NodeFilter.FILTER_ACCEPT;
      },
    });
    const found = [];
    let visited = 0;
    for (let element = walker.nextNode(); element && visited < 20000; element = walker.nextNode()) {
      visited++;
      if (cellsOf(element, layout.cellSelector).length >= 3) found.push(element);
    }
    return found;
  }

  function sameShape(header, row, cellCount, layout) {
    if (row.tagName !== header.tagName || cellsOf(row, layout.cellSelector).length !== cellCount) return false;
    return !header.classList.length || [...header.classList].some(name => row.classList.contains(name));
  }

  function findHeader(rows, layout, scope, view) {
    for (const row of rows.slice(0, 50)) {
      if (!displayed(row, view)) continue;
      const mapping = columnMapping(cellsOf(row, layout.cellSelector).map(cell => visibleText(cell, scope, view)));
      if (mapping) return {row, mapping};
    }
    return null;
  }

  /* The header (or configured column order) and the data rows of one container. */
  function layoutOf(container, layout, view) {
    const table = container.tagName === "TABLE" && layout.mode !== "rows" ? container : null;
    if (layout.mode === "table" && !table) return {problem: "not_table"};
    if (table) {
      const rows = [...table.rows];
      if (layout.columns) return {kind: "table", scope: table, mapping: layout.columns, rows};
      let header = cached(table, layout);
      if (header && !rows.includes(header.row)) header = null;
      header ||= findHeader(rows.slice(0, 10), layout, table, view);
      remember(table, layout, header);
      if (!header) return {problem: "header"};
      return {kind: "table", scope: table, mapping: header.mapping, rows: rows.slice(rows.indexOf(header.row) + 1)};
    }
    const candidates = layout.rowSelector
      ? outermost(selectAll(container, layout.rowSelector, "The history row or cell selector is invalid."))
      : null;
    if (layout.columns) {
      if (candidates) return {kind: "rows", mapping: layout.columns, rows: candidates};
      // Group before removing ancestors: page wrappers must not hide nested rows.
      const groups = new Map();
      const all = candidateRows(container, layout);
      const lastColumn = Math.max(...Object.values(layout.columns));
      let visibleCandidates = 0;
      for (const row of all) {
        if (cellsOf(row, layout.cellSelector).length <= lastColumn || !displayed(row, view)) continue;
        visibleCandidates++;
        const key = row.tagName + "|" + cellsOf(row, layout.cellSelector).length + "|" +
          (row.classList[0] || "");
        groups.set(key, [...(groups.get(key) || []), row]);
      }
      const ranked = [...groups.values()].map(rows => ({rows, periods: rows.filter(row =>
        /^[0-9]{1,64}$/.test(visibleText(cellsOf(row, layout.cellSelector)[layout.columns.period_id],
          null, view))).length})).sort((a, b) => b.periods - a.periods || b.rows.length - a.rows.length);
      const selected = ranked[0];
      const rows = selected?.periods ? outermost(selected.rows).filter(row => {
        const cells = cellsOf(row, layout.cellSelector);
        return !Object.entries(layout.columns).filter(([, index]) => index >= 0).every(([field, index]) =>
          canonicalHeader(visibleText(cells[index], null, view)) === field);
      }) : [];
      const problem = rows.length ? "" : all.length && !visibleCandidates ? "rows_hidden"
        : visibleCandidates ? "rows_unmatched" : "rows";
      return {kind: "rows", mapping: layout.columns, rows, problem,
        discovery: {candidates: all.length, visibleCandidates, groups: groups.size, selectedRows: rows.length}};
    }
    let header = cached(container, layout);
    if (header && !container.contains(header.row)) header = null;
    const all = candidateRows(container, layout);
    header ||= findHeader(candidates || all, layout, null, view) || (candidates && findHeader(all, layout, null, view));
    remember(container, layout, header);
    if (!header) return {problem: all.length ? "header" : "rows"};
    const order = element => header.row.compareDocumentPosition(element) & view.Node.DOCUMENT_POSITION_FOLLOWING;
    const cellCount = cellsOf(header.row, layout.cellSelector).length;
    const rows = (candidates || outermost(all.filter(row => sameShape(header.row, row, cellCount, layout))))
      .filter(row => row !== header.row && !row.contains(header.row) && !header.row.contains(row) && order(row));
    return {kind: "rows", mapping: header.mapping, rows};
  }

  function resolveColour(texts, mapping, cells, layout, view) {
    const index = mapping.colour;
    const words = String(texts[index] ?? "").toLowerCase().split(/[\s,+/]+/).filter(Boolean);
    const textHasColour = words.some(word => Object.hasOwn(COLOUR_WORDS, word));
    if (layout.colourSource === "text" || (layout.colourSource === "auto" && textHasColour) || !cells[index]) {
      return {texts, source: "text"};
    }
    const indicator = indicatorColour(cells[index], view);
    if (!indicator.found && words.length && layout.colourSource === "auto") {
      return {texts, source: "text"};  // unrecognised colour text stays reported as such
    }
    const changed = [...texts];
    changed[index] = indicator.label || "";
    return {texts: changed, source: "indicator", conflict: indicator.found && !indicator.label};
  }

  /* One visible history: an HTML table or repeated DIV rows, text fields, colour indicators. */
  function readLayout(doc, settings, game) {
    const view = doc.defaultView;
    const layout = normalizeLayout(settings);
    const allowTextFallback = layout.mode === "auto" && layout.colourSource === "auto" &&
      !layout.rowSelector && !layout.cellSelector;
    const containers = selectAll(doc, layout.selector, "The history table CSS selector is invalid.");
    let problem = containers.length ? "" : "container";
    for (const container of containers.slice(0, 50)) {
      // Some mobile single-page apps give <body> an empty layout box while their
      // visible history is rendered by positioned descendants. The body is still
      // a valid scan scope; visibility is checked on the actual rows and cells.
      if (container !== doc.body && !displayed(container, view)) {
        problem ||= "container";
        continue;
      }
      const found = layoutOf(container, layout, view);
      if (!found.mapping) {
        if (!problem || problem === "container") problem = found.problem;
        continue;
      }
      const result = readRows(found, layout, game, view);
      if (result.rows.length) return result;
      const textRows = allowTextFallback ? readVisibleTextRows(doc, game) : null;
      if (textRows?.rows.length) return textRows;
      return result;
    }
    const textRows = allowTextFallback ? readVisibleTextRows(doc, game) : null;
    if (textRows?.rows.length) return textRows;
    const diagnostics = {kind: "none", problem: problem || "container", fields: [], rows: 0, conflicts: 0,
      colourFromText: 0, colourFromIndicators: 0, reasons: {}};
    return {rows: [], scan: {pending: 0, invalid: 0, repeats: 0, gaps: "0", tableFound: false,
      layout: diagnostics}};
  }

  function readRows(found, layout, game, view) {
    const rows = [];
    const reasons = {};
    const scan = {pending: 0, invalid: 0, repeats: 0, gaps: "0", tableFound: true};
    const diagnostics = {kind: found.kind, problem: found.problem || "", rows: 0, conflicts: 0, colourFromText: 0,
      colourFromIndicators: 0, reasons,
      fields: Object.entries(found.mapping).sort((a, b) => a[1] - b[1]).map(([field]) => field)};
    if (found.discovery) Object.assign(diagnostics, found.discovery);
    const seen = new Set();
    const periods = new Map();
    const invalid = reason => {
      scan.invalid++;
      reasons[reason] = (reasons[reason] || 0) + 1;
    };
    for (const row of found.rows) {
      if (!displayed(row, view)) continue;
      const cells = cellsOf(row, layout.cellSelector);
      if (!cells.length || cells.every(cell => cell.tagName === "TH")) continue;
      diagnostics.rows++;
      const texts = cells.map(cell => visibleText(cell, found.scope, view));
      const colour = resolveColour(texts, found.mapping, cells, layout, view);
      const item = classifyCells(colour.texts, found.mapping);
      if (item.status === "pending") {
        scan.pending++;
        continue;
      }
      if (item.status !== "completed") {
        invalid(colour.conflict && item.reason === "colour_missing" ? "colour_conflict" : item.reason);
        continue;
      }
      if (colour.source === "indicator" && expectedLabels(item.row.number).colour !== item.row.colour) {
        invalid("colour_unconfirmed");  // a visual reading is kept only when the number confirms it
        continue;
      }
      if (game && item.row.game_id && item.row.game_id !== game) {
        invalid("game");
        continue;
      }
      const identity = JSON.stringify(item.row);
      if (seen.has(identity)) {
        scan.repeats++;
        continue;
      }
      seen.add(identity);
      const earlier = periods.get(item.row.period_id);
      if (earlier !== undefined && earlier !== identity) diagnostics.conflicts++;
      periods.set(item.row.period_id, identity);
      diagnostics[colour.source === "indicator" ? "colourFromIndicators" : "colourFromText"]++;
      rows.push(item.row);
      if (rows.length >= 5000) break;
    }
    scan.gaps = visibleGaps(rows);
    if (found.rows.length && !diagnostics.rows) diagnostics.problem = "rows_hidden";
    scan.layout = diagnostics;
    return {rows, scan};
  }

  // BDG renders its history as deeply nested mobile cards. When the visual
  // row structure is not exposed as usable cells, recover only the visible
  // completed row pattern from the page text. Colour follows the declared
  // standard 0-9 profile and is never read from hidden data or an API.
  function readVisibleTextRows(doc, game) {
    const text = String(doc.body?.innerText || "");
    const pattern = /(\d{10,64})\s+([0-9])\s+(Small|Big)\b/gi;
    const rows = [];
    const seen = new Set();
    let match;
    while ((match = pattern.exec(text))) {
      const number = match[2];
      const labels = expectedLabels(number);
      const row = {
        period_id: match[1],
        number,
        colour: labels.colour,
        size: match[3].toLowerCase(),
      };
      const identity = JSON.stringify(row);
      if (!seen.has(identity)) {
        seen.add(identity);
        rows.push(row);
      }
      if (rows.length >= 5000) break;
    }
    const scan = {pending: 0, invalid: 0, repeats: 0, gaps: "0", tableFound: rows.length > 0,
      layout: {
        kind: "rows", problem: "", rows: rows.length, conflicts: 0,
        colourFromText: rows.length, colourFromIndicators: 0, reasons: {},
        fields: ["period_id", "number", "colour", "size"],
      }};
    scan.gaps = visibleGaps(rows);
    return {rows, scan};
  }

  const exported = Object.freeze({
    canonicalHeader, columnMapping, classifyCells, parseCells, visibleGaps,
    normalizeLayout, columnsFromText, colourWords, combineColours, hueColour, expectedLabels, readLayout,
  });
  globalThis.WinGoHistoryExtractor = exported;
  if (typeof module !== "undefined" && module.exports) module.exports = exported;
})();

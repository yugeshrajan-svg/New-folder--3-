/* Plain-text parsing only. This module never clicks, navigates, or makes requests. */
(() => {
  "use strict";
  const aliases = {
    period: "period_id", periodid: "period_id", period_id: "period_id",
    period_number: "period_id", issue: "period_id",
    number: "number", winning_number: "number", result: "number",
    color: "colour", colour: "colour",
    size: "size", big_small: "size", bigsmall: "size",
    timestamp: "timestamp", datetime: "timestamp", date_time: "timestamp", time: "timestamp"
  };
  function canonicalHeader(value) {
    const label = String(value).trim().toLowerCase().replace(/[\s/\-]+/g, "_");
    return aliases[label] || label;
  }
  function columnMapping(headers) {
    const mapping = {};
    for (const [index, label] of headers.entries()) {
      const field = canonicalHeader(label);
      if (!["period_id", "number", "colour", "size", "timestamp"].includes(field)) continue;
      if (Object.hasOwn(mapping, field)) throw new Error(`Ambiguous history header: ${field}`);
      mapping[field] = index;
    }
    return ["period_id", "number", "colour", "size"].every(field => Object.hasOwn(mapping, field))
      ? mapping : null;
  }
  function normalizeColour(value) {
    const parts = String(value).trim().toLowerCase().split(/[\s,+/]+/).filter(Boolean);
    if (parts.every(part => ["red", "green", "violet", "purple"].includes(part))) {
      return parts.join("+");
    }
    return String(value).trim();
  }
  function parseCells(cells, mapping) {
    const pick = field => String(cells[mapping[field]] ?? "").trim();
    // A pending/current round has no completed numeric result. Ignore it.
    const period = pick("period_id");
    const number = pick("number");
    if (!/^[0-9]{1,64}$/.test(period) || !/^[0-9]$/.test(number)) return null;
    const row = {
      period_id: period,
      number,
      colour: normalizeColour(pick("colour")),
      size: pick("size").toLowerCase()
    };
    if (Object.hasOwn(mapping, "timestamp") && pick("timestamp")) row.timestamp = pick("timestamp");
    return row;
  }
  const exported = Object.freeze({canonicalHeader, columnMapping, normalizeColour, parseCells});
  globalThis.WinGoHistoryExtractor = exported;
  if (typeof module !== "undefined" && module.exports) module.exports = exported;
})();

// Triage page: the model's label for each new paper, with the curator's accept or override.

import { api, clear, day, el, initPage, link, links, say, sayError } from "./common.js";

const form = document.getElementById("filters");
const q = document.getElementById("q");
const label = document.getElementById("label");
const decision = document.getElementById("decision");
const rows = document.getElementById("rows");
const count = document.getElementById("count");
let labels = [];

function scoreCell(row) {
  if (row.distriage_score === undefined || row.distriage_score === null) return el("span", { class: "muted" }, "none");
  const week = row.first_seen_week;
  const text = Number(row.distriage_score).toFixed(2);
  if (row.score_valid === false) {
    return el("span", {}, el("span", { class: "flag" }, `${text} ⚠`),
      el("span", { class: "small warn-text block" }, "from DisTriage weeks whose scores are not valid"),
      week ? el("span", { class: "muted small block" }, `first listed ${week}`) : null);
  }
  return el("span", {}, text, week ? el("span", { class: "muted small block" }, `first listed ${week}`) : null);
}

async function decide(row, body, cell) {
  try {
    const data = await api("/api/triage/decide", { method: "POST", body: { pmid: row.pmid, ...body } });
    row.decision = data.decision;
    clear(cell).append(...decisionCell(row, cell));
    say(body.action === "reopen" ? "Decision undone." : "Saved.", "ok");
  } catch (error) {
    sayError(error);
  }
}

function overrideForm(row, cell) {
  const id = `ov-${row.pmid}`;
  const pick = el("select", { id }, labels
    .filter((l) => l !== row.llm_label).map((l) => el("option", { value: l }, l)));
  const noteId = `ovn-${row.pmid}`;
  const note = el("input", { id: noteId, type: "text", maxlength: "2000" });
  const f = el("form", { class: "stack inline-form" },
    el("label", { for: id }, "Your label"), pick, el("label", { for: noteId }, "Note (optional)"), note,
    el("div", { class: "row" }, el("button", { type: "submit", class: "btn primary small" }, "Save"),
      el("button", { type: "button", class: "btn small", onclick: () => clear(cell).append(...decisionCell(row, cell)) },
        "Cancel")));
  f.addEventListener("submit", (event) => {
    event.preventDefault();
    decide(row, { action: "override", label: pick.value, note: note.value }, cell);
  });
  return f;
}

function decisionCell(row, cell) {
  if (row.decision) {
    const d = row.decision;
    const undo = el("button", { type: "button", class: "btn small" }, "Undo");
    undo.addEventListener("click", () => decide(row, { action: "reopen" }, cell));
    return [el("span", { class: `pill ${d.decision === "accepted" ? "st-accepted" : "st-edited"}` },
      d.decision === "accepted" ? `Accepted: ${d.label}` : `Overridden: ${d.label}`),
    el("span", { class: "muted small block" }, `${d.by || ""} ${day(d.at)}${d.note ? ` · “${d.note}”` : ""}`), undo];
  }
  const accept = el("button", { type: "button", class: "btn primary small" }, "Accept");
  accept.addEventListener("click", () => decide(row, { action: "accept" }, cell));
  const override = el("button", { type: "button", class: "btn small" }, "Override");
  override.addEventListener("click", () => {
    clear(cell).append(overrideForm(row, cell));
    cell.querySelector("select")?.focus();
  });
  return [el("div", { class: "row" }, accept, override)];
}

async function load() {
  const params = new URLSearchParams({ q: q.value.trim(), label: label.value, decision: decision.value });
  try {
    const data = await api(`/api/triage?${params}`);
    labels = data.labels || [];
    const known = new Set([...label.options].map((o) => o.value));
    for (const l of labels) if (!known.has(l)) label.append(el("option", { value: l }, l));
    clear(rows);
    if (!data.queue) {
      rows.append(el("tr", {}, el("td", { colspan: "5", class: "muted" },
        "No triage queue yet (data/queue/queue.sqlite). Papers appear here once triage has run.")));
      count.textContent = "";
      return;
    }
    for (const row of data.papers) {
      const cell = el("td", { class: "decide" });
      cell.append(...decisionCell(row, cell));
      rows.append(el("tr", {},
        el("td", {}, link(links.pubmed(row.pmid), row.pmid)),
        el("td", {}, el("span", { class: "title" }, row.title || ""),
          el("span", { class: "muted small block" }, [row.journal, row.year].filter(Boolean).join(" "))),
        el("td", { class: "num" }, scoreCell(row)),
        el("td", {}, el("strong", {}, row.llm_label || ""),
          row.llm_reason ? el("span", { class: "small block" }, row.llm_reason) : null,
          row.llm_model ? el("span", { class: "muted small block" }, row.llm_model) : null),
        cell));
    }
    if (!data.papers.length) rows.append(el("tr", {}, el("td", { colspan: "5", class: "muted" }, "No paper matches.")));
    count.textContent = `${data.papers.length} shown of ${data.total} triaged.`;
  } catch (error) {
    sayError(error);
  }
}

initPage();
form.addEventListener("submit", (event) => {
  event.preventDefault();
  load();
});
label.addEventListener("change", load);
decision.addEventListener("change", load);
load();

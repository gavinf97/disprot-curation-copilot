// Paper page: the paper on the left, one card per draft on the right.

import { add, api, clear, day, el, info, initPage, link, links, say, sayError, when } from "./common.js";
import { termPicker } from "./picker.js";
import { pdbSegments, track } from "./track.js";
import { createViewer } from "./viewer.js";

const parts = location.pathname.split("/").map(decodeURIComponent);
const RUN = parts[2];
const PMID = parts[3];
const enc = encodeURIComponent;

const NOVELTY = {
  new_protein: "Protein not in DisProt yet",
  new_region: "No DisProt region overlaps this one",
  new_term_on_region: "DisProt has this region with another term",
  new_evidence: "DisProt has this region and term with other evidence",
  boundary_variant: "DisProt has this term and evidence from this paper, with other boundaries",
  duplicate: "DisProt already has this region, term and evidence",
  conflict: "Overlaps a DisProt region with different boundaries or a conflicting term",
  unknown: "Not compared with DisProt",
};
const STATE_LABEL = { proposed: "To review", accepted: "Accepted", edited: "Edited", rejected: "Rejected" };
const OWN_WORDS = "Curator statement"; // a statement in the curator's own words, not a quote

const page = {
  paper: null,
  viewer: null,
  vocab: { statement_types: [], xref_dbs: [] },
  notes: {}, // draft_id -> { problem: override note }, kept while the page is open
};

function notesFor(draftId) {
  page.notes[draftId] = page.notes[draftId] || {};
  return page.notes[draftId];
}

// ── Head ────────────────────────────────────────────────────────────────────────────────────

function renderHead() {
  const { paper, run, queue, demo, drafts } = page.paper;
  document.title = `${PMID} · DisProt review`;
  const head = clear(document.getElementById("paper-head"));
  head.append(el("p", { class: "crumbs" }, el("a", { href: "/queue" }, "Queue"), ` › run ${RUN}`));
  head.append(el("h1", {}, paper.title || `PMID ${PMID}`));
  const bits = [link(links.pubmed(PMID), `PMID ${PMID}`), link(links.europepmc(PMID), "Europe PMC")];
  if (paper.doi) bits.push(link(links.doi(paper.doi), `doi:${paper.doi}`));
  if (paper.pmcid) bits.push(document.createTextNode(paper.pmcid));
  const where = [paper.journal, paper.year].filter(Boolean).join(" ");
  if (where) bits.push(document.createTextNode(where));
  if (paper.licence) bits.push(document.createTextNode(`licence ${paper.licence}`));
  head.append(el("p", { class: "meta" }, bits.flatMap((b, i) => (i ? [" · ", b] : [b]))));
  const runBits = [`Drafted in run ${RUN}`];
  if (run.model) runBits.push(`model ${run.model}`);
  const cost = run.cost_usd ?? run.cost;
  if (cost !== undefined && cost !== null) runBits.push(`cost $${Number(cost).toFixed(2)}`);
  const secs = run.duration_s ?? run.seconds;
  if (secs) runBits.push(`${Math.round(secs)} s`);
  head.append(el("p", { class: "meta muted" }, runBits.join(" · ")));
  if (queue) {
    head.append(el("p", { class: "meta muted" }, [
      `Queue stage: ${queue.stage ?? "?"}`,
      queue.distriage_score != null ? `DisTriage ${Number(queue.distriage_score).toFixed(2)}` : null,
      queue.llm_label ? `model label: ${queue.llm_label}` : null].filter(Boolean).join(" · ")));
  }
  if (demo) {
    head.append(el("p", { class: "notice" }, el("strong", {}, "Demo data. "),
      "These drafts are copied from the public DisProt release and the text is made of DisProt's quoted "
      + "statements. No model was run."));
  }
  const counts = { proposed: 0, accepted: 0, edited: 0, rejected: 0 };
  for (const d of drafts) counts[d.state] += 1;
  head.append(el("p", { class: "progress", role: "status" },
    `${drafts.length} draft${drafts.length === 1 ? "" : "s"}: ${counts.proposed} to review, `
    + `${counts.accepted} accepted, ${counts.edited} edited, ${counts.rejected} rejected.`));
}

// ── Viewer ──────────────────────────────────────────────────────────────────────────────────

function viewerStatus(text, kind = "") {
  const box = document.getElementById("viewer-status");
  box.textContent = text;
  box.className = `viewer-status ${kind}`;
}

async function openViewer(prefer) {
  const { files } = page.paper;
  const body = document.getElementById("viewer");
  const base = `/api/papers/${enc(RUN)}/${enc(PMID)}`;
  page.viewer = await createViewer(body, {
    textUrl: files.text ? `${base}/text` : null,
    pdfUrl: files.pdf ? `${base}/pdf` : null,
    prefer,
    progress: (text) => viewerStatus(text),
  });
  const kind = document.getElementById("viewer-kind");
  kind.textContent = { pdf: "PDF", text: "Saved text", none: "No paper" }[page.viewer.kind];
  const toggle = document.getElementById("viewer-toggle");
  toggle.hidden = !(files.pdf && files.text);
  toggle.textContent = page.viewer.kind === "pdf" ? "Show saved text" : "Show PDF";
  const jump = clear(document.getElementById("viewer-jump"));
  jump.append(el("option", { value: "" }, page.viewer.kind === "pdf" ? "Go to page…" : "Go to section…"));
  for (const mark of page.viewer.marks) jump.append(el("option", { value: mark.id }, mark.label));
  jump.disabled = !page.viewer.marks.length;
}

// ── Cards ───────────────────────────────────────────────────────────────────────────────────

function clientProblems(d) {
  const notes = notesFor(d.draft_id);
  const out = [];
  if (!d.evidence_seen) out.push("Open at least one statement in the paper first.");
  for (const p of d.unresolved) if (!(notes[p] || "").trim()) out.push(`Fix or override: ${p}`);
  return out;
}

function regionsList(protein) {
  if (!protein || !protein.regions.length) return null;
  return el("details", { class: "regions" },
    el("summary", {}, `DisProt regions on this protein (${protein.regions.length})`),
    el("ul", { class: "plain small" }, protein.regions.map((r) => el("li", {},
      `${r.start}–${r.end} ${r.term_name || r.term_id || ""}`, el("span", { class: "muted" },
        ` · ${r.ec_name || ""} · ${r.reference_source || ""} ${r.reference_id || ""} · ${r.region_id}`)))));
}

function termsBlock(d) {
  const r = d.region;
  const xrefs = (r.cross_refs || []).map((x) => (x.db === "PDB" ? link(links.pdb(x.id), `PDB ${x.id}`)
    : document.createTextNode(`${x.db} ${x.id}`)));
  const list = el("dl", { class: "terms" },
    el("dt", {}, "Term"), el("dd", {}, `${r.term_name} `, el("span", { class: "muted" },
      `${r.term_id} · ${r.term_namespace}`)),
    el("dt", {}, "Evidence"), el("dd", {}, `${r.ec_name} `, el("span", { class: "muted" }, r.ec_id)),
    el("dt", {}, "Cross refs"), el("dd", {}, xrefs.length ? xrefs.flatMap((x, i) => (i ? [", ", x] : [x])) : "none"));
  return list;
}

function editedNote(d) {
  const fields = new Set(d.edited_fields);
  if (!fields.size) return null;
  const ai = d.ai_region;
  const shown = [];
  if (fields.has("start")) shown.push(`start (AI: ${ai.start})`);
  if (fields.has("end")) shown.push(`end (AI: ${ai.end})`);
  if ([...fields].some((f) => f.startsWith("term_") || f === "disprot_namespace")) shown.push(`term (AI: ${ai.term_name})`);
  if ([...fields].some((f) => f.startsWith("ec_"))) shown.push(`evidence (AI: ${ai.ec_name})`);
  if (fields.has("statement")) shown.push("statements");
  if (fields.has("cross_refs")) shown.push("cross references");
  return el("p", { class: "edited-note" }, `Edited: ${shown.join(", ")}`);
}

function blockingBlock(d) {
  if (!d.blocking.length) return null;
  const notes = notesFor(d.draft_id);
  const items = d.blocking.map((b, i) => {
    if (b.resolved) {
      const how = b.how === "edit" ? "fixed by an edit" : `overridden: “${b.note}”`;
      return el("li", { class: "resolved" }, el("span", { class: "tick", "aria-hidden": "true" }, "✓ "), b.problem,
        el("span", { class: "muted" }, ` (${how}${b.by ? `, ${b.by}` : ""})`));
    }
    const id = `ov-${cssId(d.draft_id)}-${i}`;
    const area = el("textarea", { id, rows: "2", "data-problem": b.problem,
      disabled: d.state !== "proposed" });
    area.value = notes[b.problem] || "";
    area.addEventListener("input", () => {
      notes[b.problem] = area.value;
      refreshActions(d);
    });
    return el("li", {}, el("span", { class: "problem" }, b.problem),
      el("label", { for: id, class: "small" }, "Override: why this is fine (required to override)"), area);
  });
  return el("section", { class: "blocking", "aria-label": "Blocking checks" },
    el("h3", {}, "Blocking checks"), el("ul", { class: "plain" }, items),
    d.unresolved.length ? el("p", { class: "small" },
      "Accept stays off until each one is fixed by an edit or overridden with a note.") : null);
}

function warningsBlock(d) {
  const warnings = d.checks.warnings || [];
  if (!warnings.length) return null;
  return el("section", { class: "warnings", "aria-label": "Warnings" }, el("h3", {}, "Warnings"),
    el("ul", { class: "plain" }, warnings.map((w) => el("li", {}, w))));
}

function statementsBlock(d, box) {
  const opened = new Set(d.opened.map((o) => o.index));
  const list = el("ol", { class: "statements" }, d.statements.map((s, i) => {
    if (s.type === OWN_WORDS) {  // not a quote: nothing to find in the paper
      return el("li", {}, el("div", { class: "quote own" }, el("span", { class: "stype" }, s.type),
        el("span", { class: "qtext" }, s.text)), el("span", { class: "qflag" }, "own words, not from the paper"));
    }
    const flag = s.found === true ? el("span", { class: "qflag ok" }, "in saved text")
      : s.found === false ? el("span", { class: "qflag bad" }, "not found in saved text")
        : el("span", { class: "qflag" }, "not checked");
    const button = el("button", { type: "button", class: `quote${opened.has(i) ? " opened" : ""}`,
      "aria-label": `Show statement ${i + 1} in the paper` },
    el("span", { class: "stype" }, s.type), el("span", { class: "qtext" }, s.text));
    button.addEventListener("click", () => openQuote(d, i, box));
    return el("li", {}, button, flag);
  }));
  return el("section", { "aria-label": "Statements" }, el("h3", {}, "Statements"), list,
    d.statements.length ? null : el("p", { class: "warn-text" }, "No statement. Add one with Edit."));
}

function checksLine(d) {
  const c = d.checks.coordinates || {};
  const bits = [];
  if (c.status) {
    let text = `Coordinates: ${c.status}`;
    if (c.method) text += ` (${c.method})`;
    if (Number.isInteger(c.offset) && c.offset) text += `, offset ${c.offset > 0 ? "+" : ""}${c.offset}`;
    if (c.anchors_checked) text += `, ${c.anchors_passed ?? 0}/${c.anchors_checked} named residues match`;
    bits.push(text);
  }
  const prov = d.provenance || {};
  if (prov.agent_confidence) bits.push(`model confidence: ${prov.agent_confidence}`);
  const asStated = prov.as_stated;
  if (asStated && (asStated.text || asStated.start)) {
    bits.push(`as stated: ${asStated.text || `${asStated.start}–${asStated.end}`}${asStated.frame ? ` (${asStated.frame})` : ""}`);
  }
  const out = [el("p", { class: "small muted" }, bits.join(" · "))];
  for (const note of c.notes || []) out.push(el("p", { class: "small muted" }, note));
  if (prov.agent_note) out.push(el("p", { class: "agent-note" }, el("strong", {}, "Model note: "), prov.agent_note));
  return out;
}

function historyBlock(d) {
  if (!d.history.length) return null;
  return el("details", { class: "history" }, el("summary", {}, `History (${d.history.length})`),
    el("ol", { class: "plain small" }, d.history.map((h) => el("li", {},
      `${when(h.at)} · ${h.by || "?"} · ${h.action}${h.note ? ` · “${h.note}”` : ""}`))));
}

// Residues without coordinates in the PDB entries of this draft (from the local SIFTS cache).
function pdbOf(d) {
  return [d.checks.coordinates?.pdb, ...(d.pdb_unobserved || [])].flatMap(pdbSegments);
}

function pdbNote(d) {
  const items = d.pdb_unobserved || [];
  if (!items.length) return null;
  const name = (p) => `PDB ${p.pdb_id.toUpperCase()}${p.chain ? ` chain ${p.chain}` : ""}`;
  const bits = items.filter((p) => p.cached).map((p) => {
    if (p.mapped === false) return `${name(p)}: no residue maps to this protein`;
    if (!p.unobserved.length) return `${name(p)}: every residue has coordinates`;
    return `${name(p)}: no coordinates for ${p.unobserved.map((u) => `${u[0]}–${u[1]}`).join(", ")} (hatched)`;
  });
  const missing = items.filter((p) => !p.cached);
  if (missing.length) bits.push(`${missing.map(name).join(", ")}: residue coverage unknown (no SIFTS file on this computer)`);
  return el("p", { class: "small muted" }, bits.join(" · "));
}

function cssId(text) {
  return String(text).replace(/[^A-Za-z0-9_-]/g, "_");
}

function card(d) {
  const id = `card-${cssId(d.draft_id)}`;
  const box = el("article", { class: `card state-${d.state}`, id, "aria-labelledby": `${id}-h`, tabindex: "-1" });
  const protein = d.protein || { acc: "?", regions: [] };
  const novelty = d.novelty?.class || "unknown";
  box.append(el("header", { class: "card-head" },
    el("span", { class: `novelty nov-${novelty}`, title: NOVELTY[novelty] || "" }, novelty.replaceAll("_", " ")),
    el("h2", { id: `${id}-h` }, link(links.uniprot(protein.acc), protein.acc), " ",
      el("span", { class: "pname" }, protein.name || ""),
      protein.organism ? el("span", { class: "muted small" }, ` · ${protein.organism}`) : null),
    el("span", { class: `pill st-${d.state}` }, STATE_LABEL[d.state] || d.state)));
  const len = protein.length;
  box.append(el("p", { class: "region-line" }, "Residues ", el("strong", {}, `${d.region.start}–${d.region.end}`),
    len ? ` of ${len}` : "", protein.disprot_id ? [" · ", link(links.disprot(protein.disprot_id), protein.disprot_id)]
      : " · not in DisProt",
    d.novelty?.best_overlap != null ? el("span", { class: "muted" }, ` · overlap ${d.novelty.best_overlap}`) : null));
  const holder = el("div", { class: "track-box" });
  holder.append(track({ length: len, regions: protein.regions, draft: d.region,
    pdb: pdbOf(d) }));
  add(box, holder, pdbNote(d), regionsList(protein), termsBlock(d), editedNote(d), blockingBlock(d), warningsBlock(d),
    statementsBlock(d, box), checksLine(d));
  if (d.stale) {
    box.append(el("p", { class: "error-text" }, "This draft changed after the decision below. Reopen it and review again."));
  }
  add(box, actions(d, box, holder), historyBlock(d));
  return box;
}

function actions(d, box, holder) {
  const wrapBox = el("div", { class: "actions-box" });
  if (d.state !== "proposed") {
    const dec = d.decision || {};
    const verb = { accepted: "Accepted", edited: "Edited and accepted", rejected: "Rejected" }[d.state];
    const reopen = el("button", { type: "button", class: "btn" }, "Reopen");
    reopen.addEventListener("click", () => act(d, "reopen", {}));
    wrapBox.append(el("p", { class: "decision" }, `${verb} by ${dec.by || "?"} on ${day(dec.at)}`,
      dec.note ? el("span", { class: "muted" }, ` · “${dec.note}”`) : null), el("div", { class: "row" }, reopen));
    return wrapBox;
  }
  const why = el("p", { class: "why small", id: `why-${cssId(d.draft_id)}` });
  const accept = el("button", { type: "button", class: "btn primary", "data-act": "accept",
    "aria-describedby": why.id }, "Accept");
  const edit = el("button", { type: "button", class: "btn", "data-act": "edit" }, "Edit");
  const reject = el("button", { type: "button", class: "btn danger", "data-act": "reject" }, "Reject");
  const row = el("div", { class: "row actions" }, accept, edit, reject);
  const formBox = el("div", { class: "form-box" });
  accept.addEventListener("click", () => act(d, "accept", { overrides: notesFor(d.draft_id) }));
  edit.addEventListener("click", () => {
    row.hidden = true;
    why.hidden = true;
    formBox.append(editForm(d, holder, () => {
      clear(formBox);
      row.hidden = false;
      why.hidden = false;
    }));
    formBox.querySelector("input")?.focus();
  });
  reject.addEventListener("click", () => {
    row.hidden = true;
    why.hidden = true;
    formBox.append(rejectForm(d, () => {
      clear(formBox);
      row.hidden = false;
      why.hidden = false;
    }));
    formBox.querySelector("textarea")?.focus();
  });
  wrapBox.append(row, why, formBox);
  box.dataset.draft = d.draft_id;
  setTimeout(() => refreshActions(d), 0);
  return wrapBox;
}

function refreshActions(d) {
  const box = document.getElementById(`card-${cssId(d.draft_id)}`);
  const accept = box?.querySelector('[data-act="accept"]');
  const why = box?.querySelector(".why");
  if (!accept || !why) return;
  const problems = clientProblems(d);
  accept.disabled = problems.length > 0;
  why.textContent = problems.length ? problems.join(" ") : "Ready to accept.";
}

function rejectForm(d, done) {
  const id = `rej-${cssId(d.draft_id)}`;
  const reason = el("textarea", { id, rows: "3", required: true });
  const error = el("p", { class: "error-text", role: "alert" });
  const form = el("form", { class: "stack inline-form" },
    el("label", { for: id }, "Why reject this draft? (required)"), reason, error,
    el("div", { class: "row" }, el("button", { type: "submit", class: "btn danger" }, "Reject draft"),
      el("button", { type: "button", class: "btn", onclick: done }, "Cancel")));
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!reason.value.trim()) {
      error.textContent = "Write a reason.";
      reason.focus();
      return;
    }
    await act(d, "reject", { reason: reason.value }, error);
  });
  form.addEventListener("keydown", (event) => { if (event.key === "Escape") done(); });
  return form;
}

function statementRow(types, value = { type: "Results", text: "" }) {
  const type = el("select", { "aria-label": "Statement type" }, types.map((t) => el("option", { value: t }, t)));
  type.value = types.includes(value.type) ? value.type : types[0];
  const text = el("textarea", { rows: "3", "aria-label": "Statement text (copy it from the paper)" });
  text.value = value.text || "";
  const remove = el("button", { type: "button", class: "btn small" }, "Remove");
  const row = el("div", { class: "stmt-row" }, type, text, remove);
  remove.addEventListener("click", () => row.remove());
  return row;
}

function xrefRow(dbs, value = { db: "PDB", id: "" }) {
  const db = el("select", { "aria-label": "Database" }, dbs.map((t) => el("option", { value: t }, t)));
  db.value = dbs.includes(value.db) ? value.db : dbs[0];
  const ident = el("input", { type: "text", "aria-label": "Identifier", value: value.id || "" });
  const remove = el("button", { type: "button", class: "btn small" }, "Remove");
  const row = el("div", { class: "xref-row" }, db, ident, remove);
  remove.addEventListener("click", () => row.remove());
  return row;
}

function editForm(d, holder, done) {
  const r = d.region;
  const key = cssId(d.draft_id);
  const len = d.protein?.length;
  const start = el("input", { id: `s-${key}`, type: "number", min: "1", max: len || undefined, value: r.start, required: true });
  const end = el("input", { id: `e-${key}`, type: "number", min: "1", max: len || undefined, value: r.end, required: true });
  const preview = () => {
    const s = Number(start.value);
    const e = Number(end.value);
    if (Number.isInteger(s) && Number.isInteger(e) && s >= 1 && e >= s) {
      clear(holder).append(track({ length: len, regions: d.protein?.regions || [], draft: { start: s, end: e },
        pdb: pdbOf(d), draftLabel: "Edited region" }));
    }
  };
  start.addEventListener("input", preview);
  end.addEventListener("input", preview);
  const term = termPicker({ label: "Term (IDPO or GO)", ontology: "IDPO,GO",
    current: { term_id: r.term_id, term_name: r.term_name } });
  const eco = termPicker({ label: "Evidence (ECO)", ontology: "ECO",
    current: { term_id: r.ec_id, term_name: r.ec_name }, hint: "Try “NMR”, “circular dichroism”, “X-ray”." });
  const types = page.vocab.statement_types;
  const stmts = el("div", { class: "stack" }, (r.statement || []).map((s) => statementRow(types, s)));
  const addStmt = el("button", { type: "button", class: "btn small" }, "Add statement");
  addStmt.addEventListener("click", () => stmts.append(statementRow(types)));
  const dbs = page.vocab.xref_dbs;
  const xrefs = el("div", { class: "stack" }, (r.cross_refs || []).map((x) => xrefRow(dbs, x)));
  const addXref = el("button", { type: "button", class: "btn small" }, "Add cross reference");
  addXref.addEventListener("click", () => xrefs.append(xrefRow(dbs)));
  const fixes = d.unresolved.map((p, i) => {
    const id = `fix-${key}-${i}`;
    return el("div", { class: "check" }, el("input", { type: "checkbox", id, "data-problem": p }),
      el("label", { for: id }, `This edit fixes: ${p}`));
  });
  const noteId = `n-${key}`;
  const note = el("textarea", { id: noteId, rows: "2" });
  const error = el("p", { class: "error-text", role: "alert" });
  const form = el("form", { class: "stack inline-form edit-form" },
    el("h3", {}, "Edit this draft"),
    el("div", { class: "row" }, el("div", { class: "field" }, el("label", { for: start.id }, "Start"), start),
      el("div", { class: "field" }, el("label", { for: end.id }, "End"), end),
      len ? el("p", { class: "muted small" }, `Protein length ${len}`) : null),
    term.node, eco.node,
    el("fieldset", {}, el("legend", {}, "Statements (verbatim from the paper, or a Curator statement)"), stmts, addStmt),
    el("fieldset", {}, el("legend", {}, "Cross references"), xrefs, addXref),
    fixes.length ? el("fieldset", {}, el("legend", {}, "Blocking checks"), ...fixes,
      el("p", { class: "small muted" }, "Problems not fixed by this edit need an override note in the card.")) : null,
    el("label", { for: noteId }, "Note (optional)"), note, error,
    el("div", { class: "row" }, el("button", { type: "submit", class: "btn primary" }, "Save edit"),
      el("button", { type: "button", class: "btn", onclick: () => { done(); preview0(); } }, "Cancel")));
  const preview0 = () => clear(holder).append(track({ length: len, regions: d.protein?.regions || [], draft: r,
    pdb: pdbOf(d) }));
  form.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !event.defaultPrevented) {
      done();
      preview0();
    }
  });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    error.textContent = "";
    const changes = {};
    const s = Number(start.value);
    const e = Number(end.value);
    if (s !== r.start) changes.start = s;
    if (e !== r.end) changes.end = e;
    const t = term.value();
    if (t && t.term_id !== r.term_id) changes.term_id = t.term_id;
    const c = eco.value();
    if (c && c.term_id !== r.ec_id) changes.ec_id = c.term_id;
    const statement = [...stmts.querySelectorAll(".stmt-row")].map((row) => ({
      type: row.querySelector("select").value, text: row.querySelector("textarea").value.trim() }))
      .filter((s2) => s2.text);
    const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
    // Line breaks inside a quote are not a change.
    const flat = (list) => list.map((s2) => ({ type: s2.type, text: String(s2.text).split(/\s+/).join(" ").trim() }));
    const before = (r.statement || []).map((s2) => ({ type: s2.type, text: s2.text }));
    if (!same(flat(statement), flat(before))) changes.statement = statement;
    const cross = [...xrefs.querySelectorAll(".xref-row")].map((row) => ({
      db: row.querySelector("select").value, id: row.querySelector("input").value.trim() })).filter((x) => x.id);
    const xBefore = (r.cross_refs || []).map((x) => ({ db: x.db, id: x.id }));
    if (!same(cross, xBefore)) changes.cross_refs = cross;
    if (!Object.keys(changes).length) {
      error.textContent = "Nothing was changed.";
      return;
    }
    const resolves = [...form.querySelectorAll("input[data-problem]:checked")].map((x) => x.dataset.problem);
    await act(d, "edit", { changes, resolves, overrides: notesFor(d.draft_id), note: note.value }, error);
  });
  return form;
}

async function act(d, action, body, errorBox = null) {
  const path = { accept: "accept", edit: "edit", reject: "reject", reopen: "reopen" }[action];
  try {
    const fresh = await api(`/api/draft/${path}`, { method: "POST", body: { draft_id: d.draft_id, ...body } });
    replace(fresh);
    say({ accept: "Accepted.", edit: "Edit saved.", reject: "Rejected.", reopen: "Reopened." }[action], "ok");
  } catch (error) {
    if (errorBox) errorBox.textContent = error.message;
    sayError(error);
  }
}

function replace(fresh) {
  const drafts = page.paper.drafts;
  const i = drafts.findIndex((x) => x.draft_id === fresh.draft_id);
  if (i < 0) return;
  drafts[i] = fresh;
  const old = document.getElementById(`card-${cssId(fresh.draft_id)}`);
  const next = card(fresh);
  old.replaceWith(next);
  next.focus({ preventScroll: true });
  renderHead();
}

async function openQuote(d, i) {
  const s = d.statements[i];
  if (!page.viewer) return;
  const where = page.viewer.kind === "pdf" ? "PDF" : "saved text";
  const result = await page.viewer.locate(s.text);
  if (result.found) {
    const how = { case: " (letter case differs)", start: " (its start only)", end: " (its end only)" }[result.how] || "";
    viewerStatus(`Statement ${i + 1} shown in the ${where}${how}.`, "ok");
  } else {
    const other = page.paper.files.pdf && page.paper.files.text ? " Try the other view." : "";
    viewerStatus(`Statement ${i + 1} was not found in the ${where}.${other}`, "bad");
  }
  try {
    const fresh = await api("/api/draft/quote-opened",
      { method: "POST", body: { draft_id: d.draft_id, index: i, shown: result.found } });
    const current = page.paper.drafts.find((x) => x.draft_id === d.draft_id);
    if (current && !current.evidence_seen) {
      replace(fresh);
    } else if (current) {
      Object.assign(current, { opened: fresh.opened, evidence_seen: fresh.evidence_seen, history: fresh.history });
      const button = document.querySelectorAll(`#card-${cssId(d.draft_id)} .quote`)[i];
      button?.classList.add("opened");
    }
  } catch (error) {
    sayError(error);
  }
}

function renderCards() {
  const list = clear(document.getElementById("cards"));
  if (!page.paper.drafts.length) {
    list.append(el("p", { class: "muted" }, "No drafts for this paper."));
    return;
  }
  for (const d of page.paper.drafts) list.append(card(d));
}

async function main() {
  initPage();
  try {
    const [paper, meta] = await Promise.all([api(`/api/papers/${enc(RUN)}/${enc(PMID)}`), info()]);
    page.paper = paper;
    page.vocab = meta.vocab || page.vocab;
  } catch (error) {
    clear(document.getElementById("paper-head")).append(el("h1", {}, "Paper not found"),
      el("p", {}, error.message), el("p", {}, el("a", { href: "/queue" }, "Back to the queue")));
    return;
  }
  renderHead();
  renderCards();
  document.getElementById("viewer-toggle").addEventListener("click", () => {
    openViewer(page.viewer?.kind === "pdf" ? "text" : "pdf");
  });
  document.getElementById("viewer-jump").addEventListener("change", (event) => {
    if (event.target.value) page.viewer?.jump(event.target.value);
    event.target.value = "";
  });
  await openViewer(page.paper.files.pdf ? "pdf" : "text");
  if (!page.paper.curator) say("Add your name in Settings before you accept or reject anything.", "warn");
}

main();

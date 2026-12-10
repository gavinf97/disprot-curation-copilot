// Suggestions page (review-existing mode): each suggestion beside the DisProt region it is about.
// The app changes nothing in DisProt: the curator applies a suggestion in DisProt, then marks it here.

import { add, api, clear, day, el, initPage, link, links, say, sayError } from "./common.js";
import { track } from "./track.js";

const run = document.getElementById("run");
const stateSel = document.getElementById("state");
const list = document.getElementById("list");
const count = document.getElementById("count");
const STATE_LABEL = { open: "Open", applied_by_curator: "Applied in DisProt", dismissed: "Dismissed" };

function show(value) {
  if (value === null || value === undefined) return "none";
  if (typeof value !== "object") return String(value);
  if (Array.isArray(value)) return value.map(show).join("; ") || "none";
  if ("start" in value && "end" in value && Object.keys(value).length <= 3) return `${value.start}–${value.end}`;
  if ("db" in value && "id" in value) return `${value.db} ${value.id}`;
  if ("term_id" in value) return `${value.term_name || ""} (${value.term_id})`;
  return Object.entries(value).map(([k, v]) => `${k}: ${show(v)}`).join(", ");
}

function humanBlock(s) {
  const r = s.human_region;
  if (!r) {
    return el("div", { class: "side" }, el("h3", {}, "In DisProt now"),
      el("p", { class: "muted" }, s.target?.region_id ? `Region ${s.target.region_id} is not in the local snapshot.`
        : "No region yet (the suggestion is to add one)."));
  }
  return el("div", { class: "side" }, el("h3", {}, "In DisProt now"),
    el("p", {}, el("strong", {}, `${r.start}–${r.end}`), ` ${r.term_name || r.term_id}`),
    el("p", { class: "small muted" }, `${r.ec_name || ""} · ${r.reference_source || ""} ${r.reference_id || ""}`),
    el("p", { class: "small" }, link(links.disprot(r.disprot_id), r.region_id),
      ` · version ${r.version ?? "?"} · ${r.validated ? "validated" : "not validated"}${r.obsolete ? " · obsolete" : ""}`),
    (r.cross_refs || []).length ? el("p", { class: "small" }, `Cross refs: ${show(r.cross_refs)}`) : null,
    (r.statement || []).length ? el("details", {}, el("summary", {}, `Statements (${r.statement.length})`),
      el("ul", { class: "plain small" }, r.statement.map((st) => el("li", {}, el("span", { class: "stype" }, st.type),
        " ", st.text))))
      : el("p", { class: "small warn-text" }, "No statement."),
    s.region_changed === true ? el("p", { class: "warn-text small" },
      "This region changed in DisProt after the suggestion was made. Check it is still relevant.")
      : s.region_changed === null ? el("p", { class: "small muted" },
        "Whether this region changed since the suggestion cannot be checked here: it was made on another snapshot.")
        : null);
}

function suggestionBlock(s) {
  const evidence = s.evidence || [];
  return el("div", { class: "side" }, el("h3", {}, "Suggested"),
    s.field ? el("p", { class: "small muted" }, `Field: ${s.field}`) : null,
    s.current !== undefined && s.current !== null ? el("p", {}, "Now: ", el("span", { class: "mono" }, show(s.current))) : null,
    s.proposed !== undefined && s.proposed !== null ? el("p", {}, "Proposed: ",
      el("strong", { class: "mono" }, show(s.proposed))) : null,
    el("p", {}, s.rationale || ""),
    evidence.length ? el("ol", { class: "statements" }, evidence.map((e) => el("li", {},
      el("blockquote", {}, e.text), el("span", { class: `qflag ${e.found ? "ok" : "bad"}` },
        e.found ? "found in the paper" : "not found in the paper")))) : null,
    s.paper_link ? el("p", {}, el("a", { href: s.paper_link }, "Open the paper and its drafts")) : null);
}

function decisionBlock(s, box) {
  const d = s.decision;
  if (d.state !== "open") {
    const reopen = el("button", { type: "button", class: "btn small" }, "Reopen");
    reopen.addEventListener("click", () => decide(s, { action: "reopen" }, box));
    return el("div", { class: "actions-box" }, el("p", { class: "decision" },
      `${STATE_LABEL[d.state]}${d.by ? ` by ${d.by}` : ""}${d.at ? ` on ${day(d.at)}` : ""}`,
      d.note ? el("span", { class: "muted" }, ` · “${d.note}”`) : null), reopen);
  }
  const noteId = `note-${s.suggestion_id.replace(/[^A-Za-z0-9_-]/g, "_")}`;
  const note = el("textarea", { id: noteId, rows: "2" });
  const applied = el("button", { type: "button", class: "btn primary" }, "Applied in DisProt");
  const dismiss = el("button", { type: "button", class: "btn" }, "Dismiss");
  applied.addEventListener("click", () => decide(s, { action: "applied", note: note.value }, box));
  dismiss.addEventListener("click", () => {
    if (!note.value.trim()) {
      say("Write a note saying why you dismiss it.", "warn");
      note.focus();
      return;
    }
    decide(s, { action: "dismissed", note: note.value }, box);
  });
  return el("div", { class: "actions-box" }, el("label", { for: noteId }, "Note (required to dismiss)"), note,
    el("div", { class: "row" }, applied, dismiss),
    el("p", { class: "small muted" }, "“Applied in DisProt” only records that you made the change yourself in DisProt."));
}

function card(s) {
  const box = el("article", { class: "card sugg", tabindex: "-1" });
  fill(box, s);
  return box;
}

function fill(box, s) {
  clear(box);
  const target = s.target || {};
  const protein = s.protein;
  box.append(el("header", { class: "card-head" },
    el("span", { class: `novelty nov-${s.kind}` }, s.kind.replaceAll("_", " ")),
    el("h2", {}, link(links.uniprot(target.acc), target.acc), " ",
      el("span", { class: "pname" }, protein?.name || ""),
      s.pmid ? el("span", { class: "muted small" }, " · ", link(links.pubmed(s.pmid), `PMID ${s.pmid}`)) : null),
    el("span", { class: `pill sev sev-${s.severity}` }, s.severity),
    el("span", { class: `pill st-${s.decision.state}` }, STATE_LABEL[s.decision.state] || s.decision.state)));
  const proposed = s.proposed && Number.isInteger(s.proposed.start) ? s.proposed : null;
  if (protein && (s.human_region || proposed)) {
    box.append(el("div", { class: "track-box" }, track({ length: protein.length,
      regions: s.human_region ? [{ ...s.human_region, region_id: `${s.human_region.region_id} (now)` }] : [],
      draft: proposed, draftLabel: "Proposed" })));
  }
  add(box, el("div", { class: "two" }, humanBlock(s), suggestionBlock(s)), decisionBlock(s, box));
}

async function decide(s, body, box) {
  try {
    const fresh = await api("/api/suggestion/decide", { method: "POST",
      body: { suggestion_id: s.suggestion_id, ...body } });
    fill(box, fresh);
    box.focus({ preventScroll: true });
    say("Saved. Nothing was changed in DisProt.", "ok");
  } catch (error) {
    sayError(error);
  }
}

async function load() {
  const params = new URLSearchParams({ run: run.value, state: stateSel.value });
  try {
    const data = await api(`/api/suggestions?${params}`);
    const known = new Set([...run.options].map((o) => o.value));
    for (const r of data.runs) if (!known.has(r)) run.append(el("option", { value: r }, r));
    clear(list);
    for (const s of data.suggestions) list.append(card(s));
    if (!data.suggestions.length) {
      list.append(el("p", { class: "muted" }, data.runs.length ? "No suggestion matches."
        : "No suggestions yet. They come from review-existing runs, in data/audit/<run>/suggestions.jsonl."));
    }
    count.textContent = `${data.suggestions.length} suggestion${data.suggestions.length === 1 ? "" : "s"}.`;
  } catch (error) {
    sayError(error);
  }
}

initPage();
run.addEventListener("change", load);
stateSel.addEventListener("change", load);
load();

// Queue page: papers by stage, from the triage queue and from the agent runs on this computer.

import { api, clear, el, initPage, link, links, sayError } from "./common.js";

const form = document.getElementById("filters");
const q = document.getElementById("q");
const stage = document.getElementById("stage");
const draftsOnly = document.getElementById("drafts-only");
const chips = document.getElementById("stages");
const rows = document.getElementById("rows");
const count = document.getElementById("count");

function score(row) {
  if (row.distriage_score === undefined || row.distriage_score === null) return "";
  const text = Number(row.distriage_score).toFixed(2);
  return row.score_valid === false ? el("span", { class: "flag", title: "From DisTriage weeks whose scores are not valid" },
    `${text} ⚠`) : text;
}

function runCell(row) {
  if (!row.runs.length) return el("span", { class: "muted" }, "none");
  return el("ul", { class: "plain" }, row.runs.map((r) => {
    const decided = r.accepted + r.edited + r.rejected;
    return el("li", {}, el("a", { href: `/paper/${encodeURIComponent(r.run_id)}/${encodeURIComponent(r.pmid)}` },
      `${r.run_id}: ${decided}/${r.drafts} reviewed`), r.demo ? el("span", { class: "badge demo" }, "demo") : null,
    el("span", { class: "muted small" }, ` ${r.accepted + r.edited} kept, ${r.rejected} rejected`));
  }));
}

function renderStages(stages, current) {
  clear(chips);
  const total = Object.values(stages).reduce((a, b) => a + b, 0);
  const all = [["", `All ${total}`], ...Object.entries(stages).map(([name, n]) => [name, `${name} ${n}`])];
  for (const [value, label] of all) {
    const button = el("button", { type: "button", class: "chip", "aria-pressed": String(value === current) }, label);
    button.addEventListener("click", () => {
      stage.value = value;
      load();
    });
    chips.append(button);
  }
  const known = new Set([...stage.options].map((o) => o.value));
  for (const name of Object.keys(stages)) if (!known.has(name)) stage.append(el("option", { value: name }, name));
}

async function load() {
  const params = new URLSearchParams({ q: q.value.trim(), stage: stage.value, drafts_only: draftsOnly.checked });
  history.replaceState(null, "", `?${params}`);
  try {
    const data = await api(`/api/queue?${params}`);
    renderStages(data.stages, stage.value);
    clear(rows);
    for (const row of data.papers) {
      rows.append(el("tr", {},
        el("td", {}, link(links.pubmed(row.pmid), row.pmid)),
        el("td", {}, el("span", { class: "title" }, row.title || ""),
          el("span", { class: "muted small" }, [row.journal, row.year].filter(Boolean).length
            ? ` ${[row.journal, row.year].filter(Boolean).join(" ")}` : "")),
        el("td", {}, row.stage || ""),
        el("td", { class: "num" }, score(row)),
        el("td", {}, row.llm_label || ""),
        el("td", {}, runCell(row))));
    }
    if (!data.papers.length) {
      rows.append(el("tr", {}, el("td", { colspan: "6", class: "muted" },
        data.queue ? "No paper matches." : "No paper matches. No triage queue was found, so only agent runs are listed.")));
    }
    count.textContent = `${data.papers.length} shown of ${data.total}.`
      + (data.queue ? "" : " The triage queue (data/queue/queue.sqlite) is not there yet.");
  } catch (error) {
    sayError(error);
  }
}

function start() {
  initPage();
  const given = new URLSearchParams(location.search);
  q.value = given.get("q") || "";
  draftsOnly.checked = given.get("drafts_only") === "true";
  if (given.get("stage")) stage.append(el("option", { value: given.get("stage") }, given.get("stage")));
  stage.value = given.get("stage") || "";
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    load();
  });
  stage.addEventListener("change", load);
  draftsOnly.addEventListener("change", load);
  load();
}

start();

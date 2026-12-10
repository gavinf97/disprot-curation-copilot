// Shared helpers for every page: API calls, building elements, the header and the export dialog.
// Text from papers and drafts is always set with textContent, never as HTML.

export async function api(path, { method = "GET", body } = {}) {
  const options = { method, headers: { accept: "application/json" } };
  if (body !== undefined) {
    options.headers["content-type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  let data = null;
  try {
    data = await response.json();
  } catch {
    data = null;
  }
  if (!response.ok) {
    const error = new Error((data && data.detail) || `The request failed (${response.status}).`);
    error.status = response.status;
    error.data = data || {};
    throw error;
  }
  return data;
}

// el("button", { class: "btn", onclick: fn, "aria-label": "x" }, "text", childNode)
export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key === "dataset") Object.assign(node.dataset, value);
    else if (key.startsWith("on") && typeof value === "function") node.addEventListener(key.slice(2), value);
    else if (value === true) node.setAttribute(key, "");
    else node.setAttribute(key, String(value));
  }
  for (const child of children.flat()) {
    if (child === undefined || child === null || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

export function clear(node) {
  while (node.firstChild) node.firstChild.remove();
  return node;
}

// node.append without the nulls (a block that has nothing to show returns null).
export function add(node, ...children) {
  node.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

let statusTimer = null;
export function say(message, kind = "info") {
  const box = document.getElementById("status");
  if (!box) return;
  box.textContent = message;
  box.className = `toast ${kind}`;
  box.hidden = false;
  clearTimeout(statusTimer);
  statusTimer = setTimeout(() => { box.hidden = true; }, kind === "error" ? 9000 : 4000);
}

export function sayError(error) {
  say(error.message || String(error), "error");
}

export function day(iso) {
  return iso ? String(iso).slice(0, 10) : "";
}

export function when(iso) {
  return iso ? String(iso).replace("T", " ").slice(0, 16) : "";
}

export function link(href, text, external = true) {
  return el("a", external ? { href, target: "_blank", rel: "noopener noreferrer" } : { href }, text);
}

export const links = {
  pubmed: (pmid) => `https://pubmed.ncbi.nlm.nih.gov/${encodeURIComponent(pmid)}/`,
  europepmc: (pmid) => `https://europepmc.org/article/MED/${encodeURIComponent(pmid)}`,
  doi: (doi) => `https://doi.org/${encodeURI(doi)}`,
  uniprot: (acc) => `https://www.uniprot.org/uniprotkb/${encodeURIComponent(acc)}/entry`,
  disprot: (id) => `https://disprot.org/${encodeURIComponent(id)}`,
  pdb: (id) => `https://www.ebi.ac.uk/pdbe/entry/pdb/${encodeURIComponent(String(id).toLowerCase())}`,
};

let infoPromise = null;
export function info() {
  infoPromise = infoPromise || api("/api/info");
  return infoPromise;
}

export function badge(text, kind = "") {
  return el("span", { class: `badge ${kind}`.trim() }, text);
}

// Header: current page, who is reviewing, and the export dialog.
export async function initPage() {
  const here = document.body.dataset.page;
  for (const a of document.querySelectorAll("nav.pages a")) {
    if (a.dataset.page === here) a.setAttribute("aria-current", "page");
  }
  document.getElementById("export-open")?.addEventListener("click", openExport);
  try {
    const data = await info();
    showCurator(data.curator);
  } catch (error) {
    sayError(error);
  }
}

export function showCurator(curator) {
  const who = document.getElementById("who");
  if (!who) return;
  clear(who);
  if (curator && curator.name) {
    who.append("Reviewing as ", el("strong", {}, curator.name));
  } else {
    who.append(el("a", { href: "/settings" }, "Add your name"), " to sign decisions");
  }
}

// ── Export dialog ────────────────────────────────────────────────────────────────────────────

async function openExport() {
  let dialog = document.getElementById("export-dialog");
  if (!dialog) {
    dialog = buildExportDialog();
    document.body.append(dialog);
  }
  const select = dialog.querySelector("select");
  clear(select).append(el("option", { value: "" }, "All runs"));
  try {
    const data = await info();
    for (const run of data.runs || []) select.append(el("option", { value: run }, run));
  } catch (error) {
    sayError(error);
  }
  clear(dialog.querySelector(".result"));
  await listExports(dialog);
  dialog.showModal();
}

function buildExportDialog() {
  const result = el("div", { class: "result", role: "status", "aria-live": "polite" });
  const earlier = el("div", { class: "earlier" });
  const run = el("select", { id: "export-run" });
  const write = el("button", { type: "submit", class: "btn primary" }, "Write export files");
  const form = el("form", { method: "dialog", class: "stack" },
    el("p", {}, "Writes the accepted and edited drafts to files in data/exports/. ",
      el("strong", {}, "Nothing is sent to DisProt"), ": give the folder to the DisProt team."),
    el("p", { class: "muted" }, "Drafts with an unresolved blocking check are left out and listed."),
    el("label", { for: "export-run" }, "Run"), run,
    el("div", { class: "row" }, write,
      el("button", { type: "button", class: "btn", onclick: () => form.closest("dialog").close() }, "Close")));
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    write.disabled = true;
    clear(result).append(el("p", {}, "Writing…"));
    try {
      const done = await api("/api/export", { method: "POST", body: { run: run.value } });
      showExport(result, done);
      await listExports(form.closest("dialog"));
    } catch (error) {
      clear(result).append(el("p", { class: "error-text" }, error.message));
      showRefused(result, error.data?.refused);
    } finally {
      write.disabled = false;
    }
  });
  return el("dialog", { id: "export-dialog", "aria-labelledby": "export-title" },
    el("h2", { id: "export-title" }, "Export for DisProt"), form, result,
    el("h3", {}, "Earlier exports"), earlier);
}

function fileLinks(stamp) {
  return el("ul", { class: "plain" }, ["external_submissions.jsonl", "annotations.tsv", "manifest.json"].map(
    (name) => el("li", {}, el("a", { href: `/api/exports/${stamp}/${name}`, download: `${stamp}-${name}` }, name))));
}

function showExport(box, done) {
  const c = done.counts || {};
  clear(box).append(
    el("p", { class: "ok-text" }, `Wrote ${c.exported} region(s): ${c.accepted} accepted, ${c.edited} edited.`),
    el("p", { class: "muted" }, `Folder: ${done.folder}`),
    fileLinks(done.stamp));
  showRefused(box, done.refused);
}

function showRefused(box, refused) {
  if (!refused || !refused.length) return;
  box.append(el("p", { class: "warn-text" }, `${refused.length} draft(s) left out:`),
    el("ul", {}, refused.map((r) => el("li", {}, `${r.draft_id}: ${r.reasons.join("; ")}`))));
}

async function listExports(dialog) {
  const box = dialog.querySelector(".earlier");
  clear(box);
  try {
    const data = await api("/api/exports");
    if (!data.exports.length) {
      box.append(el("p", { class: "muted" }, "None yet."));
      return;
    }
    for (const item of data.exports.slice(0, 8)) {
      const c = item.counts || {};
      box.append(el("details", {}, el("summary", {}, `${when(item.created_at)} · ${c.exported ?? "?"} region(s)`
        + (item.run ? ` · run ${item.run}` : "")), fileLinks(item.stamp)));
    }
  } catch (error) {
    box.append(el("p", { class: "error-text" }, error.message));
  }
}

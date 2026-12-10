// Settings page: who is reviewing, and what the app is reading.

import { api, clear, el, info, initPage, say, sayError, showCurator, when } from "./common.js";

const form = document.getElementById("curator-form");
const error = document.getElementById("curator-error");

function row(term, value) {
  return [el("dt", {}, term), el("dd", {}, value)];
}

async function start() {
  initPage();
  try {
    const data = await info();
    const c = data.curator || {};
    form.elements.name.value = c.name || "";
    form.elements.orcid.value = c.orcid || "";
    form.elements.curator_id.value = c.curator_id || "";
    const snap = data.snapshot;
    const about = clear(document.getElementById("about"));
    about.append(
      ...row("Version", data.version),
      ...row("Data folder", data.data_dir),
      ...row("DisProt snapshot", snap ? `${snap.kind} (${snap.file}), built ${when(snap.built_at)}`
        : "none found: existing regions and term search are off"),
      ...row("Triage queue", data.queue ? "found" : "not found (data/queue/queue.sqlite)"),
      ...row("Wider GO search", data.go_search ? "on (data/ontologies/go-basic.obo)" : "off (GO terms DisProt already uses only)"),
      ...row("Runs", data.runs.length ? `${data.runs.join(", ")} (${data.papers} papers)` : "none yet"),
    );
  } catch (err) {
    sayError(err);
  }
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    error.textContent = "";
    const body = Object.fromEntries(new FormData(form));
    try {
      const saved = await api("/api/curator", { method: "PUT", body });
      showCurator(saved.curator);
      say("Saved.", "ok");
    } catch (err) {
      error.textContent = err.message;
      sayError(err);
    }
  });
}

start();

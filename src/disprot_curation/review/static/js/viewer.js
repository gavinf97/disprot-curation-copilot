// The paper viewer: the PDF (PDF.js, with a text layer) when there is one, else the saved text with
// its section and page marks shown as headings. locate(quote) scrolls to the passage and marks it.
// Matching folds both sides (fold.js), so line breaks, ligatures and hyphenation do not matter.

import { clear, el } from "./common.js";
import { findFolded, foldMap } from "./fold.js";

const PDFJS = "/static/vendor/pdfjs/";
const SECTION = /^---\s*Section:\s*(.*?)\s*---\s*$/;
const PAGE = /^---\s*Page\s+(\d+)\s*---\s*$/;

// The text that can be searched, in pieces that each belong to one element on screen.
class Index {
  constructor() {
    this.text = "";
    this.segments = [];
  }

  add(str, ref) {
    this.segments.push({ start: this.text.length, len: str.length, ref });
    this.text += str;
  }

  sep(str = "\n") {
    this.text += str;
  }

  build() {
    this.folded = foldMap(this.text);
  }

  find(quote) {
    const hit = findFolded(this.folded, quote);
    if (!hit) return null;
    const s = this.folded.index[hit.start];
    const e = this.folded.index[hit.end - 1] + 1;
    const parts = this.segments.filter((g) => g.start < e && g.start + g.len > s)
      .map((g) => ({ ref: g.ref, a: Math.max(s, g.start) - g.start, b: Math.min(e, g.start + g.len) - g.start }));
    return { parts, how: hit.how };
  }
}

function wrap(span, a, b) {
  if (!span) return null;
  span.normalize();
  const node = span.firstChild;
  if (!node || node.nodeType !== Node.TEXT_NODE) return null;
  const from = Math.max(0, Math.min(a, node.length));
  const to = Math.max(from, Math.min(b, node.length));
  if (to <= from) return null;
  const range = document.createRange();
  range.setStart(node, from);
  range.setEnd(node, to);
  const mark = document.createElement("mark");
  mark.className = "hit";
  range.surroundContents(mark);
  return mark;
}

function clearMarks(root) {
  for (const mark of root.querySelectorAll("mark.hit")) {
    const parent = mark.parentNode;
    mark.replaceWith(...mark.childNodes);
    parent.normalize();
  }
}

function scrollTo(container, node) {
  const box = container.getBoundingClientRect();
  const at = node.getBoundingClientRect();
  container.scrollTop += at.top - box.top - box.height / 3;
}

// ── Saved text ──────────────────────────────────────────────────────────────────────────────

async function textViewer(container, url) {
  const response = await fetch(url);
  if (!response.ok) throw new Error("The paper text could not be loaded.");
  const raw = await response.text();
  const index = new Index();
  const body = el("div", { class: "paper-text" });
  const marks = [];
  let para = null;
  for (const line of raw.split(/\r?\n/)) {
    const t = line.trim();
    const section = SECTION.exec(t);
    const page = PAGE.exec(t);
    if (section || page) {
      para = null;
      const id = `mark-${marks.length}`;
      const label = section ? section[1] : `Page ${page[1]}`;
      body.append(section ? el("h3", { class: "sec", id, tabindex: "-1" }, label)
        : el("div", { class: "page-mark", id, tabindex: "-1" }, label));
      marks.push({ id, label });
      index.sep("\n");
      continue;
    }
    if (!t) {
      para = null;
      index.sep("\n");
      continue;
    }
    if (!para) {
      para = el("p");
      body.append(para);
    } else {
      para.append(" ");
    }
    const span = el("span", { class: "ln" }, line);
    para.append(span);
    index.add(line, span);
    index.sep("\n");
  }
  clear(container).append(body);
  index.build();
  return {
    kind: "text",
    marks,
    jump(id) {
      const target = document.getElementById(id);
      if (target) {
        scrollTo(container, target);
        target.focus({ preventScroll: true });
      }
    },
    async locate(quote) {
      clearMarks(container);
      const hit = index.find(quote);
      if (!hit) return { found: false };
      let first = null;
      for (const part of hit.parts) first = wrap(part.ref, part.a, part.b) || first;
      first = container.querySelector("mark.hit") || first;
      if (first) scrollTo(container, first);
      return { found: Boolean(first), how: hit.how };
    },
  };
}

// ── PDF ─────────────────────────────────────────────────────────────────────────────────────

async function pdfViewer(container, url, progress) {
  const pdfjs = await import(`${PDFJS}pdf.min.mjs`);
  pdfjs.GlobalWorkerOptions.workerSrc = `${PDFJS}pdf.worker.min.mjs`;
  const doc = await pdfjs.getDocument({
    url, wasmUrl: `${PDFJS}wasm/`, standardFontDataUrl: `${PDFJS}standard_fonts/`, iccUrl: `${PDFJS}iccs/`,
    enableXfa: false,
  }).promise;
  clear(container);
  const index = new Index();
  const pages = [];
  const marks = [];
  const width = Math.max(320, container.clientWidth - 32);
  for (let p = 1; p <= doc.numPages; p++) {
    progress?.(`Loading page ${p} of ${doc.numPages}…`);
    const page = await doc.getPage(p);
    const scale = Math.max(0.5, Math.min(2.5, width / page.getViewport({ scale: 1 }).width));
    const viewport = page.getViewport({ scale });
    const id = `page-${p}`;
    const box = el("div", { class: "pdf-page", id, "data-page": String(p), role: "region", "aria-label": `Page ${p}`,
      tabindex: "-1" });
    box.style.width = `${Math.floor(viewport.width)}px`;
    box.style.height = `${Math.floor(viewport.height)}px`;
    box.style.setProperty("--scale-factor", String(scale));
    container.append(box);
    const content = await page.getTextContent();
    let k = 0;
    for (const item of content.items) {
      if (typeof item.str !== "string") continue;
      index.add(item.str, { page: p, item: k++ });
      if (item.hasEOL) index.sep("\n");
    }
    index.sep("\n");
    pages.push({ page, viewport, box, content, rendering: null, textDivs: [] });
    marks.push({ id, label: `Page ${p}` });
  }
  index.build();
  progress?.("");

  const render = (entry) => {
    entry.rendering = entry.rendering || (async () => {
      const ratio = window.devicePixelRatio || 1;
      const canvas = el("canvas", { "aria-hidden": "true" });
      canvas.width = Math.floor(entry.viewport.width * ratio);
      canvas.height = Math.floor(entry.viewport.height * ratio);
      canvas.style.width = `${Math.floor(entry.viewport.width)}px`;
      canvas.style.height = `${Math.floor(entry.viewport.height)}px`;
      entry.box.append(canvas);
      await entry.page.render({ canvas, viewport: entry.viewport,
        transform: ratio === 1 ? undefined : [ratio, 0, 0, ratio, 0, 0] }).promise;
      const layer = el("div", { class: "textLayer" });
      entry.box.append(layer);
      const textLayer = new pdfjs.TextLayer({ textContentSource: entry.content, container: layer,
        viewport: entry.viewport });
      await textLayer.render();
      entry.textDivs = textLayer.textDivs;
    })();
    return entry.rendering;
  };
  const watcher = new IntersectionObserver((seen) => {
    for (const s of seen) if (s.isIntersecting) render(pages[Number(s.target.dataset.page) - 1]);
  }, { root: container, rootMargin: "600px 0px" });
  for (const entry of pages) watcher.observe(entry.box);

  return {
    kind: "pdf",
    marks,
    jump(id) {
      const target = document.getElementById(id);
      if (target) {
        scrollTo(container, target);
        target.focus({ preventScroll: true });
      }
    },
    async locate(quote) {
      clearMarks(container);
      const hit = index.find(quote);
      if (!hit) return { found: false };
      const wanted = [...new Set(hit.parts.map((part) => part.ref.page))];
      await Promise.all(wanted.map((p) => render(pages[p - 1])));
      for (const part of hit.parts) wrap(pages[part.ref.page - 1].textDivs[part.ref.item], part.a, part.b);
      const first = container.querySelector("mark.hit");
      if (first) scrollTo(container, first);
      else scrollTo(container, pages[wanted[0] - 1].box);
      return { found: true, how: hit.how, page: wanted[0] };
    },
  };
}

// Builds the viewer in `container`. Falls back to the text when the PDF cannot be shown.
export async function createViewer(container, { textUrl, pdfUrl, prefer, progress }) {
  clear(container).append(el("p", { class: "muted pad" }, "Loading the paper…"));
  if (pdfUrl && prefer !== "text") {
    try {
      return await pdfViewer(container, pdfUrl, progress);
    } catch (error) {
      progress?.("");
      if (!textUrl) {
        clear(container).append(el("p", { class: "error-text pad" }, `The PDF could not be shown: ${error.message}`));
        return { kind: "none", marks: [], jump() {}, async locate() { return { found: false }; } };
      }
    }
  }
  if (textUrl) return textViewer(container, textUrl);
  clear(container).append(el("p", { class: "muted pad" }, "No text or PDF was saved for this paper."));
  return { kind: "none", marks: [], jump() {}, async locate() { return { found: false }; } };
}

// A small SVG sequence track: the protein, DisProt's regions in grey (term on hover), the drafted
// region in colour, and PDB residues without coordinates (hatched) when the coordinate check has them.

const NS = "http://www.w3.org/2000/svg";
const WIDTH = 600;
const PAD = 8;
const LANE = 9;
const GAP = 3;
const MAX_LANES = 3;
let patternId = 0;

function svg(tag, attrs = {}, ...children) {
  const node = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) if (v !== undefined && v !== null) node.setAttribute(k, String(v));
  node.append(...children);
  return node;
}

function title(text) {
  return svg("title", {}, document.createTextNode(text));
}

// Lanes so that overlapping regions do not hide each other (greedy, by start).
function lanes(regions) {
  const ends = [];
  return [...regions].sort((a, b) => a.start - b.start).map((r) => {
    let lane = ends.findIndex((end) => end < r.start);
    if (lane < 0) lane = ends.length < MAX_LANES ? ends.length : MAX_LANES - 1;
    ends[lane] = Math.max(ends[lane] ?? 0, r.end);
    return { ...r, lane };
  });
}

// PDB segments from checks.coordinates.pdb, in whatever shape the check wrote them.
export function pdbSegments(pdb) {
  if (!pdb || typeof pdb !== "object") return [];
  const list = pdb.unobserved || pdb.unobserved_segments || pdb.missing || pdb.missing_segments || pdb.segments || [];
  const label = [pdb.pdb_id || pdb.id, pdb.chain].filter(Boolean).join(" chain ");
  return (Array.isArray(list) ? list : []).map((s) => {
    const start = Array.isArray(s) ? s[0] : s?.start;
    const end = Array.isArray(s) ? s[1] : s?.end;
    return Number.isInteger(start) && Number.isInteger(end) ? { start, end, label } : null;
  }).filter(Boolean);
}

export function track({ length, regions = [], draft = null, pdb = [], draftLabel = "This draft" }) {
  const known = Number.isInteger(length) && length > 0;
  const total = known ? length : Math.max(draft?.end || 1, ...regions.map((r) => r.end), 1);
  const placed = lanes(regions);
  const nLanes = placed.length ? Math.max(...placed.map((r) => r.lane)) + 1 : 0;
  const x = (pos) => PAD + ((Math.min(Math.max(pos, 1), total + 1) - 1) / total) * (WIDTH - 2 * PAD);
  const width = (s, e) => Math.max(2, x(e + 1) - x(s));
  let y = 4;
  const id = `hatch-${++patternId}`;
  const parts = [svg("defs", {}, svg("pattern", { id, width: 4, height: 4, patternUnits: "userSpaceOnUse",
    patternTransform: "rotate(45)" }, svg("rect", { width: 2, height: 4, class: "t-hatch" })))];

  for (const r of placed) {
    const what = [r.term_name, r.ec_name].filter(Boolean).join(" · ");
    parts.push(svg("rect", { x: x(r.start), y: y + r.lane * (LANE - 2), width: width(r.start, r.end), height: LANE - 3,
      rx: 1, class: "t-region" }, title(`${r.region_id || "DisProt"} ${r.start}–${r.end}: ${what}`)));
  }
  y += nLanes ? nLanes * (LANE - 2) + GAP : 0;
  parts.push(svg("rect", { x: PAD, y: y + 3, width: WIDTH - 2 * PAD, height: 3, class: "t-axis" },
    title(known ? `Protein, ${length} residues` : "Protein (length unknown)")));
  y += 9 + GAP;
  if (draft && Number.isInteger(draft.start) && Number.isInteger(draft.end)) {
    parts.push(svg("rect", { x: x(draft.start), y, width: width(draft.start, draft.end), height: LANE, rx: 2,
      class: "t-draft" }, title(`${draftLabel}: ${draft.start}–${draft.end}`)));
    y += LANE + GAP;
  }
  if (pdb.length) {
    for (const s of pdb) {
      parts.push(svg("rect", { x: x(s.start), y, width: width(s.start, s.end), height: LANE - 2,
        fill: `url(#${id})`, class: "t-pdb" }, title(`No coordinates in PDB ${s.label}: ${s.start}–${s.end}`)));
    }
    y += LANE + GAP;
  }
  const ticks = known ? [1, length] : [];
  y += 2;
  for (const t of ticks) {
    parts.push(svg("text", { x: t === 1 ? PAD : WIDTH - PAD, y: y + 8, class: "t-tick",
      "text-anchor": t === 1 ? "start" : "end" }, document.createTextNode(String(t))));
  }
  if (draft && Number.isInteger(draft.start)) {
    const mid = x((draft.start + draft.end) / 2);
    const label = `${draft.start}–${draft.end}`;
    parts.push(svg("text", { x: Math.min(Math.max(mid, PAD + 40), WIDTH - PAD - 40), y: y + 8, class: "t-tick t-strong",
      "text-anchor": "middle" }, document.createTextNode(label)));
  }
  y += 12;
  const summary = `${draft ? `Residues ${draft.start} to ${draft.end}` : "Region"}${known ? ` of ${length}` : ""}. `
    + `${regions.length} DisProt region${regions.length === 1 ? "" : "s"} on this protein`
    + `${pdb.length ? `, ${pdb.length} PDB segment(s) without coordinates` : ""}.`;
  return svg("svg", { viewBox: `0 0 ${WIDTH} ${y}`, class: "track", role: "img", "aria-label": summary }, ...parts);
}

"""A demo run, so the review app can be shown without any model run.

    python -m disprot_curation.review.demo

Takes two or three papers from the PUBLIC DisProt release (data/snapshot/public.sqlite) and writes
data/runs/demo/<pmid>/ for each:

- drafts.jsonl: the paper's public DisProt regions as drafts. One has its boundaries moved by a
  few residues on purpose, so its card shows a conflict, a warning and a blocking check;
- main.txt: the statements DisProt curators quoted from the paper, under section headings. It is
  NOT the paper's text, and says so at the top;
- paper.json and run.json, both marked "demo": true.

It also writes data/audit/demo/suggestions.jsonl with a few suggestions on the same regions, for the
Suggestions page. Everything is labelled DEMO. Running it again rebuilds the same files; decisions
already in the review log stay (the log is append-only), so use a fresh data folder
(DISPROT_CURATION_DATA) for a clean demonstration.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import shutil
import sys
from pathlib import Path

from disprot_curation import config
from disprot_curation.audit.compare import region_sha256
from disprot_curation.snapshot.reader import Snapshot

RUN_ID = "demo"
# Papers with three or four public regions, all with quoted statements. Others are used when
# a release lacks these.
PREFERRED = ("21998307", "16307916", "32936831")
SECTION_ORDER = ("Title", "Abstract", "Introduction", "Results", "Figure", "Table", "Discussion", "Conclusion",
                 "Methods", "Supplementary material", "Article")
NOTICE = ("DEMO DATA. This is not the text of the paper. It is made of the statements DisProt curators "
          "quoted from PMID {pmid} in the public DisProt release, so the review app can be shown "
          "without running a model.")


def _usable(region: dict) -> bool:
    return (":" in str(region.get("term_id") or "") and str(region.get("ec_id") or "").startswith("ECO:")
            and any(s.get("type") != "Curator statement" and (s.get("text") or "").strip()
                    for s in region.get("statement") or []))


def _paper_ok(snap: Snapshot, pmid: str) -> bool:
    regions = snap.regions_for_reference("pmid", pmid)
    if not 2 <= len(regions) <= 6 or not all(_usable(r) for r in regions):
        return False
    return all((snap.protein(r["acc"]) or {}).get("length") for r in regions)


def pick_papers(snap: Snapshot, n: int = 3) -> list[str]:
    chosen = [p for p in PREFERRED if _paper_ok(snap, p)]
    if len(chosen) < n:
        rows = snap.conn.execute(
            "SELECT reference_id FROM regions WHERE obsolete = 0 AND reference_source = 'pmid' "
            "GROUP BY reference_id HAVING COUNT(*) BETWEEN 2 AND 6 AND SUM(has_statement) = COUNT(*) "
            "ORDER BY reference_id")
        for (pmid,) in rows:
            if len(chosen) >= n:
                break
            if pmid not in chosen and _paper_ok(snap, pmid):
                chosen.append(pmid)
    return chosen[:n]


def parse_reference(reference_html: str | None) -> dict:
    """Title, authors, journal and year from DisProt's reference_html ("Title. <i> A, B. </i> J, 2005")."""
    text = reference_html or ""
    match = re.match(r"(?s)\s*(?P<title>.*?)\s*<i>(?P<authors>.*?)</i>\s*(?P<tail>.*)$", text)
    if not match:
        return {"title": html.unescape(re.sub(r"<[^>]+>", "", text)).strip() or None}
    tail = html.unescape(match.group("tail")).strip()
    year = re.search(r"(\d{4})\s*$", tail)
    return {
        "title": html.unescape(match.group("title")).strip() or None,
        "authors": html.unescape(match.group("authors")).strip().rstrip(".") or None,
        "journal": tail[:year.start()].strip(" ,") if year else tail or None,
        "year": int(year.group(1)) if year else None,
    }


def main_text(pmid: str, regions: list[dict]) -> str:
    by_section: dict[str, list[str]] = {}
    for region in regions:
        for s in region.get("statement") or []:
            kind, text = s.get("type") or "Article", " ".join(str(s.get("text") or "").split())
            if kind == "Curator statement" or not text:
                continue
            if text not in by_section.setdefault(kind, []):
                by_section[kind].append(text)
    order = [k for k in SECTION_ORDER if k in by_section] + sorted(k for k in by_section if k not in SECTION_ORDER)
    lines = [NOTICE.format(pmid=pmid), ""]
    for kind in order:
        lines += [f"--- Section: {kind} ---", ""]
        for text in by_section[kind]:
            lines += [text, ""]
    return "\n".join(lines)


def _overlap(a: tuple[int, int], b: tuple[int, int]) -> float:
    inter = max(0, min(a[1], b[1]) - max(a[0], b[0]) + 1)
    union = max(a[1], b[1]) - min(a[0], b[0]) + 1
    return round(inter / union, 3) if union else 0.0


def make_draft(pmid: str, n: int, region: dict, protein: dict, paper: dict, text_sha: str, built_at: str,
               perturb: bool) -> dict:
    statements = [{"type": s.get("type"), "text": s.get("text")} for s in region.get("statement") or []
                  if s.get("type") and (s.get("text") or "").strip()]
    raw = region.get("raw") or {}
    start, end = region["start"], region["end"]
    checks = {
        "quotes": [{"text": s["text"], "found": True} for s in statements if s["type"] != "Curator statement"],
        "coordinates": {"status": "ok", "method": "demo (copied from DisProt)", "offset": 0, "anchors_checked": 0,
                        "anchors_passed": 0, "pdb": None, "notes": []},
        "terms": {"term_id": "ok", "ec_id": "ok"},
        "blocking": [],
        "warnings": [],
    }
    novelty = {"class": "duplicate", "existing_region_ids": [region["region_id"]], "best_overlap": 1.0,
               "snapshot": "public"}
    if perturb:
        new_start = start + 2 if end - start >= 6 else start
        new_end = end - 1 if end - start >= 6 else end + 1
        new_end = min(new_end, protein.get("length") or new_end)
        checks["coordinates"].update({"status": "ambiguous", "anchors_checked": 1, "anchors_passed": 0,
                                      "notes": ["DEMO: boundaries moved on purpose to show a conflict."]})
        checks["warnings"].append(f"DEMO: boundaries differ from DisProt region {region['region_id']} "
                                  f"({start}-{end}) by a few residues.")
        checks["blocking"].append(f"DEMO: residue {new_start} is not confirmed by a residue named in the text "
                                  "(0 of 1 anchors passed).")
        novelty = {"class": "conflict", "existing_region_ids": [region["region_id"]],
                   "best_overlap": _overlap((new_start, new_end), (start, end)), "snapshot": "public"}
        start, end = new_start, new_end
    sequence = protein.get("sequence") or ""
    return {
        "schema": "disprot-draft/0.1",
        "draft_id": f"{RUN_ID}/{pmid}/{n}",
        "run_id": RUN_ID,
        "paper": {"pmid": pmid, "pmcid": None, "doi": None, "title": paper.get("title"), "text_source": "demo",
                  "text_files": ["main.txt"], "text_sha256": text_sha},
        "protein": {"acc": region["acc"], "name": protein.get("name"), "organism": protein.get("organism"),
                    "disprot_id": protein.get("disprot_id"), "uniprot_length": protein.get("length"),
                    "sequence_md5": hashlib.md5(sequence.encode(), usedforsecurity=False).hexdigest() if sequence else None},
        "region": {
            "start": start, "end": end,
            "term_id": region["term_id"], "term_name": region["term_name"],
            "term_namespace": region.get("term_namespace") or "", "term_ontology": region.get("term_ontology") or "",
            "disprot_namespace": region.get("disprot_namespace") or region.get("term_namespace") or "",
            "ec_id": region["ec_id"], "ec_name": region.get("ec_name") or "", "ec_ontology": "ECO",
            "reference_source": "pmid", "reference_id": pmid,
            "statement": statements,
            "cross_refs": [{"db": x.get("db"), "id": x.get("id")} for x in region.get("cross_refs") or []
                           if x.get("db") and x.get("id")],
            "interaction_partner": [{k: p.get(k) for k in ("db", "id", "partner_start", "partner_end", "operator")}
                                    for p in raw.get("interaction_partner") or [] if p.get("db") and p.get("id")],
            "confidence": [],
        },
        "provenance": {
            "source": "agent_skill", "model": "none (demo data)", "harness": "disprot_curation.review.demo",
            "skill_version": "demo", "agent_confidence": "high",
            "agent_note": f"DEMO: copied from public DisProt region {region['region_id']}; no model was run.",
            "created_at": built_at,
        },
        "checks": checks,
        "novelty": novelty,
        "review": {"state": "proposed", "curator": None, "at": None, "edits": [], "reject_reason": None},
    }


def make_suggestions(pmid: str, regions: list[dict], drafts: list[dict], perturbed: int | None) -> list[dict]:
    def target(r: dict) -> dict:
        return {"acc": r["acc"], "disprot_id": r["disprot_id"], "region_id": r["region_id"],
                "version": r.get("version"), "region_sha256": region_sha256(r.get("raw") or {}), "curator_id": None,
                "validated": bool(r.get("validated"))}

    def evidence(r: dict) -> list[dict]:
        return [{"text": s["text"], "found": True} for s in r.get("statement") or []
                if s.get("type") != "Curator statement" and s.get("text")][:2]

    out = []
    base = {"schema": "disprot-suggestion/0.1", "run_id": RUN_ID, "pmid": pmid,
            "decision": {"state": "open", "by": None, "at": None, "note": None}}
    if perturbed is not None:
        r, d = regions[perturbed], drafts[perturbed]["region"]
        out.append({**base, "suggestion_id": f"demo-{pmid}-boundary", "target": target(r), "kind": "boundary",
                    "field": "start", "current": {"start": r["start"], "end": r["end"]},
                    "proposed": {"start": d["start"], "end": d["end"]},
                    "proposed_draft_id": drafts[perturbed]["draft_id"],
                    "rationale": "DEMO: the blind draft puts the boundaries a few residues away from this region.",
                    "evidence": evidence(r), "severity": "minor"})
    confirm = next((i for i in range(len(regions)) if i != perturbed), None)
    if confirm is not None:
        r = regions[confirm]
        out.append({**base, "suggestion_id": f"demo-{pmid}-confirm", "target": target(r), "kind": "confirm",
                    "field": None, "current": None, "proposed": None,
                    "proposed_draft_id": drafts[confirm]["draft_id"],
                    "rationale": "DEMO: the blind draft matches this region exactly.",
                    "evidence": evidence(r), "severity": "info"})
    cited = next((x for r in regions for x in r.get("cross_refs") or [] if x.get("db") == "PDB"), None)
    bare = next((r for r in regions if not r.get("cross_refs")), None)
    if cited and bare:
        out.append({**base, "suggestion_id": f"demo-{pmid}-xref", "target": target(bare), "kind": "missing_xref",
                    "field": "cross_refs", "current": [], "proposed": [{"db": "PDB", "id": cited["id"]}],
                    "proposed_draft_id": None,
                    "rationale": f"DEMO: another region from this paper cites PDB {cited['id']}.",
                    "evidence": evidence(bare), "severity": "minor"})
    return out


def _is_demo(folder: Path) -> bool:
    try:
        return json.loads((folder / "run.json").read_text(encoding="utf-8")).get("demo") is True
    except (OSError, ValueError):
        return False


def build(papers: int = 3, snapshot: Snapshot | None = None) -> dict:
    """Writes the demo run and suggestions. Refuses to replace a run called demo that is not a demo."""
    snap = snapshot or Snapshot.open("public")
    if snap.kind != "public":
        raise SystemExit("The demo is built from the public release only (data/snapshot/public.sqlite).")
    pmids = pick_papers(snap, papers)
    if not pmids:
        raise SystemExit("No suitable papers in the public snapshot.")
    root = config.runs_dir() / RUN_ID
    audit = config.data_dir() / "audit" / RUN_ID
    for folder in (root, audit):
        if folder.exists() and not _is_demo(folder):
            raise SystemExit(f"{folder} exists and is not marked as a demo; not replacing it.")
        if folder.exists():
            shutil.rmtree(folder)
        folder.mkdir(parents=True)
    built_at = str(snap.meta().get("built_at") or "")
    marker = {"run_id": RUN_ID, "demo": True, "model": "none (demo data)", "harness": "disprot_curation.review.demo",
              "skill_version": "demo", "cost_usd": 0.0, "started_at": built_at, "finished_at": built_at,
              "note": "DEMO DATA built from the public DisProt release. No model was run.", "papers": pmids}
    for folder in (root, audit):
        (folder / "run.json").write_text(json.dumps(marker, indent=2) + "\n", encoding="utf-8")
    suggestions: list[dict] = []
    for i, pmid in enumerate(pmids):
        regions = snap.regions_for_reference("pmid", pmid)
        paper = {"pmid": pmid, "pmcid": None, "doi": None, **parse_reference(regions[0]["raw"].get("reference_html")),
                 "licence": None, "demo": True, "note": "DEMO DATA: main.txt holds DisProt's quoted statements only."}
        text = main_text(pmid, regions)
        text_sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
        perturbed = 1 if i == 0 and len(regions) > 1 else None
        drafts = [make_draft(pmid, n, r, snap.protein(r["acc"]) or {}, paper, text_sha, built_at, n == perturbed)
                  for n, r in enumerate(regions)]
        folder = root / pmid
        folder.mkdir()
        (folder / "main.txt").write_text(text, encoding="utf-8")
        (folder / "paper.json").write_text(json.dumps(paper, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        (folder / "run.json").write_text(json.dumps(marker, indent=2) + "\n", encoding="utf-8")
        (folder / "drafts.jsonl").write_text(
            "".join(json.dumps(d, ensure_ascii=False) + "\n" for d in drafts), encoding="utf-8")
        suggestions += make_suggestions(pmid, regions, drafts, perturbed)
    (audit / "suggestions.jsonl").write_text(
        "".join(json.dumps(s, ensure_ascii=False) + "\n" for s in suggestions), encoding="utf-8")
    (audit / "summary.json").write_text(json.dumps({"snapshot_kind": "public", "demo": True}, indent=2) + "\n",
                                        encoding="utf-8")
    return {"run": str(root), "papers": pmids, "suggestions": len(suggestions)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the demo run (public DisProt data, no model).")
    parser.add_argument("--papers", type=int, default=3, choices=(2, 3))
    args = parser.parse_args(argv)
    result = build(args.papers)
    print(json.dumps(result, indent=2))
    print("Start the app (python -m disprot_curation.review.app) and open the demo papers from the Queue page.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Turn the agent's output for one paper into checked drafts (drafts.jsonl).

Trusts nothing the agent reports about its own work. For every annotation it re-runs the checks
(agent/checks.py), re-maps the residue numbers (coords/), widens function regions to DisProt's
5-residue minimum, and compares the draft with the snapshot to label it new protein, new region,
new term on an existing region, new evidence, duplicate or conflict. The snapshot is read only
here, after drafting, never by the agent.

    python -m disprot_curation.agent.postprocess data/runs/<run_id>/<pmid>
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import sys
from pathlib import Path

import jsonschema

from disprot_curation import config
from disprot_curation.agent.checks import FUNCTION_MIN, FUNCTION_NAMESPACES, check_output
from disprot_curation.agent.vocabulary import Vocabulary
from disprot_curation.snapshot.reader import Snapshot

SKILL_DIR = config.REPO_ROOT / "skill" / "disprot-curate"
DRAFT_SCHEMA = SKILL_DIR / "references" / "draft.schema.json"
SKILL_VERSION = "0.1"
CONFLICTING_STATES = {"IDPO:0000002", "IDPO:0000006"}  # disorder vs order


def skill_sha256() -> str:
    """Checksum of the skill's instructions, references and scripts, to tie drafts to a version."""
    digest = hashlib.sha256()
    for path in sorted(p for p in SKILL_DIR.rglob("*") if p.is_file() and "__pycache__" not in p.parts):
        digest.update(str(path.relative_to(SKILL_DIR)).encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _coords():
    """The coordinate module, if installed (it needs network access for UniProt and SIFTS)."""
    try:
        from disprot_curation.coords import mapping, uniprot
        return mapping, uniprot
    except ImportError:
        return None, None


def _jaccard(a: tuple[int, int], b: tuple[int, int]) -> float:
    inter = max(0, min(a[1], b[1]) - max(a[0], b[0]) + 1)
    union = (a[1] - a[0] + 1) + (b[1] - b[0] + 1) - inter
    return inter / union if union else 0.0


def widen(start: int, end: int, length: int | None, minimum: int = FUNCTION_MIN) -> tuple[int, int]:
    """Widen a short function region one residue at a time, alternating left and right."""
    left = True
    while end - start + 1 < minimum:
        if left and start > 1:
            start -= 1
        elif not length or end < length:
            end += 1
        elif start > 1:
            start -= 1
        else:
            break
        left = not left
    return start, end


def novelty(snapshot: Snapshot | None, acc: str, rng: tuple[int, int] | None, term_id: str,
            ec_id: str, namespace: str, pmid: str) -> dict:
    """How a draft relates to what DisProt already has for this protein."""
    if snapshot is None:
        return {"class": "unknown", "existing_region_ids": [], "best_overlap": None, "snapshot": "none"}
    kind = snapshot.kind
    if snapshot.protein(acc) is None:
        return {"class": "new_protein", "existing_region_ids": [], "best_overlap": None, "snapshot": kind}
    if rng is None:
        return {"class": "unknown", "existing_region_ids": [], "best_overlap": None, "snapshot": kind}
    group = "state" if namespace == "Structural state" else "transition" if namespace == "Structural transition" else "function"
    overlapping = []
    for r in snapshot.regions_for_acc(acc):
        r_group = {"Structural state": "state", "Structural transition": "transition"}.get(r.get("term_namespace"), "function")
        j = _jaccard(rng, (r["start"], r["end"]))
        if j > 0:
            overlapping.append((j, r_group, r))
    same_group = [(j, r) for j, g, r in overlapping if g == group]
    best = max((j for j, _ in same_group), default=0.0)
    ids = sorted({r["region_id"] for j, r in same_group if j >= 0.5})
    result = {"existing_region_ids": ids, "best_overlap": round(best, 3), "snapshot": kind}
    close = [r for j, r in same_group if j >= 0.5]
    same_source = [r for r in close if r["term_id"] == term_id and r["ec_id"] == ec_id
                   and str(r.get("reference_id")) == str(pmid)]
    if any(_jaccard(rng, (r["start"], r["end"])) >= 0.8 for r in same_source):
        return {"class": "duplicate", **result}
    # Same paper, term and evidence, different boundaries: a correction to propose, not new evidence.
    if same_source:
        return {"class": "boundary_variant", **result}
    # DisProt may hold both states for one region (they depend on conditions), so agreeing with
    # any existing region is new evidence; only opposing all of them is a conflict.
    if any(r["term_id"] == term_id for r in close):
        return {"class": "new_evidence", **result}
    if group == "state" and term_id in CONFLICTING_STATES and any(
            r["term_id"] in CONFLICTING_STATES and r["term_id"] != term_id for r in close):
        return {"class": "conflict", **result}
    if close:
        return {"class": "new_term_on_region", **result}
    return {"class": "new_region", **result}


def check_missing_residues(a: dict, rng: tuple[int, int] | None, coordinates: dict, blocking: list, warnings: list):
    """Missing-residue evidence: the region must be an unobserved segment of the PDB entry in SIFTS.

    The chain the agent named is used; without one, residues unobserved in every chain. When the
    chains disagree, or SIFTS does not map the entry to this protein, a curator decides
    (docs/reports/coordinate-validation.md). Returns the range to use."""
    pdb_id = (a["pdb_missing_residues"].get("pdb_id") or "").strip()
    chain = (a["pdb_missing_residues"].get("chain") or "").strip() or None
    coordinates["pdb"] = {"pdb_id": pdb_id, "chain": chain}
    try:
        from disprot_curation.coords import sifts
        found = sifts.missing_residues(pdb_id, a["acc"], chain)
    except Exception as exc:  # noqa: BLE001 - recorded on the draft
        blocking.append(f"SIFTS check of PDB {pdb_id} failed ({exc}): a curator must check the boundaries")
        return rng
    if found.get("status") != "ok":
        blocking.append(f"SIFTS does not map PDB {pdb_id}{' chain ' + chain if chain else ''} to {a['acc']}: a curator must set the boundaries")
        return rng
    picked = next((c for c in found["chains"] if chain and c["chain"] == chain), None) or found.get("all_chains") or found["chains"][0]
    segments = [(s["start"], s["end"]) for s in picked["unobserved"]]
    coordinates["pdb"].update({"status": "ok", "chains_agree": found.get("chains_agree"),
                               "rule": f"chain {picked['chain']}" if picked.get("chain") else "unobserved in every chain",
                               "unobserved": [{"start": s, "end": e} for s, e in segments]})
    if found.get("chains_agree") is False:
        warnings.append(f"the chains of PDB {pdb_id} differ in which residues are unobserved: choose the chain the paper describes")
    if rng is None:
        blocking.append(f"no range to compare with the unobserved segments of PDB {pdb_id}")
        return rng
    if rng in segments or any(abs(s - rng[0]) <= 3 and abs(e - rng[1]) <= 3 for s, e in segments):
        blocking[:] = [m for m in blocking if not m.startswith("missing-residue evidence without coordinates")]
    if rng in segments:
        coordinates.update(status="ok", method=f"SIFTS unobserved segment of PDB {pdb_id}")
        return rng
    near = [seg for seg in segments if abs(seg[0] - rng[0]) <= 3 and abs(seg[1] - rng[1]) <= 3]
    if near:
        warnings.append(f"{rng[0]}-{rng[1]} is within 3 residues of the SIFTS segment {near[0][0]}-{near[0][1]} of PDB {pdb_id}: check the ends")
        return rng
    blocking.append(f"{rng[0]}-{rng[1]} matches no unobserved segment of PDB {pdb_id} in SIFTS "
                    f"({', '.join(f'{s}-{e}' for s, e in segments) or 'none'}): a curator must check it")
    return rng


def postprocess(work: Path, run_meta: dict, snapshot: Snapshot | None = None, vocab: Vocabulary | None = None) -> dict:
    """Write drafts.jsonl and checks.json in `work`; return a summary."""
    output = json.loads((work / "output.json").read_text())
    paper = json.loads((work / "paper.json").read_text()) if (work / "paper.json").exists() else {"pmid": output.get("pmid")}
    text = (work / "main.txt").read_text() if (work / "main.txt").exists() else None
    vocab = vocab or Vocabulary()
    mapping, uniprot = _coords()

    entries = {}
    if uniprot:
        for acc in {a.get("acc") for a in output.get("annotations", []) if isinstance(a, dict)}:
            try:
                entries[acc] = uniprot.fetch_entry(acc)
            except Exception as exc:  # noqa: BLE001 - recorded, and the draft is blocked below
                entries[acc] = {"error": str(exc)}
    lengths = {acc: e.get("length") for acc, e in entries.items() if isinstance(e, dict) and e.get("length")}
    report = check_output(output, text, vocab, lengths=lengths, pmid=str(paper.get("pmid")))
    (work / "checks.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    if snapshot is None:
        try:
            snapshot = Snapshot.open("best")
        except Exception:  # noqa: BLE001 - novelty becomes 'unknown'
            snapshot = None

    drafts = []
    if report["annotations"] or not report["blocking"]:
        schema = json.loads(DRAFT_SCHEMA.read_text())
        proteins = {p["acc"]: p for p in output.get("proteins", [])}
        created = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        sha = run_meta.get("skill_sha256") or skill_sha256()
        for check, a in zip(report["annotations"], output["annotations"]):
            blocking, warnings = list(check["blocking"]), list(check["warnings"])
            stated = a["as_stated"]
            entry = entries.get(a["acc"]) or {}
            coordinates = {"status": (a.get("mapped") or {}).get("status") or ("ok" if stated["frame"] == "uniprot" else "failed"),
                           "method": (a.get("mapped") or {}).get("method") or "as stated", "offset": None,
                           "anchors_checked": 0, "anchors_passed": 0, "pdb": None, "notes": []}
            rng = tuple(check["range"]) if check["range"] else None
            # Re-map in code, independently of what the agent reported.
            if mapping and not a.get("pdb_missing_residues") and isinstance(entry, dict) and entry.get("sequence"):
                pdb_ids = [x["id"] for x in a.get("cross_refs") or [] if x.get("db") == "PDB"]
                try:
                    redo = mapping.map_range(
                        a["acc"], stated["start"], stated["end"], stated["frame"],
                        named_residues=a.get("named_residues") or [], offset=a.get("construct_offset"),
                        pdb_id=pdb_ids[0] if stated["frame"] == "pdb_author" and pdb_ids else None, entry=entry)
                    coordinates.update({k: redo.get(k, coordinates.get(k)) for k in
                                        ("status", "method", "offset", "anchors_checked", "anchors_passed")})
                    coordinates["notes"] = list(redo.get("notes") or [])
                    new = (redo["start"], redo["end"]) if redo.get("status") in ("ok", "mapped") else None
                    if new is None:
                        blocking.append("residue numbering not confirmed by code: a curator must check it")
                    else:  # code confirmed the numbering, whatever the agent did
                        blocking = [m for m in blocking if not m.startswith(("numbering frame is", "residue numbering not confirmed"))]
                    if new is not None and new != rng:
                        warnings.append(f"code maps the stated range to {new[0]}-{new[1]}, not "
                                        f"{rng[0]}-{rng[1]}" if rng else f"code maps the stated range to {new[0]}-{new[1]}")
                    rng = new
                except Exception as exc:  # noqa: BLE001 - recorded on the draft
                    warnings.append(f"code mapping failed: {exc}")
            if a.get("pdb_missing_residues"):
                rng = check_missing_residues(a, rng, coordinates, blocking, warnings)
            if rng and a["term_namespace"] in FUNCTION_NAMESPACES and rng[1] - rng[0] + 1 < FUNCTION_MIN:
                wide = widen(rng[0], rng[1], lengths.get(a["acc"]))
                warnings.append(f"widened from {rng[0]}-{rng[1]} to {wide[0]}-{wide[1]} (DisProt minimum {FUNCTION_MIN} residues for functions)")
                rng = wide
            term = vocab.info(a["term_id"]) or {}
            eco = vocab.info(a["ec_id"]) or {}
            eco_row = vocab.snapshot.term(a["ec_id"]) or {}
            region = {
                "start": rng[0] if rng else max(1, stated["start"]),
                "end": rng[1] if rng else max(1, stated["end"]),
                "term_id": a["term_id"], "term_name": term.get("name") or a["term_name"],
                "term_namespace": a["term_namespace"], "term_ontology": a["term_ontology"],
                "disprot_namespace": a["term_namespace"] if a["term_ontology"] == "IDPO" else "Disorder function",
                "ec_id": a["ec_id"], "ec_name": eco.get("name") or a["ec_name"], "ec_ontology": "ECO",
                "ec_go": eco_row.get("go_evidence_code"),
                "reference_source": "pmid", "reference_id": str(paper.get("pmid") or output["pmid"]),
                "statement": [{"type": s["type"], "text": s["text"]} for s in a["statement"]],
                "cross_refs": a.get("cross_refs") or [],
                "interaction_partner": a.get("interaction_partner") or [],
                "confidence": [{"tag": t} for t in a.get("ambiguity") or []],
            }
            if rng is None and "AMBSEQ" not in (a.get("ambiguity") or []):
                region["confidence"].append({"tag": "AMBSEQ"})
            protein = proteins.get(a["acc"], {})
            snap_protein = snapshot.protein(a["acc"]) if snapshot else None
            draft = {
                "schema": "disprot-draft/0.1",
                "draft_id": f"{run_meta['run_id']}/{paper.get('pmid')}/{check['index'] + 1}",
                "run_id": run_meta["run_id"],
                "paper": {"pmid": str(paper.get("pmid")), "pmcid": paper.get("pmcid"), "doi": paper.get("doi"),
                          "title": paper.get("title"), "text_source": paper.get("text_source", output.get("text_source")),
                          "text_files": [f for f in ("main.txt", "paper.pdf") if (work / f).exists()],
                          "text_sha256": paper.get("text_sha256")},
                "protein": {"acc": a["acc"], "name": protein.get("name") or entry.get("protein_name"),
                            "organism": protein.get("organism") or entry.get("organism"),
                            "disprot_id": snap_protein.get("disprot_id") if snap_protein else None,
                            "uniprot_length": lengths.get(a["acc"]), "sequence_md5": entry.get("sequence_md5")},
                "region": region,
                "provenance": {"source": "agent_skill", "model": run_meta.get("model", "unknown"),
                               "harness": run_meta.get("harness", "unknown"), "skill_version": SKILL_VERSION,
                               "skill_sha256": sha, "agent_confidence": a["confidence"], "agent_note": a.get("note"),
                               "as_stated": stated, "named_residues": a.get("named_residues") or [],
                               "agent_mapped": a.get("mapped"), "created_at": created},
                "checks": {"quotes": [{"text": q["text"], "found": q["found"], "where": q.get("label")} for q in check["quotes"]],
                           "coordinates": coordinates,
                           "terms": {"term": {k: term.get(k) for k in ("name", "namespace", "on_curation_interface", "obsolete_in_ontology", "used_in_disprot")},
                                     "evidence": {k: eco.get(k) for k in ("name", "on_curation_interface", "used_in_disprot")}},
                           "blocking": blocking, "warnings": warnings},
                "novelty": novelty(snapshot, a["acc"], rng, a["term_id"], a["ec_id"], a["term_namespace"], str(paper.get("pmid"))),
                "review": {"state": "proposed", "curator": None, "at": None, "edits": [], "reject_reason": None},
            }
            jsonschema.validate(draft, schema)
            drafts.append(draft)
    with (work / "drafts.jsonl").open("w") as fh:
        for d in drafts:
            fh.write(json.dumps(d, ensure_ascii=False) + "\n")
    return {"pmid": paper.get("pmid"), "verdict": output.get("verdict"), "drafts": len(drafts),
            "blocked": sum(bool(d["checks"]["blocking"]) for d in drafts),
            "paper_blocking": [m for m in report["blocking"] if not m.startswith("annotation ")],
            "quotes_checked": sum(len(d["checks"]["quotes"]) for d in drafts),
            "quotes_found": sum(q["found"] is True for d in drafts for q in d["checks"]["quotes"])}


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Check one paper's agent output and write drafts.jsonl.")
    parser.add_argument("folder", type=Path)
    args = parser.parse_args(argv)
    run_meta = json.loads((args.folder / "run.json").read_text()) if (args.folder / "run.json").exists() else {}
    run_meta.setdefault("run_id", args.folder.parent.name)
    print(json.dumps(postprocess(args.folder, run_meta), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

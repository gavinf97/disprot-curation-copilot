"""Review-existing mode: suggestions on human DisProt regions from a blind agent run on the same paper.

    python -m disprot_curation.audit.compare --run RUN --snapshot curator|public
        -> data/audit/RUN/suggestions.jsonl (suggestion.schema.json) and summary.json

The agent drafted without seeing DisProt (docs/decisions/0002). This code pairs each human region
citing the paper with the agent's drafts on the same protein and DisProt group (structural state,
structural transition, disorder function). Nothing is ever applied: the lead curator applies or
dismisses each suggestion in DisProt's own interface.

Which drafts count. Drafts with blocking problems are never used. Suggestions that add content or
claim an error (missing_statement, missing_region, possible_error, and a term suggestion from a
draft with an unrelated term) also need every quote of the draft verified in the paper text.

Pairing. A draft is "related" to a human region when it overlaps it and its term is the same, an
ancestor or a descendant. The partner of a human region is its best related draft: same ECO
method family first, then highest Jaccard, then exact term, then smallest end difference.

Kinds and severity (one human region can get several):

| kind | raised when | severity |
|---|---|---|
| confirm | partner has the exact term, same ECO family, Jaccard >= 0.8 and both ends within 3 | info |
| boundary | partner Jaccard is 0.3-0.8, or an end differs by more than 3 | minor; major below 0.5 |
| term | partner term is an ancestor/descendant; or no related draft but one with another term covers Jaccard >= 0.5 | minor; major if unrelated |
| evidence | partner ECO code is in another method family (bench/terms.py ECO_FAMILIES) | minor |
| missing_statement | human region has no statement, partner has verified quotes | minor |
| missing_xref | partner cites a PDB, BMRB, EMDB or SASBDB entry the human region lacks | info |
| possible_error | a verified draft says order where the human region says disorder (or the reverse) on shared residues | major |
| possible_error (field "region") | the agent drafted something for this paper, but nothing on this protein and group overlaps the region (no support found) | minor |
| missing_region | a verified draft no human region accounts for (none with a related term and the same ECO family at Jaccard >= 0.3) | minor |

target.region_sha256 is the sha256 of the human region's raw dict as canonical JSON:
json.dumps(raw, sort_keys=True, separators=(",", ":"), ensure_ascii=False), UTF-8. If the region
changes in DisProt, the hash no longer matches and the suggestion is stale.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

from disprot_curation import config
from disprot_curation.bench import runs, terms
from disprot_curation.bench.match import Region, comparable, jaccard, make_region, overlap

SCHEMA = "disprot-suggestion/0.1"
CONFIRM_JACCARD = 0.8
BOUNDARY_JACCARD = 0.3
MAJOR_BOUNDARY_JACCARD = 0.5
TERM_JACCARD = 0.5
END_TOLERANCE = 3
XREF_DBS = ("PDB", "BMRB", "EMDB", "SASBDB")
RELATED = ("exact", "ancestor", "descendant")


def region_sha256(raw: dict) -> str:
    """sha256 of the canonical JSON of a human region's raw dict (see module docstring)."""
    canonical = json.dumps(raw, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def human_region(h: dict) -> Region:
    return make_region(key=h.get("region_key") or h.get("region_id"), pmid=h.get("reference_id") or "",
                       acc=h.get("acc"), start=h.get("start"), end=h.get("end"), term_id=h.get("term_id") or "",
                       namespace=h.get("term_namespace") or h.get("disprot_namespace") or "",
                       ec_id=h.get("ec_id") or "", term_name=h.get("term_name") or "", ec_name=h.get("ec_name") or "",
                       region_id=h.get("region_id") or "", validated=bool(h.get("validated")))


def _quotes(draft: dict) -> list[dict]:
    return [q for q in ((draft.get("checks") or {}).get("quotes") or []) if isinstance(q, dict)]


def is_clean(draft: dict) -> bool:
    return not (draft.get("checks") or {}).get("blocking")


def is_verified(draft: dict) -> bool:
    quotes = _quotes(draft)
    return bool(quotes) and all(bool(q.get("found")) for q in quotes)


def _xrefs(items) -> set[tuple[str, str]]:
    out = set()
    for x in items or []:
        if isinstance(x, dict) and str(x.get("db", "")).strip().upper() in XREF_DBS and x.get("id"):
            out.add((str(x["db"]).strip().upper(), str(x["id"]).strip().upper()))
    return out


def _contradicts(a: Region, b: Region) -> bool:
    """Disorder-type versus order structural state."""
    return ((terms.is_disorder_state(a.term_id) and terms.is_order_state(b.term_id))
            or (terms.is_order_state(a.term_id) and terms.is_disorder_state(b.term_id)))


def _span(r: Region) -> dict:
    return {"start": r.start, "end": r.end}


def _term(r: Region) -> dict:
    return {"term_id": r.term_id, "term_name": r.term_name}


def _evidence_of(r: Region) -> dict:
    return {"ec_id": r.ec_id, "ec_name": r.ec_name}


class _Builder:
    """Collects suggestions for one paper with the fields every kind shares."""

    def __init__(self, run_id: str, pmid: str):
        self.run_id, self.pmid, self.items = run_id, pmid, []

    def add(self, kind: str, severity: str, rationale: str, *, human: dict | None, draft: dict | None,
            acc: str, disprot_id: str | None = None, field: str | None = None, current=None, proposed=None) -> None:
        target = {"acc": acc, "disprot_id": disprot_id, "region_id": None, "version": None,
                  "region_sha256": None, "curator_id": None, "validated": None}
        if human is not None:
            target.update(disprot_id=human.get("disprot_id"), region_id=human.get("region_id"),
                          version=human.get("version"), region_sha256=region_sha256(human.get("raw") or {}),
                          curator_id=human.get("curator_id"), validated=bool(human.get("validated")))
        self.items.append({
            "schema": SCHEMA,
            "suggestion_id": f"{self.run_id}/{self.pmid}/{len(self.items) + 1:03d}",
            "run_id": self.run_id,
            "pmid": self.pmid,
            "target": target,
            "kind": kind,
            "field": field,
            "current": current,
            "proposed": proposed,
            "proposed_draft_id": (draft or {}).get("draft_id"),
            "rationale": rationale,
            "evidence": [q | {"text": str(q.get("text") or ""), "found": bool(q.get("found"))} for q in _quotes(draft or {})],
            "severity": severity,
            "decision": {"state": "open", "by": None, "at": None, "note": None},
        })


def compare_paper(pmid: str, human: list[dict], drafts: list[dict], run_id: str, vocab: terms.Vocab,
                  flag_unsupported: bool = True) -> list[dict]:
    """Suggestions for one paper: human regions (snapshot dicts with `raw`) versus agent drafts."""
    pmid = str(pmid)
    out = _Builder(run_id, pmid)
    hs = [(h, human_region(h)) for h in human if not h.get("obsolete")]
    hs = [(h, hr) for h, hr in hs if hr.group is not None and hr.valid]
    ds = [(d, runs.draft_region(d, pmid, i)) for i, d in enumerate(drafts) if is_clean(d)]
    ds = [(d, dr) for d, dr in ds if dr.group is not None and dr.valid]
    used: set[int] = set()
    disprot_of = {hr.acc: h.get("disprot_id") for h, hr in hs}

    for h, hr in hs:
        cands = [(i, d, dr) for i, (d, dr) in enumerate(ds)
                 if comparable(hr, dr) and overlap(hr.start, hr.end, dr.start, dr.end)]
        related = [(i, d, dr) for i, d, dr in cands if vocab.relation(hr.term_id, dr.term_id) in RELATED]
        contradict = [(i, d, dr) for i, d, dr in cands
                      if hr.group == terms.STATE_GROUP and _contradicts(hr, dr) and is_verified(d)]
        if related:
            i, d, dr = max(related, key=lambda c: (
                vocab.same_family(hr.ec_id, c[2].ec_id), jaccard(hr, c[2]),
                vocab.relation(hr.term_id, c[2].term_id) == "exact",
                -max(abs(c[2].start - hr.start), abs(c[2].end - hr.end)), -c[0]))
            if jaccard(hr, dr) >= BOUNDARY_JACCARD:
                used.add(i)
                _pair_suggestions(out, h, hr, d, dr, vocab)
        if not cands and ds and flag_unsupported:
            out.add("possible_error", "minor",
                    f"Reading the paper, the agent found nothing for {hr.term_name or hr.term_id} on {hr.acc} "
                    f"{hr.start}-{hr.end}; its drafts for this paper are on other residues or proteins. Check that the "
                    f"paper supports this region.",
                    human=h, draft=None, acc=hr.acc, field="region",
                    current=_span(hr) | _term(hr) | _evidence_of(hr), proposed=None)
        if contradict:
            i, d, dr = max(contradict, key=lambda c: (overlap(hr.start, hr.end, c[2].start, c[2].end), -c[0]))
            used.update(c[0] for c in contradict)
            out.add("possible_error", "major",
                    f"The agent's draft says {dr.term_name or dr.term_id} for residues {dr.start}-{dr.end}, which "
                    f"overlap this region's {hr.term_name or hr.term_id} ({hr.start}-{hr.end}). One of them may be wrong.",
                    human=h, draft=d, acc=hr.acc, field="term_id", current=_term(hr) | _span(hr),
                    proposed=_term(dr) | _span(dr))
        elif not related:
            others = [(i, d, dr) for i, d, dr in cands if jaccard(hr, dr) >= TERM_JACCARD and is_verified(d)]
            if others:
                i, d, dr = max(others, key=lambda c: (jaccard(hr, c[2]), -c[0]))
                used.add(i)
                relation = vocab.relation(hr.term_id, dr.term_id)
                out.add("term", "major" if relation == "unrelated" else "minor",
                        f"The agent annotated nearly the same residues ({dr.start}-{dr.end}, Jaccard "
                        f"{jaccard(hr, dr):.2f}) with {dr.term_name or dr.term_id} ({relation} to the current term).",
                        human=h, draft=d, acc=hr.acc, field="term_id", current=_term(hr), proposed=_term(dr))

    for i, (d, dr) in enumerate(ds):
        if i in used or not is_verified(d):
            continue
        related_h = [(h, hr) for h, hr in hs if comparable(hr, dr) and overlap(hr.start, hr.end, dr.start, dr.end)
                     and vocab.relation(hr.term_id, dr.term_id) in RELATED]
        same = [(h, hr) for h, hr in related_h if vocab.same_family(hr.ec_id, dr.ec_id)]
        if any(jaccard(hr, dr) >= BOUNDARY_JACCARD for _, hr in same):
            continue  # a human region already accounts for this draft
        ids = ", ".join(sorted({h.get("region_id") or "" for h, _ in (same or related_h)}))
        if same:
            best = max(jaccard(hr, dr) for _, hr in same)
            why = (f"DisProt region(s) {ids} cover these residues only in part (Jaccard up to {best:.2f}); the agent "
                   f"found {dr.term_name or dr.term_id} on {dr.start}-{dr.end}.")
        elif related_h:
            why = (f"DisProt region(s) {ids} with this term overlap these residues but cite other evidence; the paper "
                   f"also supports {dr.start}-{dr.end} by {vocab.eco_family(dr.ec_id)} ({dr.ec_name or dr.ec_id}).")
        else:
            why = (f"No DisProt region from this paper covers {dr.term_name or dr.term_id} on residues "
                   f"{dr.start}-{dr.end} of {dr.acc}.")
        out.add("missing_region", "minor", why, human=None, draft=d, acc=dr.acc,
                disprot_id=disprot_of.get(dr.acc) or (d.get("protein") or {}).get("disprot_id"),
                proposed=_span(dr) | _term(dr) | _evidence_of(dr) | {"term_namespace": dr.namespace})
    return out.items


def _pair_suggestions(out: _Builder, h: dict, hr: Region, d: dict, dr: Region, vocab: terms.Vocab) -> None:
    """confirm / boundary / term / evidence / missing_statement / missing_xref for a human region and its partner."""
    jac = jaccard(hr, dr)
    worst_end = max(abs(dr.start - hr.start), abs(dr.end - hr.end))
    relation = vocab.relation(hr.term_id, dr.term_id)
    same_family = vocab.same_family(hr.ec_id, dr.ec_id)
    boundary = jac < CONFIRM_JACCARD or worst_end > END_TOLERANCE
    if boundary:
        out.add("boundary", "major" if jac < MAJOR_BOUNDARY_JACCARD else "minor",
                f"The agent's region for the same term is {dr.start}-{dr.end} (Jaccard {jac:.2f}, ends differ by "
                f"{dr.start - hr.start:+d} and {dr.end - hr.end:+d} residues).",
                human=h, draft=d, acc=hr.acc, field="start-end", current=_span(hr), proposed=_span(dr))
    if relation in ("ancestor", "descendant"):
        more = "more general" if relation == "ancestor" else "more specific"
        out.add("term", "minor", f"The agent used a {more} term on these residues: {dr.term_name or dr.term_id}.",
                human=h, draft=d, acc=hr.acc, field="term_id", current=_term(hr), proposed=_term(dr))
    if not same_family:
        out.add("evidence", "minor",
                f"The agent supports this region with {vocab.eco_family(dr.ec_id)} ({dr.ec_name or dr.ec_id}), "
                f"not {vocab.eco_family(hr.ec_id)} ({hr.ec_name or hr.ec_id}).",
                human=h, draft=d, acc=hr.acc, field="ec_id", current=_evidence_of(hr), proposed=_evidence_of(dr))
    if not boundary and relation == "exact" and same_family:
        out.add("confirm", "info", f"The agent independently found this region ({dr.start}-{dr.end}, same term and "
                f"method family).", human=h, draft=d, acc=hr.acc)
    if not h.get("has_statement") and not any((s.get("text") or "").strip() for s in h.get("statement") or []
                                               if isinstance(s, dict)) and is_verified(d):
        statements = [s for s in ((d.get("region") or {}).get("statement") or []) if isinstance(s, dict)]
        out.add("missing_statement", "minor", "This region has no statement; the agent found verified quotes for it.",
                human=h, draft=d, acc=hr.acc, field="statement", current=[], proposed=statements)
    new_xrefs = _xrefs((d.get("region") or {}).get("cross_refs")) - _xrefs(h.get("cross_refs"))
    if new_xrefs:
        out.add("missing_xref", "info", "The agent cites structure or data entries this region lacks: "
                + ", ".join(f"{db}:{i}" for db, i in sorted(new_xrefs)) + ".",
                human=h, draft=d, acc=hr.acc, field="cross_refs", current=sorted(h.get("cross_refs") or [], key=str),
                proposed=[{"db": db, "id": i} for db, i in sorted(new_xrefs)])


# ── one run ───────────────────────────────────────────────────────────────────────────────────

def live_entries(snap) -> set[str]:
    """DisProt ids of the snapshot's entries that are not obsolete: only their regions are reviewed."""
    return {r[0] for r in snap.conn.execute("SELECT disprot_id FROM proteins WHERE obsolete = 0")}


def paper_regions(snap, pmid: str, live: set[str] | None = None, include_obsolete: bool = False) -> list[dict]:
    """Regions citing the PMID in entries that are not obsolete (obsolete regions too if asked)."""
    live = live_entries(snap) if live is None else live
    return [r for r in snap.regions_for_reference("pmid", pmid, include_obsolete=include_obsolete)
            if r.get("disprot_id") in live]


def compare_run(run_id: str, snap=None, vocab: terms.Vocab | None = None, root: Path | None = None,
                pmids: list[str] | None = None, human_for=None) -> list[dict]:
    """Suggestions for every paper of a run, against the human regions in `snap`
    (or those `human_for(pmid)` returns, for benchmarks that rebuild an earlier state)."""
    vocab = vocab or terms.Vocab()
    if human_for is None:
        live = live_entries(snap)
        human_for = lambda pmid: paper_regions(snap, pmid, live)  # noqa: E731
    out = []
    for pmid in (runs.list_papers(run_id, root) if pmids is None else pmids):
        paper = runs.load_paper(run_id, pmid, root)
        out += compare_paper(pmid, human_for(pmid), paper.drafts, run_id, vocab)
    return out


def summary(suggestions: list[dict]) -> dict:
    return {"suggestions": len(suggestions),
            "papers": len({s["pmid"] for s in suggestions}),
            "by_kind": dict(Counter(s["kind"] for s in suggestions)),
            "by_severity": dict(Counter(s["severity"] for s in suggestions))}


def write(suggestions: list[dict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        for s in suggestions:
            fh.write(json.dumps(s, ensure_ascii=False) + "\n")
    tmp.replace(path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Suggest changes to human DisProt regions from a blind agent run. "
                                                 "Writes a file; applies nothing.")
    parser.add_argument("--run", required=True)
    parser.add_argument("--snapshot", choices=["curator", "public"], default="public")
    parser.add_argument("--snapshot-path", type=Path, help="Another snapshot file (e.g. an older public release)")
    parser.add_argument("--out", type=Path, help="Default: data/audit/<run>/suggestions.jsonl")
    args = parser.parse_args(argv)
    from disprot_curation.snapshot.reader import Snapshot

    snap = Snapshot.open(args.snapshot, path=args.snapshot_path)
    suggestions = compare_run(args.run, snap)
    out = args.out or config.data_dir() / "audit" / args.run / "suggestions.jsonl"
    write(suggestions, out)
    info = summary(suggestions) | {"snapshot": str(snap.path), "snapshot_kind": snap.kind}
    (out.parent / "summary.json").write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(info, indent=2))
    if snap.kind != "public":
        print("These suggestions come from the curator snapshot (unreleased work): keep them in data/, never commit or "
              "publish them.", file=sys.stderr)
    print(f"Wrote {out}. Nothing was applied anywhere.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

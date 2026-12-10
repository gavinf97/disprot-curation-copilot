"""Structure signal for triage, computed in code at no cost: does the paper report its own PDB
structure with an unobserved stretch of at least 10 residues of a UniProt protein?

Why it exists: in DisTriage's test split, 274 of the 662 DisProt papers are curated only from
missing residues in an X-ray or cryo-EM structure (ECO:0006220, ECO:0006224 and their older
codes). Their abstracts rarely mention disorder, so an abstract-only LLM rejects about 90% of
them (docs/reports/triage-benchmark.md). The facts are public: PDBe lists the entries whose
primary citation is the paper, and SIFTS gives every entry's unobserved residues in UniProt
numbering, without expression tags or linkers. The 10-residue minimum is DisProt's published rule
for structural-state regions (Quaglia et al. 2024); nothing here is fitted to benchmark labels.

    python -m disprot_curation.triage.structure pmid 22281744
    python -m disprot_curation.triage.structure bench        # the frozen split; writes results and the report
    python -m disprot_curation.triage.structure weekly       # the top 50 of every valid DisTriage week

Results are cached per PMID under data/cache/structure_signal/ (PDBe answers under
data/cache/pdbe_pmid/, SIFTS files under data/cache/sifts/), so a second run is offline.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone

from disprot_curation.coords import net, sifts

PDBE_SEARCH = "https://www.ebi.ac.uk/pdbe/search/pdb/select"
MIN_LENGTH = 10
MAX_ENTRIES = 25  # a few papers deposit dozens of entries; the first 25 (sorted) decide
VERSION = 1       # bump when the rule changes, so cached signals are recomputed
LABEL = "structure_only_missing_residues"
NEGATIVE = ("not_relevant", "prediction_only", "undeterminable")


def pdb_ids_for_pmid(pmid: str) -> list[str]:
    """PDB entries whose primary citation is this PubMed id (PDBe search index), sorted."""
    pmid = str(int(pmid))
    path = net.cache_dir("pdbe_pmid") / f"{pmid}.json"
    if net.is_fresh(path, 30):
        return json.loads(path.read_text(encoding="utf-8"))
    response = net.get(PDBE_SEARCH, params={"q": f"pubmed_id:{pmid}", "fl": "pdb_id", "wt": "json", "rows": 1000})
    if response.status_code != 200:
        raise net.FetchError(f"PDBe search for PMID {pmid} answered HTTP {response.status_code}")
    ids = sorted({d["pdb_id"].lower() for d in response.json()["response"]["docs"] if d.get("pdb_id")})
    path.write_text(json.dumps(ids), encoding="utf-8")
    return ids


def signal(pmid: str, min_length: int = MIN_LENGTH, refresh: bool = False) -> dict:
    """{pmid, pdb_ids, entries_checked, segments[], positive, errors[]}.

    A segment is a run of residues of one UniProt protein, in one chain, with no coordinates in
    the model and at least min_length long. `positive` is true when any entry has one.
    """
    pmid = str(int(pmid))
    path = net.cache_dir("structure_signal") / f"{pmid}.json"
    if not refresh and path.is_file():
        cached = json.loads(path.read_text(encoding="utf-8"))
        if cached.get("version") == VERSION and cached.get("min_length") == min_length and not cached.get("errors"):
            return cached
    out: dict = {"pmid": pmid, "version": VERSION, "min_length": min_length, "pdb_ids": [], "entries_checked": [],
                 "segments": [], "positive": False, "errors": []}
    try:
        out["pdb_ids"] = pdb_ids_for_pmid(pmid)
    except (net.FetchError, ValueError, KeyError) as exc:
        out["errors"].append(f"PDBe search: {exc}")
        return out
    for pdb in out["pdb_ids"][:MAX_ENTRIES]:
        try:
            accs = sorted({r.acc for chain in sifts.residue_map(pdb).values() for r in chain if r.acc})
            for acc in accs:
                found = sifts.missing_residues(pdb, acc, min_length=min_length)
                for chain in found["chains"]:
                    for seg in chain["unobserved"]:
                        if not seg["short"]:
                            out["segments"].append({"pdb_id": pdb, "chain": chain["chain"], "acc": acc,
                                                    "start": seg["start"], "end": seg["end"],
                                                    "length": seg["length"], "where": seg["where"]})
            out["entries_checked"].append(pdb)
        except sifts.SiftsNotFound:
            out["entries_checked"].append(pdb)  # obsolete or not yet in SIFTS: nothing to find
        except (sifts.SiftsError, net.FetchError, ValueError) as exc:
            out["errors"].append(f"{pdb}: {exc}")
    out["positive"] = bool(out["segments"])
    out["segments"] = out["segments"][:200]
    path.write_text(json.dumps(out), encoding="utf-8")
    return out


def combine(llm_label: str | None, structure_positive: bool) -> str | None:
    """The LLM's label, except that a rejected paper with its own structure signal becomes
    structure_only_missing_residues. Unanswered items stay unanswered."""
    if llm_label in NEGATIVE and structure_positive:
        return LABEL
    return llm_label


# ── benchmark on the frozen split ────────────────────────────────────────────────────────────────


def bench(day: str | None = None) -> list[str]:
    """Signals for every split PMID; writes `structure-signal` and `<model>+structure` results."""
    from disprot_curation.triage import benchmark as b

    rows = b.load_split()
    signals: dict[str, dict] = {}
    for i, row in enumerate(rows, 1):
        signals[row["pmid"]] = signal(row["pmid"])
        if i % 100 == 0:
            print(f"  {i}/{len(rows)} PMIDs, {sum(s['positive'] for s in signals.values())} with a signal",
                  file=sys.stderr, flush=True)
    failed = [p for p, s in signals.items() if s["errors"]]
    positive = {p for p, s in signals.items() if s["positive"]}
    common = {"created": datetime.now(timezone.utc).replace(microsecond=0).isoformat(), "split": b.split_info(),
              "bootstrap": {"resamples": b.m.DEFAULT_RESAMPLES, "seed": b.m.DEFAULT_SEED},
              "structure_signal": {"version": VERSION, "min_length": MIN_LENGTH, "max_entries": MAX_ENTRIES,
                                   "source": "PDBe search (pubmed_id = primary citation) + SIFTS",
                                   "n_with_pdb": sum(1 for s in signals.values() if s["pdb_ids"]),
                                   "negatives_with_pdb": sum(1 for r in rows if r["label"] != "positive"
                                                             and signals[r["pmid"]]["pdb_ids"]),
                                   "n_positive": len(positive), "n_errors": len(failed), "errors": failed[:50]}}
    written = []
    # The signal alone: a paper is kept only if it deposits a structure with a long unobserved stretch.
    labels = {p: (LABEL if p in positive else "not_relevant") for p in signals if p not in failed}
    written.append(_write(b, rows, "structure-signal", labels, common, day, list_price=0.0, n_events=0))
    # Each LLM run with the signal added (no new model calls: the LLM's saved labels are reused).
    for system, res in sorted(b.latest_results_files().items()):
        if system == "distriage" or "+" in system or system == "structure-signal" or res.get("trial_subset"):
            continue
        llm = {it["pmid"]: it["llm_label"] for it in res["items"] if it["llm_label"] != b.MISSING}
        merged = {p: combine(lab, p in positive) for p, lab in llm.items()}
        extra = {"base_results": res["_file"], "model": res.get("model"), "criteria_sha256": res.get("criteria_sha256"),
                 "prompt_version": res.get("prompt_version"),
                 "relabelled": sum(1 for p in llm if merged[p] != llm[p])}
        written.append(_write(b, rows, f"{system}+structure", merged, common | extra, day,
                              list_price=res.get("list_price_usd") or 0.0, n_events=res.get("n_events_used") or 0))
    return written


def _write(b, rows, system, labels, common, day, list_price, n_events) -> str:
    result = {"system": system, **common, "n_events_used": n_events, "list_price_usd": list_price,
              "complete": all(r["pmid"] in labels for r in rows),
              "contexts": b.evaluate(rows, labels),
              "items": [{"pmid": r["pmid"], "label": r["label"], "distriage_score": r["distriage_score"],
                         "llm_label": labels.get(r["pmid"], b.MISSING)} for r in rows]}
    return str(b.write_results(result, system, day))


def weekly(top: int = 50, day: str | None = None) -> str:
    """The signal on the top of every DisTriage week with valid scores (cached lists only).

    The benchmark split cannot show how often the signal fires on structure papers DisProt would
    not curate (none of its negatives deposits a structure); the weekly lists can. Weak labels
    only: a paper counts as positive if the public DisProt release cites it.
    """
    from datetime import date

    from disprot_curation.intake.distriage import fetch_week, list_weeks
    from disprot_curation.snapshot.reader import Snapshot
    from disprot_curation.triage import benchmark as b

    weeks = [w for w in (fetch_week(x, offline=True) for x in list_weeks(offline=True)) if w.score_valid]
    disprot = Snapshot.open("public").pmids()
    rows = []
    for w in weeks:
        for d in sorted(w.docs, key=lambda d: d["rank"])[:top]:
            rows.append({"week": w.week, "pmid": d["pmid"], "rank": d["rank"], "in_disprot": d["pmid"] in disprot})
    rows.sort(key=lambda r: (r["rank"], r["week"]))  # every week's top 10 first: a stopped run still answers
    print(f"{len(weeks)} valid weeks, {len(rows)} listings in the top {top}", file=sys.stderr, flush=True)
    for i, r in enumerate(rows, 1):
        sig = signal(r["pmid"])
        r.update(has_pdb=bool(sig["pdb_ids"]), signal=sig["positive"], error=bool(sig["errors"]))
        if i % 250 == 0:
            print(f"  {i}/{len(rows)}", file=sys.stderr, flush=True)

    def share(sub: list[dict], key: str) -> dict:
        k = sum(1 for r in sub if r[key])
        return {"n": len(sub), "k": k, "share": (k / len(sub)) if sub else None}

    tops = sorted({min(top, t) for t in (10, 20, top)})
    result = {
        "system": "structure-weekly", "created": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "top": top, "weeks": len(weeks), "first_week": weeks[0].week if weeks else None,
        "last_week": weeks[-1].week if weeks else None, "listings": len(rows),
        "errors": sum(r["error"] for r in rows),
        "by_top_k": {str(k): {"with_structure": share([r for r in rows if r["rank"] <= k], "has_pdb"),
                              "with_signal": share([r for r in rows if r["rank"] <= k], "signal")} for k in tops},
        "weak_positives": share(rows, "in_disprot"),
        "signal_among_weak_positives": share([r for r in rows if r["in_disprot"]], "signal"),
        "weak_positives_among_signal": share([r for r in rows if r["signal"]], "in_disprot"),
        "items": rows,
    }
    path = b.results_dir() / f"structure_weekly_{day or date.today().isoformat()}.json"
    path.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    return str(path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("pmid", help="the signal for one or more PMIDs, as JSON")
    p.add_argument("pmids", nargs="+")
    p.add_argument("--refresh", action="store_true")
    sub.add_parser("bench", help="score the signal on the frozen triage split, then re-render the report (free)")
    w = sub.add_parser("weekly", help="the signal on the top of each cached DisTriage week (free)")
    w.add_argument("--top", type=int, default=50)
    args = parser.parse_args(argv)
    if args.command == "weekly":
        from disprot_curation.triage import benchmark as b

        print(f"Wrote {weekly(args.top)}")
        print(f"Wrote {b.write_report()}")
        return 0
    if args.command == "pmid":
        for pmid in args.pmids:
            print(json.dumps(signal(pmid, refresh=args.refresh), indent=1))
        return 0
    from disprot_curation.triage import benchmark as b

    for path in bench():
        print(f"Wrote {path}")
    print(f"Wrote {b.write_report()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

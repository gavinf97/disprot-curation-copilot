"""Benchmark of the missing-residue layer: does SIFTS reproduce DisProt's regions? Public data only.

    python -m disprot_curation.coords.validate --n 400 --seed 2026

Population: non-obsolete regions of non-obsolete entries in the public snapshot
(data/snapshot/public.sqlite) with evidence ECO:0006220 (X-ray, missing residue coordinates) or
ECO:0006224 (cryo-EM, missing residue coordinates) that cite at least one PDB entry. A random sample,
stratified by ECO code in proportion to its size and drawn with a fixed seed, is compared with the
unobserved segments SIFTS gives for each cited PDB entry and the region's accession.

Chains are combined by four rules (see RULES); each region keeps its best result over the PDB entries
it cites. Writes benchmarks/results/coords_missing_residues_<date>.json. The curator snapshot is
never read: it holds unreleased work.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import re
import sys
import time
from collections import Counter
from pathlib import Path

from disprot_curation import config
from disprot_curation.coords import net, sifts
from disprot_curation.snapshot.reader import Snapshot

ECO_CODES = {
    "ECO:0006220": "X-ray crystallography, missing residue coordinates",
    "ECO:0006224": "cryo-EM, missing residue coordinates",
}
RULES = {
    "per_chain_best": "each chain mapped to the accession on its own; the chain that best matches the region "
                      "(an upper bound: it uses the answer to choose)",
    "first_chain": "only the first chain mapped to the accession (what a tool does if nobody picks a chain)",
    "all_chains": "residues observed in no chain of the entry (unobserved in every chain that contains them)",
    "any_chain": "residues unobserved in at least one chain",
}
# Best first. A region's outcome under a rule is the best category over the PDB entries it cites.
CATEGORIES = {
    "exact": "an unobserved segment has exactly the region's boundaries",
    "within_3": "both ends within 3 residues of one unobserved segment (not exact)",
    "jaccard_50": "one unobserved segment overlaps the region with Jaccard index >= 0.5 (an end is more than "
                  "3 residues off)",
    "merged_segments": "the region spans two or more unobserved segments and their hull overlaps it with "
                       "Jaccard >= 0.5 (curator merged segments)",
    "region_inside_segment": "the region is a small part of a longer unobserved segment (Jaccard < 0.5)",
    "segment_inside_region": "the region contains unobserved residues but is much longer (Jaccard < 0.5)",
    "partial_overlap": "the region overlaps unobserved residues in some other way (Jaccard < 0.5)",
    "no_overlap": "the entry has unobserved residues of this protein, but none in the region",
    "no_unobserved": "every residue of this protein in the entry is observed",
    "acc_not_in_pdb": "SIFTS maps no residue of the entry to the region's accession",
    "sifts_missing": "SIFTS has no file for the entry",
    "bad_pdb_id": "the cross-reference is not a readable PDB id",
    "error": "download or parsing error",
}
RANK = {name: i for i, name in enumerate(CATEGORIES)}
EVALUABLE = [c for c in CATEGORIES if RANK[c] <= RANK["no_unobserved"]]
MAX_PDBS_PER_REGION = 5
PDB_REF = re.compile(r"^([0-9][A-Za-z0-9]{3})(?:[:_.]([A-Za-z0-9]{1,4}))?$")


# ── population and sample ────────────────────────────────────────────────────────────────────────

def pdb_refs(cross_refs: list[dict]) -> tuple[list[tuple[str, str | None]], list[str]]:
    """([(pdb id, chain or None)], [unreadable ids]) from a region's cross_refs."""
    found: dict[str, str | None] = {}
    bad = []
    for ref in cross_refs or []:
        if str(ref.get("db", "")).strip().lower() != "pdb":
            continue
        for part in re.split(r"[;,\s]+", str(ref.get("id", ""))):
            part = re.sub(r"^pdb:", "", part.strip(), flags=re.IGNORECASE)
            if not part:
                continue
            match = PDB_REF.match(part)
            if match:
                found.setdefault(match.group(1).lower(), match.group(2))
            else:
                bad.append(part)
    return list(found.items()), bad


def population(snap: Snapshot) -> list[dict]:
    rows = snap.conn.execute(
        """SELECT r.region_key, r.region_id, r.disprot_id, r.acc, r.start, r."end", r.ec_id, r.term_id,
                  r.term_namespace, r.cross_refs_json
           FROM regions r JOIN proteins p ON p.disprot_id = r.disprot_id
           WHERE r.ec_id IN (?, ?) AND r.obsolete = 0 AND p.obsolete = 0
           ORDER BY r.region_key""", tuple(ECO_CODES))
    out = []
    for row in rows:
        refs, bad = pdb_refs(json.loads(row["cross_refs_json"] or "[]"))
        if refs or bad:
            out.append({k: row[k] for k in ("region_key", "region_id", "disprot_id", "acc", "start", "end", "ec_id",
                                            "term_id", "term_namespace")} | {"pdb_refs": refs, "bad_pdb_refs": bad})
    return out


def stratified_sample(regions: list[dict], n: int, seed: int) -> list[dict]:
    """n regions, split between ECO codes in proportion (largest remainder), fixed seed."""
    strata: dict[str, list[dict]] = {}
    for r in regions:
        strata.setdefault(r["ec_id"], []).append(r)
    total = len(regions)
    exact = {eco: n * len(rows) / total for eco, rows in strata.items()}
    alloc = {eco: math.floor(x) for eco, x in exact.items()}
    for eco in sorted(exact, key=lambda e: exact[e] - alloc[e], reverse=True)[: n - sum(alloc.values())]:
        alloc[eco] += 1
    rng = random.Random(seed)
    sample = []
    for eco in sorted(strata):
        sample += rng.sample(strata[eco], min(alloc[eco], len(strata[eco])))
    return sample


# ── comparison ───────────────────────────────────────────────────────────────────────────────────

def jaccard(a: list[int], b: list[int]) -> float:
    inter = min(a[1], b[1]) - max(a[0], b[0]) + 1
    if inter <= 0:
        return 0.0
    return inter / ((a[1] - a[0] + 1) + (b[1] - b[0] + 1) - inter)


def classify(region: list[int], segs: list[list[int]]) -> dict:
    """How well the unobserved segments reproduce one region [start, end]."""
    if not segs:
        return {"category": "no_unobserved", "jaccard": 0.0, "segment": None}
    best = max(segs, key=lambda s: (jaccard(region, s), -abs(s[0] - region[0]) - abs(s[1] - region[1])))
    near = [s for s in segs if abs(s[0] - region[0]) <= 3 and abs(s[1] - region[1]) <= 3]
    if near:
        best = min(near, key=lambda s: abs(s[0] - region[0]) + abs(s[1] - region[1]))
    j = jaccard(region, best)
    overlapping = [s for s in segs if jaccard(region, s) > 0]
    hull = [overlapping[0][0], overlapping[-1][1]] if overlapping else None
    if best == region:
        category = "exact"
    elif near:
        category = "within_3"
    elif j >= 0.5:
        category = "jaccard_50"
    elif len(overlapping) >= 2 and jaccard(region, hull) >= 0.5:
        category, best, j = "merged_segments", hull, jaccard(region, hull)
    elif any(s[0] <= region[0] and region[1] <= s[1] for s in overlapping):
        category = "region_inside_segment"
    elif any(region[0] <= s[0] and s[1] <= region[1] for s in overlapping):
        category = "segment_inside_region"
    elif overlapping:
        category = "partial_overlap"
    else:
        category, best, j = "no_overlap", None, 0.0
    out = {"category": category, "jaccard": round(j, 3), "segment": best}
    if best:
        out.update(start_diff=best[0] - region[0], end_diff=best[1] - region[1])
    return out


def _better(a: dict, b: dict | None) -> bool:
    return b is None or (RANK[a["category"]], -a.get("jaccard", 0)) < (RANK[b["category"]], -b.get("jaccard", 0))


def evaluate_pdb(region: dict, pdb: str, sequence: str | None) -> dict:
    """The region against one PDB entry, under every rule."""
    span = [region["start"], region["end"]]
    try:
        u = sifts.unobserved_segments(pdb, region["acc"])
    except sifts.SiftsNotFound:
        return {"pdb": pdb, "status": "sifts_missing", "rules": {r: {"category": "sifts_missing"} for r in RULES}}
    except (sifts.SiftsError, net.FetchError, ValueError) as exc:
        return {"pdb": pdb, "status": "error", "error": str(exc)[:200],
                "rules": {r: {"category": "error"} for r in RULES}}
    if not u["chains"]:
        return {"pdb": pdb, "status": "acc_not_in_pdb", "maps_to": sorted(u["other_accessions"])[:5],
                "rules": {r: {"category": "acc_not_in_pdb"} for r in RULES}}

    rules: dict[str, dict] = {}
    for chain in u["chains"]:
        result = classify(span, chain["unobserved"]) | {"chain": chain["chain"]}
        if _better(result, rules.get("per_chain_best")):
            rules["per_chain_best"] = result
    rules["first_chain"] = classify(span, u["chains"][0]["unobserved"]) | {"chain": u["chains"][0]["chain"]}
    rules["all_chains"] = classify(span, u["all_chains"]["unobserved"])
    union = {p for c in u["chains"] for s in c["unobserved"] for p in range(s[0], s[1] + 1)}
    rules["any_chain"] = classify(span, sifts.segments(union))

    construct = {p for s in u["all_chains"]["construct"] for p in range(s[0], s[1] + 1)}
    inside = sum(1 for p in range(span[0], span[1] + 1) if p in construct)
    out = {"pdb": pdb, "status": "ok", "chains": [c["chain"] for c in u["chains"]],
           "chains_agree": len({json.dumps(c["unobserved"]) for c in u["chains"]}) == 1,
           "construct": u["all_chains"]["construct"],
           "region_in_construct": round(inside / (span[1] - span[0] + 1), 3), "rules": rules}
    if sequence:
        out["sequence_mismatches"] = _mismatches(pdb, region["acc"], sequence)
    return out


def _mismatches(pdb: str, acc: str, sequence: str) -> int:
    """Positions where SIFTS's UniProt residue differs from the sequence stored in DisProt (a sign
    that the UniProt sequence changed since curation)."""
    seen = {}
    for residues in sifts.residue_map(pdb).values():
        for r in residues:
            if r.acc == acc and r.position and r.uniprot_residue:
                seen[r.position] = r.uniprot_residue
    return sum(1 for p, aa in seen.items() if p > len(sequence) or sequence[p - 1] != aa)


def evaluate_region(region: dict, sequence: str | None) -> dict:
    out = {k: region[k] for k in ("region_id", "region_key", "disprot_id", "acc", "start", "end", "ec_id",
                                  "term_id", "term_namespace")}
    out["pdb_refs"] = [p for p, _ in region["pdb_refs"]]
    out["bad_pdb_refs"] = region["bad_pdb_refs"]
    per_pdb = [evaluate_pdb(region, pdb, sequence) for pdb, _ in region["pdb_refs"][:MAX_PDBS_PER_REGION]]
    if len(region["pdb_refs"]) > MAX_PDBS_PER_REGION:
        out["pdbs_not_checked"] = len(region["pdb_refs"]) - MAX_PDBS_PER_REGION
    outcome: dict[str, dict] = {}
    for rule in RULES:
        best = None
        for entry in per_pdb:
            result = entry["rules"][rule] | {"pdb": entry["pdb"]}
            if _better(result, best):
                best = result
        outcome[rule] = best or {"category": "bad_pdb_id"}
    out["outcome"] = outcome
    out["per_pdb"] = [{k: v for k, v in e.items() if k != "rules"} for e in per_pdb]
    return out


# ── summary ──────────────────────────────────────────────────────────────────────────────────────

def wilson(k: int, n: int, z: float = 1.96) -> list[float] | None:
    """95% Wilson score interval for k successes out of n."""
    if n == 0:
        return None
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return [round(max(0.0, centre - half), 4), round(min(1.0, centre + half), 4)]


def _rate(k: int, n: int) -> dict:
    return {"k": k, "n": n, "pct": round(100 * k / n, 1) if n else None, "ci95": wilson(k, n)}


def summarise(results: list[dict], rule: str) -> dict:
    outcomes = [r["outcome"][rule] for r in results]
    cats = Counter(o["category"] for o in outcomes)
    evaluable = [o for o in outcomes if o["category"] in EVALUABLE]
    out = {"n": len(outcomes), "categories": {c: cats.get(c, 0) for c in CATEGORIES}}
    for name, test in (("exact", lambda o: o["category"] == "exact"),
                       ("within_3", lambda o: o["category"] in ("exact", "within_3")),
                       ("jaccard_50", lambda o: o.get("jaccard", 0) >= 0.5)):
        out[name] = _rate(sum(1 for o in outcomes if test(o)), len(outcomes))
        out[name + "_of_evaluable"] = _rate(sum(1 for o in evaluable if test(o)), len(evaluable))
    near = [o for o in outcomes if o["category"] in ("within_3", "jaccard_50")]
    out["boundary_shifts"] = {
        "note": "segment minus region, for within_3 and jaccard_50 outcomes",
        "start": dict(sorted(Counter(o["start_diff"] for o in near).items())),
        "end": dict(sorted(Counter(o["end_diff"] for o in near).items())),
    }
    return out


def summary(results: list[dict]) -> dict:
    """Rates for the whole sample and for groups. chains_agree / chains_differ: whether every chain
    of the cited entries has the same unobserved segments (known before curating, unlike the answer)."""
    mapped = [r for r in results if any(p["status"] == "ok" for p in r["per_pdb"])]
    groups = {"all": results}
    for eco in ECO_CODES:
        groups[eco] = [r for r in results if r["ec_id"] == eco]
    groups["structural_state"] = [r for r in results if r["term_namespace"] == "Structural state"]
    groups["other_namespaces"] = [r for r in results if r["term_namespace"] != "Structural state"]
    groups["single_pdb"] = [r for r in results if len(r["pdb_refs"]) == 1]
    groups["chains_agree"] = [r for r in mapped if all(p.get("chains_agree", True) for p in r["per_pdb"])]
    groups["chains_differ"] = [r for r in mapped if not all(p.get("chains_agree", True) for p in r["per_pdb"])]
    groups["chains_agree_structural_state"] = [r for r in groups["chains_agree"]
                                               if r["term_namespace"] == "Structural state"]
    return {name: {rule: summarise(rows, rule) for rule in RULES} for name, rows in groups.items() if rows}


def reverse_check(results: list[dict], snap: Snapshot, min_length: int = 10) -> dict:
    """The other direction: of the segments of >= min_length residues observed in no chain of the
    sampled entries, how many does DisProt annotate (a non-obsolete region of that protein overlapping
    with Jaccard >= 0.5)? Low numbers mean SIFTS proposes regions DisProt does not keep."""
    pairs = {(p["pdb"], r["acc"]) for r in results for p in r["per_pdb"] if p["status"] == "ok"}
    counts = Counter()
    for pdb, acc in sorted(pairs):
        regions = snap.regions_for_acc(acc)
        missing = [x for x in regions if x["ec_id"] in ECO_CODES]
        for seg in sifts.unobserved_segments(pdb, acc)["all_chains"]["unobserved"]:
            if seg[1] - seg[0] + 1 < min_length:
                counts["short"] += 1
                continue
            counts["long"] += 1
            counts["annotated_any_evidence"] += any(jaccard(seg, [x["start"], x["end"]]) >= 0.5 for x in regions)
            counts["annotated_missing_residues"] += any(jaccard(seg, [x["start"], x["end"]]) >= 0.5 for x in missing)
    return {"entries": len(pairs), "min_length": min_length,
            "segments_shorter": counts["short"], "segments_long_enough": counts["long"],
            "annotated_any_evidence": _rate(counts["annotated_any_evidence"], counts["long"]),
            "annotated_missing_residue_evidence": _rate(counts["annotated_missing_residues"], counts["long"])}


def table(summ: dict) -> str:
    """Markdown table of the headline rates."""
    lines = ["| group | rule | n | exact | both ends within 3 | Jaccard >= 0.5 |", "|---|---|---|---|---|---|"]
    for group, rules in summ.items():
        for rule, s in rules.items():
            cells = [f"{s[m]['pct']}% ({100 * s[m]['ci95'][0]:.1f}-{100 * s[m]['ci95'][1]:.1f})"
                     for m in ("exact", "within_3", "jaccard_50")]
            lines.append(f"| {group} | {rule} | {s['n']} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


# ── run ──────────────────────────────────────────────────────────────────────────────────────────

def run(n: int = 400, seed: int = 2026, out_dir: Path | None = None, log=print) -> Path:
    snap = Snapshot.open("public")
    if snap.kind != "public":
        raise SystemExit("validate.py reads only the public snapshot.")
    regions = population(snap)
    sample = stratified_sample(regions, n, seed)
    log(f"population {len(regions)} regions, sample {len(sample)}")
    results = []
    for i, region in enumerate(sample, 1):
        protein = snap.protein(region["disprot_id"]) or {}
        results.append(evaluate_region(region, protein.get("sequence")))
        if i % 25 == 0:
            log(f"{i}/{len(sample)} regions")
    meta = snap.meta()
    manifest = meta.get("download_manifest") or {}
    report = {
        "benchmark": "coords_missing_residues",
        "description": __doc__.split("\n\n")[0].strip(),
        "date": time.strftime("%Y-%m-%d"),
        "seed": seed,
        "sample_size": len(sample),
        "population": dict(Counter(r["ec_id"] for r in regions)),
        "population_shorter_than_10": {
            ns: {"regions": sum(1 for r in regions if (r["term_namespace"] == "Structural state") == is_state),
                 "shorter_than_10": sum(1 for r in regions if (r["term_namespace"] == "Structural state") == is_state
                                        and r["end"] - r["start"] + 1 < 10)}
            for ns, is_state in (("structural_state", True), ("other_namespaces", False))},
        "sample": dict(Counter(r["ec_id"] for r in sample)),
        "snapshot": {"kind": snap.kind, "source": meta.get("source"), "built_at": meta.get("built_at"),
                     "downloaded_at": manifest.get("downloaded_at"),
                     "entries_sha256": manifest.get("entries_sha256"), "counts": meta.get("counts")},
        "sifts_source": sifts.SIFTS_URL,
        "max_pdbs_per_region": MAX_PDBS_PER_REGION,
        "rules": RULES,
        "categories": CATEGORIES,
        "summary": summary(results),
        "reverse_check": reverse_check(results, snap),
        "regions": results,
    }
    out_dir = out_dir or config.REPO_ROOT / "benchmarks" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"coords_missing_residues_{report['date']}.json"
    # Readable header, then one region per line: compact, and diffs show which regions changed.
    head = json.dumps({k: v for k, v in report.items() if k != "regions"}, indent=1)
    rows = ",\n".join("  " + json.dumps(r, separators=(",", ":")) for r in results)
    path.write_text(head[:-2] + ',\n "regions": [\n' + rows + "\n ]\n}\n")
    log(table(report["summary"]))
    log(json.dumps(report["reverse_check"]))
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--n", type=int, default=400, help="sample size (default 400)")
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--out-dir", type=Path, default=None)
    parser.add_argument("--interval", type=float, default=0.5,
                        help="seconds between downloads (default 0.5, gentler than the 0.25 limit)")
    args = parser.parse_args(argv)
    net.MIN_INTERVAL = max(args.interval, net.MIN_INTERVAL)
    path = run(args.n, args.seed, args.out_dir, log=lambda m: print(m, file=sys.stderr, flush=True))
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

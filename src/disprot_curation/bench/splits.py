"""Frozen splits of the curation benchmark, built from the public DisProt release only.

    python -m disprot_curation.bench.splits build    # once; refuses to overwrite without --force
    python -m disprot_curation.bench.splits check    # do the files still match the manifest?
    python -m disprot_curation.bench.splits freeze --dir private/bench/<name>   # a hand-made set

Writes to benchmarks/splits/ (see benchmarks/README.md and docs/benchmarking.md):

    curation_test.csv       150 papers, stratified sample of the open-access gold papers
    curation_dev.csv        40 papers for developing the skill; no overlap with test (papers or
                            proteins), and no recent or newly released paper
    curation_recent.csv     every open-access gold paper published in or after 2025, or whose
                            DisProt annotation first appeared in the current release (leakage check)
    curation_negatives.csv  ~30 open-access papers DisProt curators did not curate (DisTriage's
                            negative list), absent from DisProt: the agent should draft nothing
    curation_gold.csv       the gold regions of every positive paper above, frozen
    curation_manifest.json  sources, dates, seed, sha256 of each file, counts per stratum

Sampling: proportional allocation by the largest-remainder method, nested in the order evidence
family > number of gold regions > function annotations > year band, then a seeded random draw.
Everything depends only on the snapshot, the Europe PMC answers (cached) and the seed, so a
rebuild from the same inputs gives the same files.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import random
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from disprot_curation import config
from disprot_curation.bench import distriage, europepmc, gold, terms

SEED = 20261209
# Papers already used to develop the skill (the harness trials of 9-10 Dec 2026,
# docs/reports/harness-trials.md). Tuning on them would leak into the scores, so they are kept
# out of every split, scored or not. Add to this list, then rebuild, before any split is scored.
DEVELOPMENT_PMIDS = frozenset({"22281744", "24086265", "40109298"})
N_TEST = 150
N_DEV = 40
N_NEGATIVES = 30
CELL_KEYS = ("evidence_family", "n_regions_band", "has_function", "year_band")

POSITIVE_COLUMNS = ["pmid", "pmcid", "doi", "year", "journal", "licence", "evidence_family", "n_regions_band",
                    "has_function", "year_band", "recent", "new_in_release", "n_gold_regions"]
NEGATIVE_COLUMNS = ["pmid", "pmcid", "doi", "year", "journal", "licence", "year_band", "recent",
                    "litsuggest_score", "review", "n_gold_regions"]
SPLIT_FILES = {
    "dev": "curation_dev.csv",
    "test": "curation_test.csv",
    "recent": "curation_recent.csv",
    "negatives": "curation_negatives.csv",
}
GOLD_FILE = "curation_gold.csv"
MANIFEST_FILE = "curation_manifest.json"


def splits_dir() -> Path:
    return config.REPO_ROOT / "benchmarks" / "splits"


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# ── Sampling ──────────────────────────────────────────────────────────────────────────────────

def allocate(sizes: dict, n: int) -> dict:
    """Spreads n draws over cells in proportion to their sizes (largest-remainder method).

    Each cell first gets floor(n * size / total); the draws left over go one each to the cells
    with the largest fractional parts (ties: the larger cell, then the cell key).
    """
    total = sum(sizes.values())
    if n >= total:
        return dict(sizes)
    quotas = {k: n * s / total for k, s in sizes.items()}
    alloc = {k: int(q) for k, q in quotas.items()}
    left = n - sum(alloc.values())
    for k in sorted(sizes, key=lambda k: (-(quotas[k] - alloc[k]), -sizes[k], k)):
        if left == 0:
            break
        if alloc[k] < sizes[k]:
            alloc[k] += 1
            left -= 1
    return alloc


def stratified_sample(papers: dict[str, dict], n: int, rng: random.Random, keys=CELL_KEYS) -> list[str]:
    """n PMIDs drawn from `papers` (pmid -> strata), allocated proportionally level by level.

    The draws are first spread over the values of keys[0] (so that stratum is exactly
    proportional, rounded), then each share over keys[1] inside it, and so on; the last level
    is a seeded random draw. Joint cells would be too small for 150 papers.
    """
    members = sorted(papers, key=int)
    if not keys or n <= 0 or n >= len(members):
        return sorted(rng.sample(members, max(0, min(n, len(members)))), key=int)
    groups: dict[str, dict[str, dict]] = {}
    for pmid in members:
        groups.setdefault(str(papers[pmid][keys[0]]), {})[pmid] = papers[pmid]
    alloc = allocate({value: len(group) for value, group in groups.items()}, n)
    chosen: list[str] = []
    for value in sorted(groups):
        chosen += stratified_sample(groups[value], alloc[value], rng, keys[1:])
    return sorted(chosen, key=int)


def counts_per_stratum(rows: list[dict], keys=gold.STRATA + ("new_in_release",)) -> dict:
    return {k: dict(sorted(Counter(str(r.get(k)) for r in rows).items())) for k in keys if rows and k in rows[0]}


# ── Building ──────────────────────────────────────────────────────────────────────────────────

def _paper_row(pmid: str, meta: dict) -> dict:
    return {
        "pmid": pmid,
        "pmcid": meta.get("pmcid") or "",
        "doi": meta.get("doi") or "",
        "year": europepmc.year_of(meta) or "",
        "journal": meta.get("journal") or "",
        "licence": meta.get("license") or "",
    }


def _write_csv(path: Path, columns: list[str], rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns, lineterminator="\n", extrasaction="ignore")
        writer.writeheader()
        for r in rows:
            writer.writerow({c: r.get(c, "") for c in columns})


def read_split(name_or_path: str | Path) -> list[dict]:
    """Rows of a split file: by name (test, dev, recent, negatives) or by path."""
    path = Path(name_or_path)
    if str(name_or_path) in SPLIT_FILES:
        path = splits_dir() / SPLIT_FILES[str(name_or_path)]
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _snapshot_info(snap) -> dict:
    meta = snap.meta()
    download = meta.get("download_manifest") or {}
    latest = snap.conn.execute("SELECT MAX(released) FROM regions").fetchone()[0]
    return {
        "kind": meta.get("kind"),
        "release": download.get("release"),
        "latest_region_release": latest,
        "downloaded_at": download.get("downloaded_at"),
        "entries_sha256": download.get("entries_sha256"),
        "built_at": meta.get("built_at"),
        "summary": meta.get("summary"),
    }


def build(out_dir: Path | None = None, seed: int = SEED, previous: Path | None = None,
          refresh_epmc: bool = False, force: bool = False, vocab: terms.Vocab | None = None) -> dict:
    """Builds every curation split from the public snapshot. Returns the manifest."""
    from disprot_curation.snapshot.reader import Snapshot

    out_dir = Path(out_dir or splits_dir())
    if (out_dir / MANIFEST_FILE).is_file() and not force:
        raise SystemExit(f"{out_dir / MANIFEST_FILE} exists: splits are frozen. Use --force to rebuild them.")
    vocab = vocab or terms.Vocab()
    snap = Snapshot.open("public")
    if snap.kind != "public":
        raise SystemExit("The benchmark must be built from the public snapshot.")
    prev = Snapshot.open("public", path=previous) if previous else None

    # Population: gold papers whose open-access full text Europe PMC has.
    eligible = gold.eligible_pmids(snap)
    metas = europepmc.lookup(eligible, refresh=refresh_epmc, progress=True)
    open_text = sorted((p for p in eligible if europepmc.is_open_full_text(metas.get(p))), key=int)
    rows_by_pmid = gold.snapshot_gold_rows(snap, open_text)
    previous_refs = gold.all_referenced_pmids(prev) if prev else None
    papers: dict[str, dict] = {}
    for pmid in open_text:
        if pmid in DEVELOPMENT_PMIDS:
            continue
        regions = [gold.to_region(r) for r in rows_by_pmid.get(pmid, [])]
        if not regions:
            continue
        row = _paper_row(pmid, metas[pmid]) | gold.paper_strata(regions, europepmc.year_of(metas[pmid]), vocab)
        row["new_in_release"] = "" if previous_refs is None else int(pmid not in previous_refs)
        row["_accs"] = {r.acc for r in regions}
        papers[pmid] = row

    # Test: stratified over every positive paper.
    test = stratified_sample(papers, N_TEST, random.Random(f"{seed}:test"))
    test_accs = set().union(*(papers[p]["_accs"] for p in test))

    # Dev: not in test, no protein in common with test, nothing recent or newly released.
    def leakage_set(r: dict) -> bool:
        return bool(r["recent"]) or r.get("new_in_release") == 1

    pool = {p: r for p, r in papers.items() if p not in test and not leakage_set(r)}
    clean = {p: r for p, r in pool.items() if not (r["_accs"] & test_accs)}
    dev = stratified_sample(clean, min(N_DEV, len(clean)), random.Random(f"{seed}:dev"))
    if len(dev) < N_DEV:  # not enough protein-disjoint papers: top up, and record the overlap
        rest = {p: r for p, r in pool.items() if p not in dev}
        dev = sorted(dev + stratified_sample(rest, N_DEV - len(dev), random.Random(f"{seed}:dev-topup")), key=int)
    dev_accs = set().union(*(papers[p]["_accs"] for p in dev))

    # Recent: every positive paper published >= 2025 or first released in the current release.
    recent = sorted((p for p, r in papers.items() if leakage_set(r)), key=int)

    # Negatives: DisTriage's curated negatives, open access, never cited by any DisProt region.
    workbook = distriage.download()
    negatives_all = distriage.negatives(workbook)
    referenced = gold.all_referenced_pmids(snap) | (previous_refs or set())
    neg_metas = europepmc.lookup([r["pmid"] for r in negatives_all], refresh=refresh_epmc)
    usable = []
    for r in negatives_all:
        meta = neg_metas.get(r["pmid"])
        if r["borderline"] or r["pmid"] in referenced or r["pmid"] in DEVELOPMENT_PMIDS \
                or not europepmc.is_open_full_text(meta):
            continue
        year = europepmc.year_of(meta)
        types = " ".join(meta.get("pubTypes") or []).lower()
        usable.append(_paper_row(r["pmid"], meta) | {
            "year_band": gold.year_band(year), "recent": int(year is not None and year >= gold.RECENT_YEAR),
            "litsuggest_score": r["litsuggest_score"], "review": int("review" in types), "n_gold_regions": 0})
    usable.sort(key=lambda r: int(r["pmid"]))
    negatives = sorted(random.Random(f"{seed}:negatives").sample(usable, min(N_NEGATIVES, len(usable))),
                       key=lambda r: int(r["pmid"]))

    # Write.
    split_rows = {"dev": [papers[p] for p in dev], "test": [papers[p] for p in test],
                  "recent": [papers[p] for p in recent], "negatives": negatives}
    for name, rows in split_rows.items():
        columns = NEGATIVE_COLUMNS if name == "negatives" else POSITIVE_COLUMNS
        _write_csv(out_dir / SPLIT_FILES[name], columns, rows)
    gold_pmids = set(dev) | set(test) | set(recent)
    n_gold_rows = gold.write_gold_csv(out_dir / GOLD_FILE, rows_by_pmid, gold_pmids)

    population = list(papers.values())
    manifest = {
        "benchmark": "disprot-curation/curation",
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "seed": seed,
        "sampling": {
            "test": f"{N_TEST} papers, proportional allocation (largest remainder) nested over {list(CELL_KEYS)}, "
                    "then a seeded random draw",
            "dev": f"{N_DEV} papers, same allocation, from papers not in test, sharing no protein with test, "
                   "and neither recent nor new in the current release",
            "recent": f"all positive papers with year >= {gold.RECENT_YEAR} or new_in_release = 1",
            "negatives": f"{N_NEGATIVES} seeded draws from DisTriage negatives that are not 'borderline', "
                         "open access, and cited by no region in the public release (nor the previous one)",
        },
        "development_papers": {"pmids": sorted(DEVELOPMENT_PMIDS, key=int),
                               "rule": "used to develop the skill before the splits were scored; in no split"},
        "gold": {"rule": gold.ELIGIBILITY, "regions": "every non-obsolete region citing the PMID in a non-obsolete "
                 "entry, namespaces Structural state/transition, Disorder function and GO",
                 "file": GOLD_FILE, "sha256": sha256_file(out_dir / GOLD_FILE), "rows": n_gold_rows,
                 "papers": len(gold_pmids)},
        "snapshot": _snapshot_info(snap),
        "previous_snapshot": _snapshot_info(prev) if prev else None,
        "europepmc": {"endpoint": europepmc.SEARCH_URL, "rule": europepmc.OPEN_FULL_TEXT_RULE,
                      "queried": europepmc.query_dates(list(metas.values()) + list(neg_metas.values()))},
        "distriage": distriage.provenance(workbook) | {
            "rows": len(negatives_all), "borderline_dropped": sum(r["borderline"] for r in negatives_all),
            "usable": len(usable)},
        "strata": {"evidence_family": "most common coarse ECO family among the paper's structural gold regions "
                   "(all regions if none): " + ", ".join(terms.EVIDENCE_STRATA),
                   "n_regions_band": list(gold.REGION_BANDS), "has_function": "any Disorder function or GO region",
                   "year_band": [b[2] for b in gold.YEAR_BANDS],
                   "recent": f"Europe PMC pubYear >= {gold.RECENT_YEAR}",
                   "new_in_release": "PMID cited by no region of the previous public release"},
        "population": {"gold_papers": len(eligible), "open_full_text": len(papers),
                       "counts_per_stratum": counts_per_stratum(population)},
        "splits": {},
        "overlap": {
            "dev_test_papers": len(set(dev) & set(test)),
            "dev_test_proteins": len(dev_accs & test_accs),
            "dev_recent_papers": len(set(dev) & set(recent)),
            "test_recent_papers": len(set(test) & set(recent)),
            "negatives_in_disprot": sum(1 for r in negatives if r["pmid"] in referenced),
        },
    }
    for name, rows in split_rows.items():
        manifest["splits"][name] = {"file": SPLIT_FILES[name], "sha256": sha256_file(out_dir / SPLIT_FILES[name]),
                                    "papers": len(rows), "counts_per_stratum": counts_per_stratum(rows)}
    (out_dir / MANIFEST_FILE).write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return manifest


def check(out_dir: Path | None = None) -> list[str]:
    """Files whose sha256 no longer matches the manifest (empty list: all good)."""
    out_dir = Path(out_dir or splits_dir())
    manifest = json.loads((out_dir / MANIFEST_FILE).read_text(encoding="utf-8"))
    entries = list(manifest["splits"].values()) + [manifest["gold"]]
    return [e["file"] for e in entries if not (out_dir / e["file"]).is_file()
            or sha256_file(out_dir / e["file"]) != e["sha256"]]


GOLD_REQUIRED = ("pmid", "acc", "start", "end", "term_id", "term_namespace", "ec_id")


def _header(path: Path) -> list[str]:
    with open(path, newline="", encoding="utf-8") as fh:
        return next(csv.reader(fh), [])


def freeze(out_dir: Path) -> dict:
    """Writes the manifest of a set made by hand (e.g. the lead curator's set in private/bench/<name>/):
    sha256 and size of each split file present and of curation_gold.csv, so the report checks it
    like the public splits. The files use the public splits' names and columns."""
    out_dir = Path(out_dir)
    if out_dir.resolve() == splits_dir().resolve():
        raise SystemExit("The public splits are frozen by `build`, not `freeze`.")
    if (out_dir / MANIFEST_FILE).is_file():
        raise SystemExit(f"{out_dir / MANIFEST_FILE} exists: this set is already frozen.")
    present = {name: file for name, file in SPLIT_FILES.items() if (out_dir / file).is_file()}
    if not present or not (out_dir / GOLD_FILE).is_file():
        raise SystemExit(f"{out_dir} needs {GOLD_FILE} and at least one of {', '.join(SPLIT_FILES.values())}.")
    missing = [c for c in GOLD_REQUIRED if c not in _header(out_dir / GOLD_FILE)]
    missing += [f"{file}: pmid" for file in present.values() if "pmid" not in _header(out_dir / file)]
    if missing:
        raise SystemExit(f"Missing columns: {', '.join(missing)}.")
    gold_rows = gold.read_gold_csv(out_dir / GOLD_FILE)
    manifest = {
        "benchmark": "disprot-curation/curation",
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": "set made by hand, frozen with `splits freeze`",
        "gold": {"file": GOLD_FILE, "sha256": sha256_file(out_dir / GOLD_FILE),
                 "rows": sum(len(v) for v in gold_rows.values()), "papers": len(gold_rows)},
        "splits": {name: {"file": file, "sha256": sha256_file(out_dir / file), "papers": len(read_split(out_dir / file))}
                   for name, file in present.items()},
    }
    (out_dir / MANIFEST_FILE).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build or check the frozen curation benchmark splits.")
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build", help="Build every split from the public snapshot (once).")
    b.add_argument("--seed", type=int, default=SEED)
    b.add_argument("--previous", type=Path, default=config.snapshot_dir() / "public-2025_12.sqlite",
                   help="An older public snapshot, to flag papers new in the current release")
    b.add_argument("--refresh-epmc", action="store_true", help="Ask Europe PMC again instead of using the cache")
    b.add_argument("--force", action="store_true", help="Overwrite frozen splits")
    b.add_argument("--out", type=Path, default=None)
    c = sub.add_parser("check", help="Verify the split files against the manifest checksums.")
    c.add_argument("--out", "--dir", dest="out", type=Path, default=None)
    f = sub.add_parser("freeze", help="Write the manifest of a hand-made set (keep it in private/bench/<name>/).")
    f.add_argument("--dir", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "freeze":
        manifest = freeze(args.dir)
        if not args.dir.resolve().is_relative_to(config.private_dir().resolve()):
            print("Warning: this folder is outside private/; a set made from curator data must never be "
                  "committed.", file=sys.stderr)
        print(json.dumps({k: v["papers"] for k, v in manifest["splits"].items()} | {"gold_rows": manifest["gold"]["rows"]}))
        return 0
    if args.command == "build":
        previous = args.previous if args.previous and args.previous.is_file() else None
        if previous is None:
            print("No previous public snapshot: new_in_release will be blank.", file=sys.stderr)
        manifest = build(args.out, seed=args.seed, previous=previous, refresh_epmc=args.refresh_epmc, force=args.force)
        print(json.dumps({k: {"papers": v["papers"]} for k, v in manifest["splits"].items()}
                         | {"overlap": manifest["overlap"]}, indent=2))
        return 0
    bad = check(args.out)
    if bad:
        print("Changed since frozen: " + ", ".join(bad), file=sys.stderr)
        return 1
    print("All split files match the manifest.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

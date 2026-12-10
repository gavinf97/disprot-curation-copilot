"""Scores agent runs on a frozen split; writes JSON results and prints a markdown summary.

    python -m disprot_curation.bench.report --split test --runs RUN_A RUN_B
    python -m disprot_curation.bench.report --split test,negatives --runs RUN_C

* The split files must still match their sha256 in benchmarks/splits/curation_manifest.json.
* Gold is the frozen benchmarks/splits/curation_gold.csv; `--gold snapshot` rescores against the
  current public snapshot instead (e.g. after a new DisProt release) and lists what changed.
* A run with papers outside the split is refused (`--allow-extra` ignores them, and lists them).
  Split papers missing from a run are scored as failures with no drafts and listed; they are
  never dropped.
* Curator decisions in data/bench/<run>/adjudication.csv (bench/adjudicate.py) are used when
  present.
* `--split-dir private/bench/<name>` scores a set kept outside the repository's public splits
  (frozen with `splits freeze`); its results go to <split-dir>/results/, never to benchmarks/.

Output: benchmarks/results/curation_<split>_<run ids joined by "__">.json, with every summary,
bootstrap interval, stratum breakdown, the recent and newly released subsets, paired
comparisons between the runs, and per-paper scores.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from disprot_curation import config
from disprot_curation.bench import adjudicate, gold, metrics, runs, splits, terms
from disprot_curation.bench.match import MATCH_JACCARD, Region

STRATUM_KEYS = ("evidence_family", "n_regions_band", "has_function", "year_band", "recent", "new_in_release")
META_KEYS = ("provider", "model", "harness", "mode", "skill_sha256")  # from run.json, counted over papers
TABLE_METRICS = (("verdict_accuracy", "verdict"), ("protein_f1", "protein F1"), ("residue_f1", "residue F1"),
                 ("region_precision", "region P"), ("region_recall", "region R"), ("region_f1", "region F1"),
                 ("function_f1", "function F1"), ("region_precision_adjudicated", "adjudicated P"))


class SplitMismatch(RuntimeError):
    """Scoring refused: unknown split, split files changed since frozen, or a run that does not fit the split."""


def results_dir() -> Path:
    return config.REPO_ROOT / "benchmarks" / "results"


def default_out(split: str, run_ids: list[str], split_dir: Path | None = None) -> Path:
    """benchmarks/results/ for the public splits; <split_dir>/results/ for any other set, so results
    of a private set stay next to it (in private/) and are never committed."""
    name = f"curation_{split}_{'__'.join(run_ids)}.json"
    if split_dir is None or Path(split_dir).resolve() == splits.splits_dir().resolve():
        return results_dir() / name
    return Path(split_dir) / "results" / name


# ── inputs ────────────────────────────────────────────────────────────────────────────────────

def _manifest(split_dir: Path) -> dict:
    path = split_dir / splits.MANIFEST_FILE
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def check_files(names: list[str], split_dir: Path | None = None) -> dict[str, dict]:
    """sha256 of each split file (and the frozen gold) compared with the manifest."""
    split_dir = Path(split_dir or splits.splits_dir())
    manifest = _manifest(split_dir)
    out = {}
    entries = {n: (manifest.get("splits") or {}).get(n) for n in names} | {"gold": manifest.get("gold")}
    for name, entry in entries.items():
        file = splits.GOLD_FILE if name == "gold" else splits.SPLIT_FILES[name]
        path = split_dir / file
        sha = splits.sha256_file(path) if path.is_file() else None
        out[name] = {"file": file, "sha256": sha, "matches_manifest": bool(entry and sha and entry.get("sha256") == sha)}
    return out


def load_split_rows(names: list[str], split_dir: Path | None = None) -> list[dict]:
    """Rows of one or more splits, in file order, each marked `_negative` and `_split`."""
    split_dir = Path(split_dir or splits.splits_dir())
    rows, seen = [], set()
    for name in names:
        if name not in splits.SPLIT_FILES:
            raise SystemExit(f"Unknown split {name!r}; choose from {', '.join(splits.SPLIT_FILES)}")
        for row in splits.read_split(split_dir / splits.SPLIT_FILES[name]):
            if row["pmid"] in seen:
                continue
            seen.add(row["pmid"])
            rows.append(row | {"_negative": name == "negatives", "_split": name})
    return rows


def load_gold(pmids: list[str], source: str = "frozen", split_dir: Path | None = None) -> dict[str, list[Region]]:
    """Gold regions per PMID: the frozen file, or the current public snapshot."""
    if source == "frozen":
        path = Path(split_dir or splits.splits_dir()) / splits.GOLD_FILE
        frozen = gold.read_gold_csv(path)
        return {p: frozen.get(p, []) for p in pmids}
    from disprot_curation.snapshot.reader import Snapshot

    snap = Snapshot.open("public")
    rows = gold.snapshot_gold_rows(snap, pmids)
    return {p: [gold.to_region(r) for r in rows.get(p, [])] for p in pmids}


def gold_changes(frozen: dict[str, list[Region]], current: dict[str, list[Region]]) -> dict:
    """Papers whose gold differs between the frozen file and the snapshot (by key, range, term, ECO)."""
    def sig(regions):
        return sorted((r.acc, r.start, r.end, r.term, terms.normalise_eco(r.ec_id)) for r in regions)
    changed = sorted((p for p in frozen if sig(frozen[p]) != sig(current.get(p, []))), key=int)
    return {"papers_changed": len(changed), "pmids": changed,
            "papers_without_gold_now": sorted((p for p in frozen if frozen[p] and not current.get(p)), key=int)}


# ── scoring ───────────────────────────────────────────────────────────────────────────────────

def score_run(run_id: str, split_rows: list[dict], gold_by_pmid: dict[str, list[Region]], vocab: terms.Vocab, *,
              root: Path | None = None, allow_extra: bool = False, decisions: dict[str, str] | None = None) -> dict:
    """Per-paper scores of one run, in split order. Raises SplitMismatch for a foreign run."""
    split_pmids = [r["pmid"] for r in split_rows]
    in_run = runs.list_papers(run_id, root)
    extra = sorted(set(in_run) - set(split_pmids), key=int)
    if extra and not allow_extra:
        raise SplitMismatch(f"Run {run_id} has {len(extra)} paper(s) outside this split (e.g. {extra[:5]}). "
                            "Score it on the split it was run on, or pass --allow-extra to ignore them.")
    if split_pmids and not set(in_run) & set(split_pmids):
        raise SplitMismatch(f"Run {run_id} has none of this split's papers.")
    papers, meta = [], Counter()
    for row in split_rows:
        paper = runs.load_paper(run_id, row["pmid"], root)
        preds = runs.paper_regions(paper)
        scored = metrics.score_paper(row["pmid"], gold_by_pmid.get(row["pmid"], []), preds, vocab,
                                     negative=row["_negative"], status=paper.status, run=paper.run,
                                     decisions=decisions)
        scored["problems"] = paper.problems
        papers.append(scored)
        for key in META_KEYS:
            if paper.run.get(key):
                meta[(key, str(paper.run[key]))] += 1
    describe = {key: dict(Counter({v: n for (k, v), n in meta.items() if k == key})) for key in META_KEYS}
    return {
        "run_id": run_id,
        "papers": papers,
        "missing_papers": [p["pmid"] for p in papers if p["status"] == "missing"],
        "error_papers": [p["pmid"] for p in papers if p["status"] == "error"],
        "ignored_extra_papers": extra,
        "meta": describe,
    }


def _with_ci(papers: list[dict], n_boot: int, seed: int) -> dict:
    out = metrics.summarize(papers)
    out["ci"] = metrics.bootstrap(papers, n_boot=n_boot, seed=seed)
    return out


def _brief(papers: list[dict], n_boot: int, seed: int) -> dict:
    return {"papers": len(papers), "headline": metrics.headline(papers),
            "ci": metrics.bootstrap(papers, n_boot=n_boot, seed=seed)}


def evaluate_run(scored: dict, split_rows: list[dict], n_boot: int, seed: int) -> dict:
    """Summaries with intervals: overall, positives/negatives, strata, leakage subsets."""
    papers = scored["papers"]
    row_of = {r["pmid"]: r for r in split_rows}
    positives = [p for p in papers if not p["negative"]]
    negatives = [p for p in papers if p["negative"]]
    out = {k: scored[k] for k in ("meta", "missing_papers", "error_papers", "ignored_extra_papers")}
    out["overall"] = _with_ci(papers, n_boot, seed)
    if positives and negatives:
        out["positives"] = _with_ci(positives, n_boot, seed)
        out["negatives"] = _with_ci(negatives, n_boot, seed)
    strata: dict[str, dict] = {}
    for key in STRATUM_KEYS:
        values = sorted({row_of[p["pmid"]].get(key, "") for p in positives} - {"", None})
        if values:
            strata[key] = {v: _brief([p for p in positives if row_of[p["pmid"]].get(key) == v], n_boot, seed)
                           for v in values}
    out["strata"] = strata
    out["subsets"] = {
        "recent": _brief([p for p in positives if row_of[p["pmid"]].get("recent") == "1"], n_boot, seed),
        "not_recent": _brief([p for p in positives if row_of[p["pmid"]].get("recent") == "0"], n_boot, seed),
        "new_in_release": _brief([p for p in positives if row_of[p["pmid"]].get("new_in_release") == "1"], n_boot, seed),
    }
    out["per_paper"] = papers
    return out


def compare_runs(scored: dict[str, dict], n_boot: int, seed: int) -> list[dict]:
    ids = list(scored)
    return [{"a": a, "b": b, "metrics": metrics.paired_bootstrap(scored[a]["papers"], scored[b]["papers"],
                                                               n_boot=n_boot, seed=seed)}
            for i, a in enumerate(ids) for b in ids[i + 1:]]


# ── output ────────────────────────────────────────────────────────────────────────────────────

def _fmt(value, ci=None) -> str:
    if value is None:
        return "–"
    text = f"{value:.3f}"
    if ci:
        text += f" [{ci[0]:.3f}, {ci[1]:.3f}]"
    return text


def markdown(result: dict) -> str:
    lines = [f"## Curation benchmark: split `{result['split']}`, {result['papers']} papers "
             f"({result['negatives']} negative), gold `{result['gold']['source']}`", ""]
    head = "| run | model | mode | ok/missing/error | " + " | ".join(t for _, t in TABLE_METRICS) + " | $/paper |"
    lines += [head, "|" + "---|" * (head.count("|") - 1)]
    for run_id, r in result["runs"].items():
        o = r["overall"]
        status = o["status"]
        model = ", ".join(r["meta"]["model"]) or "?"
        mode = ", ".join(r["meta"]["mode"]) or "?"
        cells = [_fmt(o["headline"][m], o["ci"][m]) for m, _ in TABLE_METRICS]
        lines.append(f"| {run_id} | {model} | {mode} | {status.get('ok', 0)}/{status.get('missing', 0)}/"
                     f"{status.get('error', 0)} | " + " | ".join(cells) + f" | {_fmt(o['headline']['cost_per_paper_usd'])} |")
    for run_id, r in result["runs"].items():
        if r["missing_papers"] or r["error_papers"]:
            lines += ["", f"**{run_id}**: missing papers (scored as failures): {', '.join(r['missing_papers']) or 'none'}; "
                          f"papers with errors: {', '.join(r['error_papers']) or 'none'}."]
    lines += ["", "### Region F1 by stratum [95% CI] (papers)", ""]
    ids = list(result["runs"])
    lines += ["| stratum | value | n | " + " | ".join(ids) + " |", "|---|---|---|" + "---|" * len(ids)]
    first = result["runs"][ids[0]]
    for key, values in first["strata"].items():
        for value, block in values.items():
            cells = []
            for run_id in ids:
                b = result["runs"][run_id]["strata"].get(key, {}).get(value)
                cells.append(_fmt(b["headline"]["region_f1"], b["ci"]["region_f1"]) if b else "–")
            lines.append(f"| {key} | {value} | {block['papers']} | " + " | ".join(cells) + " |")
    lines += ["", "### Leakage subsets: region F1 / residue F1", ""]
    lines += ["| subset | n | " + " | ".join(ids) + " |", "|---|---|" + "---|" * len(ids)]
    for name in ("recent", "not_recent", "new_in_release"):
        cells = []
        for run_id in ids:
            b = result["runs"][run_id]["subsets"][name]
            cells.append(f"{_fmt(b['headline']['region_f1'])} / {_fmt(b['headline']['residue_f1'])}")
        lines.append(f"| {name} | {first['subsets'][name]['papers']} | " + " | ".join(cells) + " |")
    if result["comparisons"]:
        lines += ["", "### Paired differences (A − B), bootstrap over papers", ""]
        lines += ["| A | B | metric | difference [95% CI] | p |", "|---|---|---|---|---|"]
        for comp in result["comparisons"]:
            for m, _ in TABLE_METRICS:
                c = comp["metrics"][m]
                p = "–" if c["p_value"] is None else f"{c['p_value']:.3f}"
                lines.append(f"| {comp['a']} | {comp['b']} | {m} | {_fmt(c['diff'], c['ci'])} | {p} |")
    return "\n".join(lines)


def run_report(split: str, run_ids: list[str], *, gold_source: str = "frozen", n_boot: int = metrics.N_BOOT,
               seed: int = metrics.SEED, allow_extra: bool = False, allow_modified_split: bool = False,
               root: Path | None = None, split_dir: Path | None = None, vocab: terms.Vocab | None = None,
               decisions_dir: Path | None = None) -> dict:
    names = [s.strip() for s in split.split(",") if s.strip()]
    unknown = [n for n in names if n not in splits.SPLIT_FILES]
    if unknown or not names:
        raise SplitMismatch(f"Unknown split {', '.join(unknown) or repr(split)}; "
                            f"choose from {', '.join(splits.SPLIT_FILES)}.")
    files = check_files(names, split_dir)
    changed = [v["file"] for k, v in files.items() if not v["matches_manifest"] and (k != "gold" or gold_source == "frozen")]
    if changed and not allow_modified_split:
        raise SplitMismatch(f"Split files differ from the manifest: {changed}. Splits are frozen; "
                            "pass --allow-modified-split only for experiments that will not be published.")
    split_rows = load_split_rows(names, split_dir)
    pmids = [r["pmid"] for r in split_rows]
    gold_by_pmid = load_gold(pmids, gold_source, split_dir)
    gold_info = {"source": gold_source, **({"file": files["gold"]} if gold_source == "frozen" else {})}
    if gold_source == "snapshot":
        gold_info["changes_from_frozen"] = gold_changes(load_gold(pmids, "frozen", split_dir), gold_by_pmid)
    gold_info["snapshot_at_freeze"] = _manifest(Path(split_dir or splits.splits_dir())).get("snapshot")
    vocab = vocab or terms.Vocab()
    scored = {}
    for run_id in run_ids:
        decisions_path = Path(decisions_dir) / run_id / "adjudication.csv" if decisions_dir else None
        decisions = adjudicate.read_decisions(run_id, decisions_path)
        scored[run_id] = score_run(run_id, split_rows, gold_by_pmid, vocab, root=root, allow_extra=allow_extra,
                                   decisions=decisions)
    result = {
        "benchmark": "disprot-curation/curation",
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "split": "+".join(names),
        "split_files": files,
        "papers": len(split_rows),
        "negatives": sum(1 for r in split_rows if r["_negative"]),
        "gold": gold_info,
        "settings": {"n_boot": n_boot, "seed": seed, "level": metrics.LEVEL, "match_jaccard": MATCH_JACCARD,
                     "within_residues": list(metrics.WITHIN), "eco_families": [f for f, _, _ in terms.ECO_FAMILIES]},
        "runs": {run_id: evaluate_run(s, split_rows, n_boot, seed) for run_id, s in scored.items()},
        "comparisons": compare_runs(scored, n_boot, seed),
    }
    result["ontologies"] = vocab.versions()
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Score curation-agent runs on a frozen benchmark split.")
    parser.add_argument("--split", required=True, help="test, dev, recent or negatives; several with commas")
    parser.add_argument("--runs", nargs="+", required=True, help="Run ids (folders under data/runs/)")
    parser.add_argument("--gold", choices=["frozen", "snapshot"], default="frozen")
    parser.add_argument("--n-boot", type=int, default=metrics.N_BOOT)
    parser.add_argument("--seed", type=int, default=metrics.SEED)
    parser.add_argument("--allow-extra", action="store_true", help="Ignore (and list) run papers outside the split")
    parser.add_argument("--allow-modified-split", action="store_true", help="Score even if split files changed")
    parser.add_argument("--split-dir", type=Path, default=None,
                        help="Folder with the split files and manifest (default benchmarks/splits/), "
                             "e.g. a private set in private/bench/<name>/")
    parser.add_argument("--out", type=Path, help="Default: benchmarks/results/curation_<split>_<runs>.json "
                                                 "(<split-dir>/results/ for another split folder)")
    args = parser.parse_args(argv)
    if args.n_boot < 1000:
        print("Use at least 1000 bootstrap resamples for reported intervals.", file=sys.stderr)
    try:
        result = run_report(args.split, args.runs, gold_source=args.gold, n_boot=args.n_boot, seed=args.seed,
                            allow_extra=args.allow_extra, allow_modified_split=args.allow_modified_split,
                            split_dir=args.split_dir)
    except (SplitMismatch, FileNotFoundError) as exc:
        print(f"Refusing to score: {exc}", file=sys.stderr)
        return 2
    out = args.out or default_out(result["split"], args.runs, args.split_dir)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(markdown(result))
    print(f"\nWrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

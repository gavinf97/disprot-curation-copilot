"""Two runs of one set-up: how far apart they are, and whether drafts both runs make are better.

Reads a results file from bench.report that scored both runs on the same split. Papers that
either run did not finish are left out of both, so this measures the model, not a provider or a
fetch that failed. The report itself still counts those papers as misses, as the protocol says.

On the papers both runs finished it prints:
  - each run's headline measures, and the paired difference with its 95% bootstrap interval;
  - how many papers got different drafts, and what changed: DisProt regions found, details of
    the regions both found (boundaries, term, evidence), number of regions, verdict;
  - the share of drafted regions that match DisProt, for regions the other run also drew and for
    regions only one run drew, with a 95% interval over papers of the difference. Two drafted
    regions agree when the benchmark's matcher would pair them: same protein and DisProt group,
    Jaccard overlap at least 0.5.

    python -m disprot_curation.bench.repeat benchmarks/results/curation_dev_A__B.json A B
    python -m disprot_curation.bench.repeat RESULTS.json A B --leave-out 23263184 25232683

--leave-out drops papers from both runs, for instance those a change between the runs affected,
so that the rest measures run-to-run variation alone.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

from disprot_curation.bench import match, metrics, runs, terms
from disprot_curation.bench.match import Region

COMPARED = ("verdict_accuracy", "protein_f1", "residue_f1", "region_precision", "region_recall", "region_f1",
            "function_f1")


def finished_by_both(result: dict, a: str, b: str, leave_out: set[str] = frozenset()) -> tuple[list[dict], list[dict]]:
    """Per-paper scores of the papers both runs finished, in the same order, less `leave_out`."""
    pa = {p["pmid"]: p for p in result["runs"][a]["per_paper"]}
    pb = {p["pmid"]: p for p in result["runs"][b]["per_paper"]}
    both = [pm for pm, p in pa.items() if p["status"] == "ok" and (pb.get(pm) or {}).get("status") == "ok"
            and pm not in leave_out]
    return [pa[pm] for pm in both], [pb[pm] for pm in both]


def _signature(regions: list[Region]) -> list[tuple]:
    return sorted((r.acc, r.start, r.end, r.term, terms.normalise_eco(r.ec_id)) for r in regions)


def draft_changes(papers_a: list[dict], papers_b: list[dict], preds_a: dict[str, list[Region]],
                  preds_b: dict[str, list[Region]]) -> dict:
    """What differs between the two runs' drafts of the same papers."""
    out = dict(papers=len(papers_a), drafts_differ=0, found_set_differs=0, region_count_differs=0,
               verdict_differs=0, gold=0, found_by_both=0, found_only_a=0, found_only_b=0,
               found_by_both_same_details=0, found_by_both_other_details=0)
    for x, y in zip(papers_a, papers_b):
        pm = x["pmid"]
        da = {p["gold"]: (p["d_start"], p["d_end"], p["term"], p["evidence"]) for p in x["region"]["pairs"]}
        db = {p["gold"]: (p["d_start"], p["d_end"], p["term"], p["evidence"]) for p in y["region"]["pairs"]}
        shared = set(da) & set(db)
        out["gold"] += x["region"]["n_gold"]
        out["found_by_both"] += len(shared)
        out["found_only_a"] += len(set(da) - set(db))
        out["found_only_b"] += len(set(db) - set(da))
        out["found_by_both_same_details"] += sum(da[g] == db[g] for g in shared)
        out["found_by_both_other_details"] += sum(da[g] != db[g] for g in shared)
        out["found_set_differs"] += set(da) != set(db)
        out["region_count_differs"] += len(preds_a[pm]) != len(preds_b[pm])
        out["verdict_differs"] += x.get("agent_verdict") != y.get("agent_verdict")
        out["drafts_differ"] += (_signature(preds_a[pm]) != _signature(preds_b[pm])
                                 or x.get("agent_verdict") != y.get("agent_verdict"))
    return out


def agreement(papers_a: list[dict], papers_b: list[dict], preds_a: dict[str, list[Region]],
              preds_b: dict[str, list[Region]], n_boot: int = metrics.N_BOOT, seed: int = metrics.SEED,
              level: float = metrics.LEVEL) -> dict:
    """Share of drafted regions that match DisProt: drawn by both runs, against by one run only."""
    rows = []  # per paper: [both and matched, both, one and matched, one]
    for x, y in zip(papers_a, papers_b):
        pm = x["pmid"]
        row = [0, 0, 0, 0]
        for preds, other, scored in ((preds_a[pm], preds_b[pm], x), (preds_b[pm], preds_a[pm], y)):
            agreed = {p.pred_index for p in match.match_regions(preds, other)}
            matched = {p["pred"] for p in scored["region"]["pairs"]}
            for i, region in enumerate(preds):
                k = 0 if i in agreed else 2
                row[k] += region.key in matched
                row[k + 1] += 1
        rows.append(row)

    def share(t):
        return (t[0] / t[1] if t[1] else None), (t[2] / t[3] if t[3] else None)

    total = [sum(col) for col in zip(*rows)] if rows else [0, 0, 0, 0]
    both, one = share(total)
    rng = random.Random(seed)
    diffs = []
    for _ in range(n_boot if rows else 0):
        sample = [rows[rng.randrange(len(rows))] for _ in rows]
        b, o = share([sum(col) for col in zip(*sample)])
        if b is not None and o is not None:
            diffs.append(b - o)
    lo, hi = (1 - level) / 2 * 100, (1 + level) / 2 * 100
    return {
        "both_runs": {"regions": total[1], "match_disprot": total[0], "share": both},
        "one_run": {"regions": total[3], "match_disprot": total[2], "share": one,
                    "papers": sum(1 for r in rows if r[3])},
        "difference": None if both is None or one is None else both - one,
        "ci": [metrics.percentile(diffs, lo), metrics.percentile(diffs, hi)] if diffs else None,
    }


def compare(result: dict, a: str, b: str, root: Path | None = None, n_boot: int = metrics.N_BOOT,
            seed: int = metrics.SEED, leave_out: set[str] = frozenset()) -> dict:
    for run_id in (a, b):
        if run_id not in result.get("runs", {}):
            raise KeyError(f"The results file has no run {run_id!r}; it has {sorted(result.get('runs', {}))}.")
    papers_a, papers_b = finished_by_both(result, a, b, leave_out)
    preds_a = {p["pmid"]: runs.paper_regions(runs.load_paper(a, p["pmid"], root)) for p in papers_a}
    preds_b = {p["pmid"]: runs.paper_regions(runs.load_paper(b, p["pmid"], root)) for p in papers_b}
    paired = metrics.paired_bootstrap(papers_a, papers_b, n_boot=n_boot, seed=seed)
    ha, hb = metrics.headline(papers_a), metrics.headline(papers_b)
    return {
        "a": a, "b": b,
        "papers_in_split": len(result["runs"][a]["per_paper"]),
        "left_out": sorted(leave_out, key=int),
        "papers_both_finished": len(papers_a),
        "measures": {m: {"a": ha[m], "b": hb[m], "diff": paired[m]["diff"], "ci": paired[m]["ci"]} for m in COMPARED},
        "changes": draft_changes(papers_a, papers_b, preds_a, preds_b),
        "agreement": agreement(papers_a, papers_b, preds_a, preds_b, n_boot=n_boot, seed=seed),
    }


def _num(value, signed: bool = False) -> str:
    if value is None:
        return "-"
    return f"{value:+.3f}" if signed else f"{value:.3f}"


def markdown(out: dict) -> str:
    a, b, c, g = out["a"], out["b"], out["changes"], out["agreement"]
    left_out = f" (left out: {', '.join(out['left_out'])})" if out["left_out"] else ""
    lines = [f"## {a} and {b}: {out['papers_both_finished']} of {out['papers_in_split']} papers finished by both"
             f"{left_out}", "",
             f"| measure | {a} | {b} | difference, paired [95% CI] |", "|---|---:|---:|---:|"]
    for m, v in out["measures"].items():
        ci = f" [{_num(v['ci'][0], True)}, {_num(v['ci'][1], True)}]" if v["ci"] else ""
        lines.append(f"| {m} | {_num(v['a'])} | {_num(v['b'])} | {_num(v['diff'], True)}{ci} |")
    lines += [
        "",
        f"- Drafts differ in {c['drafts_differ']} of {c['papers']} papers: DisProt regions found differ in "
        f"{c['found_set_differs']}, the number of regions in {c['region_count_differs']}, the verdict in "
        f"{c['verdict_differs']}.",
        f"- DisProt regions on these papers: {c['gold']}. Found by both runs {c['found_by_both']} "
        f"({c['found_by_both_same_details']} with the same boundaries, term and evidence), only by {a} "
        f"{c['found_only_a']}, only by {b} {c['found_only_b']}.",
        f"- Drafted regions that match DisProt: drawn by both runs {g['both_runs']['match_disprot']} of "
        f"{g['both_runs']['regions']} ({_num(g['both_runs']['share'])}); drawn by one run only "
        f"{g['one_run']['match_disprot']} of {g['one_run']['regions']} ({_num(g['one_run']['share'])}, from "
        f"{g['one_run']['papers']} papers). Difference {_num(g['difference'], True)}"
        + (f" [{_num(g['ci'][0], True)}, {_num(g['ci'][1], True)}] over papers." if g["ci"] else "."),
    ]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare two runs of one set-up on the papers both finished.")
    parser.add_argument("results", type=Path, help="A results file from bench.report holding both runs")
    parser.add_argument("run_a")
    parser.add_argument("run_b")
    parser.add_argument("--n-boot", type=int, default=metrics.N_BOOT)
    parser.add_argument("--seed", type=int, default=metrics.SEED)
    parser.add_argument("--leave-out", nargs="+", default=[], metavar="PMID",
                        help="Papers to leave out of both runs, e.g. those a change between the runs affected")
    parser.add_argument("--json", action="store_true", help="Print JSON instead of Markdown")
    args = parser.parse_args(argv)
    try:
        out = compare(json.loads(args.results.read_text()), args.run_a, args.run_b, n_boot=args.n_boot,
                      seed=args.seed, leave_out=set(args.leave_out))
    except (KeyError, FileNotFoundError) as exc:
        print(str(exc).strip("'\""), file=sys.stderr)
        return 2
    print(json.dumps(out, indent=2) if args.json else markdown(out), end="" if not args.json else "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

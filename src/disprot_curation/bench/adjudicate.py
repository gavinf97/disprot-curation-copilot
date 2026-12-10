"""Curator adjudication of predicted regions that DisProt does not have.

DisProt does not annotate everything a paper supports, so a draft that matches no gold region
is not automatically wrong. The loop:

    python -m disprot_curation.bench.adjudicate export --run RUN --split test
        writes data/bench/RUN/adjudication.csv: one row per unmatched draft, with the paper link,
        the statement, whether its quotes were verified and the nearest gold region
    (a curator fills `decision` with valid, invalid or unsure, and optionally `note`)
    python -m disprot_curation.bench.adjudicate status --run RUN

bench/report.py then reports adjudicated precision ((matched + valid) / predicted) beside raw
precision, and an upper bound that counts unsure and undecided rows as valid.

Exporting again keeps decisions already made (by draft_id) and copies decisions made in other
runs' files for an identical prediction (same PMID, protein, start, end, term and ECO code), marked
in `decision_source`, so a curator never judges the same region twice. The files stay in data/:
they hold paper quotes and curator judgements and are never committed.
"""

from __future__ import annotations

import argparse
import csv
import sys
from collections import Counter
from pathlib import Path

from disprot_curation import config
from disprot_curation.bench import terms
from disprot_curation.bench.match import Region, comparable, jaccard
from disprot_curation.bench.metrics import DECISIONS, normalise_decision

COLUMNS = ["draft_id", "pmid", "acc", "start", "end", "term_id", "term_name", "namespace", "ec_id", "ec_name",
           "statement", "quote_verified", "novelty", "nearest_gold", "link", "decision", "note", "decision_source"]


def bench_dir(run_id: str) -> Path:
    return config.data_dir() / "bench" / run_id


def adjudication_path(run_id: str) -> Path:
    return bench_dir(run_id) / "adjudication.csv"


def signature(row: dict) -> tuple:
    """What makes two predictions the same for a curator: paper, protein, range, term, evidence."""
    return (str(row["pmid"]), str(row["acc"]), str(row["start"]), str(row["end"]),
            terms.normalise_term(row.get("term_id")), terms.normalise_eco(row.get("ec_id")))


def read_rows(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def read_decisions(run_id: str, path: Path | None = None) -> dict[str, str]:
    """draft_id -> valid / invalid / unsure, for the rows a curator has decided."""
    out = {}
    for row in read_rows(path or adjudication_path(run_id)):
        decision = normalise_decision(row.get("decision"))
        if decision:
            out[row["draft_id"]] = decision
    return out


def unknown_decisions(rows: list[dict]) -> list[str]:
    """draft_ids whose decision cell holds something other than valid / invalid / unsure."""
    return [r["draft_id"] for r in rows if (r.get("decision") or "").strip() and not normalise_decision(r["decision"])]


def _nearest_gold(pred: Region, gold: list[Region]) -> str:
    best = max(((jaccard(pred, g), g) for g in gold if comparable(pred, g)), key=lambda x: x[0], default=None)
    if not best or best[0] == 0:
        return ""
    j, g = best
    return f"{g.region_id or g.key} {g.start}-{g.end} {g.term_id} {g.ec_id} (Jaccard {j:.2f})"


def export_rows(scored_papers: list[dict], preds_by_pmid: dict[str, list[Region]],
                gold_by_pmid: dict[str, list[Region]]) -> list[dict]:
    """One row per unmatched prediction of a scored run (decision left empty)."""
    rows = []
    for paper in scored_papers:
        pmid = paper["pmid"]
        by_key = {p.key: p for p in preds_by_pmid.get(pmid, [])}
        for u in paper["region"]["unmatched"]:
            p = by_key.get(u["key"])
            if p is None:
                continue
            rows.append({
                "draft_id": p.key, "pmid": pmid, "acc": p.acc, "start": p.start, "end": p.end,
                "term_id": p.term_id, "term_name": p.term_name, "namespace": p.namespace,
                "ec_id": p.ec_id, "ec_name": p.ec_name, "statement": p.statement,
                "quote_verified": "yes" if p.quotes_verified else "no", "novelty": u["novelty"],
                "nearest_gold": _nearest_gold(p, gold_by_pmid.get(pmid, [])),
                "link": f"https://europepmc.org/article/MED/{pmid}",
                "decision": "", "note": "", "decision_source": "",
            })
    return rows


def merge_previous(rows: list[dict], run_id: str, root: Path | None = None) -> list[dict]:
    """Keeps this run's earlier decisions and copies matching decisions from other runs."""
    root = Path(root or config.data_dir() / "bench")
    own = {r["draft_id"]: r for r in read_rows(root / run_id / "adjudication.csv")}
    elsewhere: dict[tuple, tuple[str, str, str]] = {}
    for path in sorted(root.glob("*/adjudication.csv")):
        if path.parent.name == run_id:
            continue
        for r in read_rows(path):
            decision = normalise_decision(r.get("decision"))
            if decision:
                elsewhere.setdefault(signature(r), (decision, r.get("note") or "", path.parent.name))
    for row in rows:
        mine = own.get(row["draft_id"])
        if mine and normalise_decision(mine.get("decision")):
            row.update(decision=mine["decision"].strip().lower(), note=mine.get("note") or "",
                       decision_source=mine.get("decision_source") or "curator")
        elif signature(row) in elsewhere:
            decision, note, other = elsewhere[signature(row)]
            row.update(decision=decision, note=note, decision_source=f"copied from run {other}")
    return rows


def write_rows(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNS, lineterminator="\n", extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    tmp.replace(path)


def export(run_id: str, split: str, gold_source: str = "frozen", root: Path | None = None,
           split_dir: Path | None = None) -> Path:
    """Scores the run on the split and writes its unmatched predictions for adjudication."""
    from disprot_curation.bench import report, runs

    split_rows = report.load_split_rows([s.strip() for s in split.split(",") if s.strip()], split_dir)
    gold_by_pmid = report.load_gold([r["pmid"] for r in split_rows], gold_source, split_dir)
    vocab = terms.Vocab()
    scored = report.score_run(run_id, split_rows, gold_by_pmid, vocab, root=root, allow_extra=True)
    preds = {p["pmid"]: runs.paper_regions(runs.load_paper(run_id, p["pmid"], root)) for p in scored["papers"]}
    rows = merge_previous(export_rows(scored["papers"], preds, gold_by_pmid), run_id)
    path = adjudication_path(run_id)
    write_rows(path, rows)
    return path


def status(run_id: str) -> dict:
    rows = read_rows(adjudication_path(run_id))
    counts = Counter(normalise_decision(r.get("decision")) or "undecided" for r in rows)
    return {"rows": len(rows), **{d: counts.get(d, 0) for d in DECISIONS + ("undecided",)},
            "unknown_values": unknown_decisions(rows)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export unmatched predictions for curator adjudication.")
    sub = parser.add_subparsers(dest="command", required=True)
    e = sub.add_parser("export", help="Write data/bench/<run>/adjudication.csv (keeps earlier decisions).")
    e.add_argument("--run", required=True)
    e.add_argument("--split", default="test", help="Split name(s), comma-separated, as for the report")
    e.add_argument("--gold", choices=["frozen", "snapshot"], default="frozen")
    e.add_argument("--split-dir", type=Path, default=None, help="As for the report (default benchmarks/splits/)")
    s = sub.add_parser("status", help="Count the decisions made so far.")
    s.add_argument("--run", required=True)
    args = parser.parse_args(argv)
    if args.command == "export":
        from disprot_curation.bench.report import SplitMismatch

        try:
            path = export(args.run, args.split, args.gold, split_dir=args.split_dir)
        except (SplitMismatch, FileNotFoundError) as exc:
            print(f"Refusing to export: {exc}", file=sys.stderr)
            return 2
        print(f"Wrote {path}. Fill the 'decision' column with: {', '.join(DECISIONS)}.")
        print(status(args.run))
        return 0
    result = status(args.run)
    print(result)
    if result["unknown_values"]:
        print(f"Rows with a decision other than {', '.join(DECISIONS)}: {result['unknown_values']}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

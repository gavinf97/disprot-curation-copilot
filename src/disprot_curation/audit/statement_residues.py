"""Public DisProt regions whose boundaries look like the paper's numbering on another sequence.

A DisProt statement is quoted from the paper, so the residues it names (Ser270, L65) are in the
paper's numbering. When a curator remaps a region to UniProt numbering, the statement keeps the
paper's numbers and fits the sequence only after a shift: that is expected. When the region's own
boundaries are still the paper's numbers, the region sits on the wrong stretch of the sequence.

For each paper of each public entry (one numbering), the check counts how many named residues fit
the stored sequence as numbered, and finds the shift that fits most. The verdicts:

    fits             most named residues fit as numbered
    paper_numbering  few fit as numbered, one shift fits most, and the region boundaries are the
                     numbers the statements use: probably the paper's numbering copied unchanged
    remapped         the same shift, but the boundaries were moved by it: as it should be
    unclear          a clear shift, but the statements do not give the boundaries
    no_shift         few fit, at any shift (often residues of a partner protein)

Every row is a candidate for a curator to check, never a correction. Reads the local public
snapshot only; no network.

    python -m disprot_curation.audit.statement_residues
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

from disprot_curation import config
from disprot_curation.snapshot.reader import Snapshot

OUT = config.REPO_ROOT / "docs" / "reports" / "statement-residue-check.csv"
THREE = {"Ala": "A", "Arg": "R", "Asn": "N", "Asp": "D", "Cys": "C", "Gln": "Q", "Glu": "E", "Gly": "G",
         "His": "H", "Ile": "I", "Leu": "L", "Lys": "K", "Met": "M", "Phe": "F", "Pro": "P", "Ser": "S",
         "Thr": "T", "Trp": "W", "Tyr": "Y", "Val": "V"}
NAME = {v: k for k, v in THREE.items()}
_THREE = re.compile(r"\b(" + "|".join(THREE) + r")[- ]?(\d{1,4})(?![\d.])")
# One-letter names need two digits or more (S1, R2, T1 and T2 in NMR statements are not residues),
# and may carry a mutation (R65A, Y34*, K12del).
_ONE = re.compile(r"(?<![A-Za-z0-9/])([ACDEFGHIKLMNPQRSTVWY])(\d{2,4})"
                  r"(?:[ACDEFGHIKLMNPQRSTVWY*]|del|fs)?(?![A-Za-z0-9])")
_NUMBER = re.compile(r"(?<![\d.])(\d{1,4})(?![\d.])")
MAX_SHIFT = 150
MIN_NAMED = 4
FIELDS = ("disprot_id", "acc", "reference", "verdict", "shift", "named", "fit_as_numbered", "fit_at_shift",
          "chance", "regions", "boundaries_as_stated", "boundaries_shifted", "region_keys", "examples")


def named_residues(text: str) -> set[tuple[str, int]]:
    """The residues a text names, as (one-letter code, number)."""
    found = {(THREE[a], int(n)) for a, n in _THREE.findall(text)}
    return found | {(a, int(n)) for a, n in _ONE.findall(text)}


def fitting(sequence: str, named, shift: int) -> int:
    """How many named residues sit at their number plus `shift` in the sequence."""
    return sum(1 for a, n in named if 0 < n + shift <= len(sequence) and sequence[n + shift - 1] == a)


def chance(k: int, n: int, p: float, tries: int) -> float:
    """Bound on the chance that some shift fits k or more of n residues by accident (Bonferroni)."""
    tail = sum(math.comb(n, i) * p ** i * (1 - p) ** (n - i) for i in range(k, n + 1))
    return min(1.0, tail * tries)


def assess(sequence: str, regions: list[dict]) -> dict | None:
    """One paper's regions on one entry: [{'region_key', 'start', 'end', 'text'}]. None if the
    statements name fewer than MIN_NAMED residues."""
    named = set()
    for r in regions:
        named |= named_residues(r["text"])
    named = {(a, n) for a, n in named if n <= len(sequence) + MAX_SHIFT}
    n = len(named)
    if n < MIN_NAMED or not sequence:
        return None
    fit0 = fitting(sequence, named, 0)
    fit, shift = max(((fitting(sequence, named, s), s) for s in range(-MAX_SHIFT, MAX_SHIFT + 1) if s),
                     key=lambda x: (x[0], -abs(x[1])))
    composition = Counter(sequence)
    p = sum(composition[a] for a, _ in named) / (n * len(sequence))
    odds = chance(fit, n, p, 2 * MAX_SHIFT)
    as_stated = shifted = 0
    for r in regions:
        numbers = {int(x) for x in _NUMBER.findall(r["text"])}
        as_stated += r["start"] in numbers and r["end"] in numbers
        shifted += (r["start"] - shift) in numbers and (r["end"] - shift) in numbers
    if fit0 > 0.3 * n:
        verdict = "fits"
    elif fit < max(3, 0.6 * n) or odds >= 0.01:
        verdict = "no_shift"
    elif as_stated > shifted:
        verdict = "paper_numbering"
    elif shifted > as_stated:
        verdict = "remapped"
    else:
        verdict = "unclear"
    examples = [f"{NAME[a]}{k}: {sequence[k - 1] if k <= len(sequence) else '-'} at {k}, "
                f"{sequence[k + shift - 1] if 0 < k + shift <= len(sequence) else '-'} at {k + shift}"
                for a, k in sorted(named, key=lambda x: x[1])[:4]]
    return {"verdict": verdict, "shift": shift, "named": n, "fit_as_numbered": fit0, "fit_at_shift": fit,
            "chance": float(f"{odds:.2g}"), "regions": len(regions), "boundaries_as_stated": as_stated,
            "boundaries_shifted": shifted, "region_keys": " ".join(r["region_key"] for r in regions),
            "examples": "; ".join(examples)}


def check(snapshot: Snapshot) -> list[dict]:
    """One row per (entry, paper) whose statements name enough residues to judge."""
    conn = snapshot.conn
    proteins = {r["disprot_id"]: r for r in conn.execute(
        "SELECT disprot_id, acc, sequence FROM proteins WHERE obsolete = 0 OR obsolete IS NULL")}
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for r in conn.execute("SELECT region_key, disprot_id, start, end, reference_source, reference_id, statement_json "
                          "FROM regions WHERE (obsolete = 0 OR obsolete IS NULL) AND statement_json IS NOT NULL "
                          "ORDER BY disprot_id, start, region_key"):
        if r["disprot_id"] not in proteins:
            continue
        try:
            statements = json.loads(r["statement_json"])
        except json.JSONDecodeError:
            continue
        text = " ".join(s.get("text") or "" for s in statements if isinstance(s, dict))
        if text.strip():
            groups[(r["disprot_id"], f"{r['reference_source']}:{r['reference_id']}")].append(
                {"region_key": r["region_key"], "start": r["start"], "end": r["end"], "text": text})
    rows = []
    for (dp, reference), regions in groups.items():
        result = assess(proteins[dp]["sequence"] or "", regions)
        if result:
            rows.append({"disprot_id": dp, "acc": proteins[dp]["acc"], "reference": reference, **result})
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Find public DisProt regions that look like the paper's numbering "
                                                 "on a sequence that starts elsewhere.")
    parser.add_argument("--out", type=Path, default=OUT, help=f"CSV of candidates (default {OUT.relative_to(config.REPO_ROOT)})")
    args = parser.parse_args(argv)
    snapshot = Snapshot.open("public")
    rows = check(snapshot)
    keep = sorted((r for r in rows if r["verdict"] in ("paper_numbering", "unclear")),
                  key=lambda r: (r["verdict"] != "paper_numbering", r["chance"], r["disprot_id"]))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows({k: r[k] for k in FIELDS} for r in keep)
    paper = [r for r in rows if r["verdict"] == "paper_numbering"]
    print(json.dumps({
        "snapshot_built_at": snapshot.meta().get("built_at"),
        "entry_paper_pairs_checked": len(rows),
        "by_verdict": dict(Counter(r["verdict"] for r in rows)),
        "paper_numbering_regions": sum(r["regions"] for r in paper),
        "out": str(args.out),
    }, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""The curation gold set: DisProt public-release regions, grouped by the paper (PMID) they cite.

A paper enters the gold set when the public release has at least one region citing its PMID that
is not obsolete, is validated by a curator and has a statement (so a curator checked it against
the paper). Its gold is then every non-obsolete region citing that PMID in a non-obsolete entry,
validated or not, because all of them are DisProt's public answer for the paper. Regions in a
namespace the agent cannot produce (the 8 legacy "Interaction partner" regions) are left out.

Gold rows keep only what scoring needs (no curator names, no statements), so they can be frozen
in benchmarks/splits/curation_gold.csv from the public release alone.
"""

from __future__ import annotations

import csv
from collections import Counter
from pathlib import Path
from typing import Iterable

from disprot_curation.bench import terms
from disprot_curation.bench.match import Region, make_region

ELIGIBILITY = ("at least one public region citing the PMID that is not obsolete (nor in an obsolete "
               "entry), is validated and has a statement")

GOLD_COLUMNS = ["pmid", "acc", "disprot_id", "region_id", "region_key", "start", "end", "term_id",
                "term_name", "term_namespace", "disprot_namespace", "ec_id", "ec_name", "validated",
                "has_statement", "released"]

RECENT_YEAR = 2025  # "recent": published in or after this year, likely after model training cut-offs
# Bands chosen so each holds at least ~100 open-access gold papers, except the recent one.
YEAR_BANDS = ((None, 2012, "<=2012"), (2013, 2018, "2013-2018"), (2019, 2024, "2019-2024"),
              (2025, None, ">=2025"))
REGION_BANDS = ("1", "2-3", "4+")
STRATA = ("evidence_family", "n_regions_band", "has_function", "year_band", "recent")

_GOLD_SQL = """
SELECT r.* FROM regions r JOIN proteins p ON p.disprot_id = r.disprot_id
WHERE r.reference_source = 'pmid' AND r.obsolete = 0 AND p.obsolete = 0
"""


def _scorable(namespace: str | None) -> bool:
    return terms.group_of(namespace) is not None


def snapshot_gold_rows(snap, pmids: Iterable[str] | None = None) -> dict[str, list[dict]]:
    """Gold rows (GOLD_COLUMNS) per PMID from a snapshot, for all PMIDs or the given ones."""
    wanted = {str(p) for p in pmids} if pmids is not None else None
    out: dict[str, list[dict]] = {}
    for row in snap.conn.execute(_GOLD_SQL + ' ORDER BY r.reference_id, r.acc, r.start, r."end", r.region_key'):
        pmid = str(row["reference_id"] or "")
        if not pmid or (wanted is not None and pmid not in wanted) or not _scorable(row["term_namespace"]):
            continue
        out.setdefault(pmid, []).append({col: row[col] for col in GOLD_COLUMNS if col != "pmid"} | {"pmid": pmid})
    return out


def eligible_pmids(snap) -> set[str]:
    """PMIDs meeting ELIGIBILITY in this snapshot."""
    sql = _GOLD_SQL + " AND r.validated = 1 AND r.has_statement = 1"
    return {str(r["reference_id"]) for r in snap.conn.execute(sql)
            if r["reference_id"] and _scorable(r["term_namespace"])}


def all_referenced_pmids(snap) -> set[str]:
    """Every PMID any region cites, obsolete regions included (used to keep negatives clean)."""
    rows = snap.conn.execute("SELECT DISTINCT reference_id FROM regions WHERE reference_source = 'pmid'")
    return {str(r[0]) for r in rows if r[0]}


def to_region(row: dict) -> Region:
    """A gold row (from the snapshot or the frozen CSV) as a Region."""
    return make_region(
        key=row.get("region_key") or row.get("region_id"), pmid=row["pmid"], acc=row["acc"],
        start=row["start"], end=row["end"], term_id=row.get("term_id") or "",
        namespace=row.get("term_namespace") or "", ec_id=row.get("ec_id") or "",
        term_name=row.get("term_name") or "", ec_name=row.get("ec_name") or "",
        region_id=row.get("region_id") or "", validated=str(row.get("validated")) in ("1", "True", "true"),
    )


def write_gold_csv(path: Path, rows_by_pmid: dict[str, list[dict]], pmids: Iterable[str]) -> int:
    """Writes the gold rows of the given papers, sorted, and returns the number of rows."""
    rows = [r for p in sorted(set(pmids), key=int) for r in rows_by_pmid.get(p, [])]
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=GOLD_COLUMNS, lineterminator="\n")
        writer.writeheader()
        for r in rows:
            writer.writerow({c: r.get(c) if r.get(c) is not None else "" for c in GOLD_COLUMNS})
    return len(rows)


def read_gold_csv(path: Path) -> dict[str, list[Region]]:
    """Frozen gold: Regions per PMID."""
    out: dict[str, list[Region]] = {}
    with open(path, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            out.setdefault(row["pmid"], []).append(to_region(row))
    return out


# ── Strata ────────────────────────────────────────────────────────────────────────────────────

def year_band(year: int | None) -> str:
    if year is None:
        return "unknown"
    for lo, hi, name in YEAR_BANDS:
        if (lo is None or year >= lo) and (hi is None or year <= hi):
            return name
    return "unknown"


def region_band(n: int) -> str:
    return "1" if n <= 1 else "2-3" if n <= 3 else "4+"


def paper_evidence_family(regions: list[Region], vocab: terms.Vocab) -> str:
    """The paper's main kind of evidence: the most common coarse family among its structural
    (state and transition) gold regions, or among all its regions if it has none. Ties go to the
    first family in terms.EVIDENCE_STRATA (missing residues, NMR, CD, SAXS, other)."""
    structural = [r for r in regions if r.group in (terms.STATE_GROUP, "Structural transition")]
    counts = Counter(vocab.evidence_stratum(r.ec_id) for r in (structural or regions))
    if not counts:
        return "other"
    best = max(counts.values())
    return next(s for s in terms.EVIDENCE_STRATA if counts.get(s) == best)


def paper_strata(regions: list[Region], year: int | None, vocab: terms.Vocab) -> dict:
    """Strata columns of one paper (see docs/benchmarking.md)."""
    return {
        "evidence_family": paper_evidence_family(regions, vocab),
        "n_regions_band": region_band(len(regions)),
        "has_function": int(any(r.group == terms.FUNCTION_GROUP for r in regions)),
        "year_band": year_band(year),
        "recent": int(year is not None and year >= RECENT_YEAR),
        "n_gold_regions": len(regions),
        "n_gold_validated": sum(1 for r in regions if r.validated),
        "n_gold_proteins": len({r.acc for r in regions}),
    }

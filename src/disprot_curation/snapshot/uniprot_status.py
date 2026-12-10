"""Public DisProt entries whose UniProt accession UniProt has since deleted, demerged or merged.

Reads the local public snapshot only (never curator data) and asks UniProt's REST API about each
accession: first in batches (only active entries come back), then one by one for the rest, to
learn why. Writes one CSV row per affected DisProt entry and prints a summary.

    python -m disprot_curation.snapshot.uniprot_status
    python -m disprot_curation.snapshot.uniprot_status --out /tmp/check.csv
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import requests

from disprot_curation import config
from disprot_curation.snapshot.reader import Snapshot

UNIPROT = "https://rest.uniprot.org/uniprotkb"
BATCH = 250
OUT = config.REPO_ROOT / "docs" / "reports" / "uniprot-inactive-accessions.csv"
FIELDS = ("disprot_id", "acc", "name", "organism", "obsolete_in_disprot", "regions", "uniprot_status", "now_under")
HEADERS = {"User-Agent": config.USER_AGENT}


def active_accessions(accs: list[str], session=requests) -> set[str]:
    """The accessions UniProt returns as the primary accession of an active entry."""
    found: set[str] = set()
    for i in range(0, len(accs), BATCH):
        r = session.get(f"{UNIPROT}/accessions", params={"accessions": ",".join(accs[i:i + BATCH]),
                        "fields": "accession", "format": "json", "size": 500}, headers=HEADERS, timeout=120)
        r.raise_for_status()
        found |= {x["primaryAccession"] for x in r.json().get("results", [])}
    return found


def accession_status(acc: str, session=requests) -> tuple[str, list[str]]:
    """(DELETED, DEMERGED, MERGED or ACTIVE, the accessions the sequence now lives under)."""
    r = session.get(f"{UNIPROT}/{acc}", params={"format": "json"}, headers=HEADERS, timeout=60)
    r.raise_for_status()
    entry = r.json()
    reason = entry.get("inactiveReason") or {}
    if reason:
        return reason.get("inactiveReasonType") or "INACTIVE", list(reason.get("mergeDemergeTo") or [])
    primary = entry.get("primaryAccession")
    return ("MERGED", [primary]) if primary and primary != acc else ("ACTIVE", [])


def check(snapshot: Snapshot, session=requests) -> tuple[int, list[dict]]:
    """(proteins checked, one row per DisProt entry whose accession is no longer active)."""
    proteins = snapshot.conn.execute(
        "SELECT disprot_id, acc, name, organism, obsolete, n_regions FROM proteins ORDER BY disprot_id").fetchall()
    by_acc: dict[str, list] = {}
    for row in proteins:
        by_acc.setdefault(row["acc"].split("-")[0], []).append(row)  # an isoform lives in its entry
    found = active_accessions(sorted(by_acc), session)
    rows = []
    for acc in sorted(a for a in by_acc if a not in found):
        state, now = accession_status(acc, session)
        if state == "ACTIVE":
            continue
        for p in by_acc[acc]:
            rows.append({"disprot_id": p["disprot_id"], "acc": p["acc"], "name": p["name"], "organism": p["organism"],
                         "obsolete_in_disprot": bool(p["obsolete"]), "regions": p["n_regions"] or 0,
                         "uniprot_status": state, "now_under": " ".join(now)})
    return len(proteins), rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="List public DisProt entries whose UniProt accession is no longer active.")
    parser.add_argument("--out", type=Path, default=OUT, help=f"CSV to write (default {OUT.relative_to(config.REPO_ROOT)})")
    args = parser.parse_args(argv)
    snapshot = Snapshot.open("public")  # public release only: curator data is never sent anywhere
    n, rows = check(snapshot)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    live = [r for r in rows if not r["obsolete_in_disprot"]]
    print(json.dumps({
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "snapshot_built_at": snapshot.meta().get("built_at"),
        "proteins": n,
        "no_longer_active": len(rows),
        "by_status": dict(Counter(r["uniprot_status"] for r in rows)),
        "of_which_active_in_disprot": len(live),
        "their_regions": sum(r["regions"] for r in live),
        "out": str(args.out),
    }, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

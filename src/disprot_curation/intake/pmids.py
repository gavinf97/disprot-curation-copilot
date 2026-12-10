"""Import a plain list of PMIDs (text or CSV) into the queue, with metadata from Europe PMC.

    python -m disprot_curation.intake.pmids FILE [--column pmid]

A text file has one PMID per line (commas, spaces and 'PMID:' prefixes are fine, '#' starts a
comment). A CSV or TSV file is read from the column named `pmid` (any case), or the first column.
PMIDs that Europe PMC does not know yet are still queued, with empty metadata, and listed.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sys
from pathlib import Path

from disprot_curation.intake import queue as q
from disprot_curation.intake.epmc import fetch_pmids
from disprot_curation.intake.http import PoliteSession


def read_pmids(path: Path, column: str | None = None) -> list[str]:
    """PMIDs from a text, CSV or TSV file, in file order, without duplicates."""
    text = Path(path).read_text(encoding="utf-8-sig")
    values: list[str] = []
    if Path(path).suffix.lower() in (".csv", ".tsv"):
        delimiter = "\t" if Path(path).suffix.lower() == ".tsv" else ","
        rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
        if rows:
            header = [h.strip().lower() for h in rows[0]]
            wanted = (column or "pmid").lower()
            if wanted in header:
                idx = header.index(wanted)
                values = [r[idx] for r in rows[1:] if len(r) > idx]
            elif column:
                raise ValueError(f"No column {column!r} in {path}; columns are {rows[0]}")
            else:
                values = [r[0] for r in rows if r]  # no header: first column, header line skipped below
    else:
        for line in text.splitlines():
            line = line.split("#", 1)[0]
            values += [v for v in re.split(r"[\s,;]+", line) if v]
    out, seen = [], set()
    for value in values:
        pmid = q.normalise_pmid(value)
        if pmid and pmid not in seen:
            seen.add(pmid)
            out.append(pmid)
    return out


def import_pmids(conn, pmids: list[str], ref: str, session: PoliteSession | None = None) -> dict:
    records = fetch_pmids(pmids, session=session)
    n_new, not_found = 0, []
    for pmid in pmids:
        record = records.get(pmid)
        if record is None:
            not_found.append(pmid)
            record = {"pmid": pmid}
        n_new += int(q.upsert_metadata(conn, record, source="pmid_list"))
    q.record_import(conn, "pmid_list", ref, len(pmids), n_new, {"not_found_in_europe_pmc": not_found})
    conn.commit()
    return {"n": len(pmids), "n_new": n_new, "not_found": not_found}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Import a PMID list into the queue (metadata from Europe PMC).")
    parser.add_argument("file", type=Path)
    parser.add_argument("--column", default=None, help="CSV/TSV column holding the PMIDs (default: pmid)")
    parser.add_argument("--queue", type=Path, default=None, help="queue file (default data/queue/queue.sqlite)")
    args = parser.parse_args(argv)

    pmids = read_pmids(args.file, args.column)
    if not pmids:
        print(f"No PMIDs found in {args.file}.", file=sys.stderr)
        return 1
    with q.opened(args.queue) as conn:
        stats = import_pmids(conn, pmids, ref=args.file.name)
        print(f"{stats['n']} PMIDs read, {stats['n_new']} new in the queue.")
        if stats["not_found"]:
            print(f"Not in Europe PMC yet (queued without metadata): {', '.join(stats['not_found'])}")
        print("Queue stages:", json.dumps(q.stage_counts(conn)))
    return 0


if __name__ == "__main__":
    sys.exit(main())

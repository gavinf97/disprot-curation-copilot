"""Which UniProt entry is the paper's protein? Candidates for the curation agent.

Each candidate has the reviewed (Swiss-Prot) flag, organism, length and gene, and the DisProt id if
the public release already has an entry for that accession. Only the id: the agent must not see
DisProt's existing annotations while drafting (that would leak the benchmark answer).
"""

from __future__ import annotations

from disprot_curation.coords import uniprot
from disprot_curation.snapshot.reader import Snapshot

CANDIDATE_FIELDS = ("acc", "reviewed", "protein_name", "gene", "organism", "length")


def resolve_protein(query: str | None = None, organism: str | None = None, acc: str | None = None,
                    limit: int = 10) -> dict:
    """UniProt candidates for a protein name (search) or an accession (checked, with merges followed)."""
    out = {"query": query, "organism": organism, "acc": acc, "candidates": [], "notes": [],
           "disprot_checked": False}
    if acc:
        entry = uniprot.fetch_entry(acc)
        out["notes"] += entry["notes"]
        entries = [entry] if entry["acc"] else [uniprot.fetch_entry(a) for a in entry["replaced_by"]]
        out["candidates"] = [{k: e.get(k) for k in CANDIDATE_FIELDS} | {"uniprot_status": e["status"]}
                             for e in entries if e["acc"]]
    elif query:
        out["candidates"] = uniprot.search(query, organism, limit)
    else:
        raise ValueError("Give a protein name or an accession.")
    if not out["candidates"]:
        out["notes"].append("No UniProt entry found.")
    try:
        snap = Snapshot.open("public")
    except FileNotFoundError:
        out["notes"].append("No public DisProt snapshot here, so DisProt ids are not given.")
        return out
    out["disprot_checked"] = True
    for cand in out["candidates"]:
        row = snap.protein(cand["acc"])
        cand["disprot_id"] = row["disprot_id"] if row and row["acc"] == cand["acc"] and not row["obsolete"] else None
    return out

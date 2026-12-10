"""PDB residues without coordinates, for the sequence track on a draft card.

Read from the SIFTS files that coords/ has already saved under data/cache/sifts/. The review app
never downloads anything: an entry that is not in the cache (or is older than coords/ allows) is
listed as not cached, with no segments.
"""

from __future__ import annotations

import logging
import time

from disprot_curation import config
from disprot_curation.coords import sifts

log = logging.getLogger(__name__)

MOST = 3  # PDB entries looked up per draft


def cached(pdb: str) -> bool:
    """The entry's SIFTS file is saved and recent enough that coords/ will read it without downloading."""
    path = config.data_dir() / "cache" / "sifts" / f"{pdb}.xml.gz"
    # A day's margin, so the file cannot turn stale between this check and the read.
    return path.is_file() and time.time() - path.stat().st_mtime < (sifts.MAX_AGE_DAYS - 1) * 86400


def entries(draft: dict) -> list[tuple[str, str | None]]:
    """(PDB id, chain) to show: the structure of the coordinate check first, then cited PDB entries."""
    out: list[tuple[str, str | None]] = []
    given = ((draft.get("checks") or {}).get("coordinates") or {}).get("pdb")
    if isinstance(given, dict) and (given.get("pdb_id") or given.get("id")):
        out.append((str(given.get("pdb_id") or given.get("id")), str(given["chain"]) if given.get("chain") else None))
    for ref in (draft.get("region") or {}).get("cross_refs") or []:
        if isinstance(ref, dict) and str(ref.get("db", "")).upper() == "PDB" and ref.get("id"):
            out.append((str(ref["id"]), None))
    seen, unique = set(), []
    for raw, chain in out:
        try:
            pdb = sifts.normalise_pdb_id(raw)
        except ValueError:
            continue
        if pdb not in seen:
            seen.add(pdb)
            unique.append((pdb, chain))
    return unique[:MOST]


def unobserved(draft: dict) -> list[dict]:
    """For each PDB entry: {pdb_id, chain, cached, unobserved: [[start, end], ...]} in UniProt numbering."""
    acc = str((draft.get("protein") or {}).get("acc") or "")
    out = []
    for pdb, chain in entries(draft) if acc else []:
        item = {"pdb_id": pdb, "chain": chain, "cached": cached(pdb), "unobserved": []}
        if item["cached"]:
            try:
                found = sifts.unobserved_segments(pdb, acc, chain)
            except (RuntimeError, OSError, ValueError) as error:  # SiftsError; FetchError never (the file is cached)
                log.warning("could not read the cached SIFTS file of %s: %s", pdb, type(error).__name__)
                item["cached"] = False
            else:
                if chain:
                    chosen = next((c for c in found["chains"] if c["chain"] == chain), None)
                    item["unobserved"] = chosen["unobserved"] if chosen else []
                else:
                    item["unobserved"] = (found.get("all_chains") or {}).get("unobserved") or []
                item["mapped"] = bool(found["chains"])
        out.append(item)
    return out

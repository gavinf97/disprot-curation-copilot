"""Europe PMC metadata for benchmark papers: open-access status, licence, year and journal.

The curation benchmark only uses papers whose full text the agent may legally read: Europe PMC's
open-access subset with full-text XML (isOpenAccess = Y, inEPMC = Y, and a PMCID). Papers are
looked up with one batched search (resultType=core) per 100 PMIDs, GET only, and each answer is
cached in data/cache/europepmc/<pmid>.json with the date it was asked, so a rebuild does not ask
again and the manifest can say when Europe PMC was queried.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from disprot_curation import config

SEARCH_URL = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
BATCH = 100
OPEN_FULL_TEXT_RULE = "isOpenAccess = Y and inEPMC = Y and a PMCID (Europe PMC open-access subset, full-text XML)"


def cache_dir() -> Path:
    return config.data_dir() / "cache" / "europepmc"


def slim(record: dict) -> dict:
    """The fields the benchmark needs from one resultType=core record."""
    journal = ((record.get("journalInfo") or {}).get("journal") or {})
    return {
        "pmid": str(record.get("pmid") or record.get("id") or ""),
        "found": True,
        "pmcid": record.get("pmcid"),
        "doi": record.get("doi"),
        "title": record.get("title"),
        "isOpenAccess": record.get("isOpenAccess"),
        "inEPMC": record.get("inEPMC"),
        "inPMC": record.get("inPMC"),
        "hasPDF": record.get("hasPDF"),
        "license": record.get("license"),
        "pubYear": record.get("pubYear"),
        "firstPublicationDate": record.get("firstPublicationDate"),
        "journal": journal.get("title") or journal.get("medlineAbbreviation") or record.get("journalTitle"),
        "journal_abbrev": journal.get("isoabbreviation") or journal.get("medlineAbbreviation"),
        "pubTypes": list(((record.get("pubTypeList") or {}).get("pubType")) or []),
    }


def is_open_full_text(meta: dict | None) -> bool:
    """Open-access subset with full text in Europe PMC (see OPEN_FULL_TEXT_RULE)."""
    return bool(meta and meta.get("found") and meta.get("isOpenAccess") == "Y"
                and meta.get("inEPMC") == "Y" and meta.get("pmcid"))


def year_of(meta: dict | None) -> int | None:
    try:
        return int((meta or {}).get("pubYear"))
    except (TypeError, ValueError):
        return None


def _read_cache(pmid: str) -> dict | None:
    path = cache_dir() / f"{pmid}.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return None


def _write_cache(meta: dict) -> None:
    path = cache_dir() / f"{meta['pmid']}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def _search(session, pmids: list[str]) -> list[dict]:
    query = "(" + " OR ".join(f"EXT_ID:{p}" for p in pmids) + ") AND SRC:MED"
    params = {"query": query, "resultType": "core", "format": "json", "pageSize": 1000}
    data = session.get(SEARCH_URL, params=params).json()
    return list(((data.get("resultList") or {}).get("result")) or [])


def lookup(pmids: Iterable[str], refresh: bool = False, session=None, progress: bool = False) -> dict[str, dict]:
    """Metadata per PMID, from the cache or Europe PMC. Unknown PMIDs get {'found': False}."""
    wanted = sorted({str(p).strip() for p in pmids if str(p).strip().isdigit()}, key=int)
    out: dict[str, dict] = {}
    todo = []
    for pmid in wanted:
        cached = None if refresh else _read_cache(pmid)
        if cached is not None:
            out[pmid] = cached
        else:
            todo.append(pmid)
    if not todo:
        return out
    own = session is None
    if own:
        from disprot_curation.intake.http import PoliteSession  # GET only, allowlisted hosts, spaced
        session = PoliteSession()
    try:
        for i in range(0, len(todo), BATCH):
            batch = todo[i:i + BATCH]
            asked = datetime.now(timezone.utc).isoformat(timespec="seconds")
            found = {}
            for record in _search(session, batch):
                meta = slim(record)
                if meta["pmid"] in batch:
                    found[meta["pmid"]] = meta
            for pmid in batch:
                meta = found.get(pmid) or {"pmid": pmid, "found": False}
                meta["queried_at"] = asked
                _write_cache(meta)
                out[pmid] = meta
            if progress:
                print(f"Europe PMC: {min(i + BATCH, len(todo))}/{len(todo)} looked up", flush=True)
    finally:
        if own:
            session.close()
    return out


def query_dates(metas: Iterable[dict]) -> dict[str, str | None]:
    """First and last date Europe PMC was asked about these papers."""
    dates = sorted(m["queried_at"] for m in metas if m.get("queried_at"))
    return {"first": dates[0] if dates else None, "last": dates[-1] if dates else None}

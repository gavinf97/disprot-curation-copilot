"""Europe PMC metadata for PMIDs: title, abstract, journal, year, PMCID, DOI, open-access flag, dates.

Adapted from dome-ml-observatory-triage `src/dome_triage/ingest/epmc_client.py` (same author, MIT):
batched `EXT_ID` queries with cursorMark paging. One fix from there is kept on purpose: PMIDs are
not quoted, because `(EXT_ID:"123") AND SRC:MED` silently returns nothing for a one-id batch.

Each answer is cached as data/cache/epmc/pmid/<pmid>.json, including "not found" (retried after a
week), so a re-run makes no request for a PMID already seen.
"""

from __future__ import annotations

import html
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

from disprot_curation.intake import queue as q
from disprot_curation.intake.http import PoliteSession, cache_dir, write_atomic

SEARCH_URL = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
BATCH = 40  # ids per query, keeps the URL short
NOT_FOUND_TTL = timedelta(days=7)

_INLINE_TAGS = re.compile(r"</?(?:i|b|em|strong|u|sup|sub|sc|span)(?:\s[^<>]*)?/?>", re.IGNORECASE)
_OTHER_TAGS = re.compile(r"</?[A-Za-z][A-Za-z0-9-]*(?:\s[^<>]*)?/?>")
_SPACES = re.compile(r"\s+")


def plain_text(value: str | None) -> str:
    """Europe PMC titles and abstracts carry HTML, sometimes escaped (E&lt;sub&gt;2): return text.

    Entities are decoded first; only tag-shaped text is removed, so 'p < 0.05 and q > 1' survives.
    """
    if not value:
        return ""
    text = html.unescape(value)
    text = _INLINE_TAGS.sub("", text)
    text = _OTHER_TAGS.sub(" ", text)
    return _SPACES.sub(" ", text).strip()


def slim_result(result: dict) -> dict:
    """The fields intake, triage and the reports use, from one `resultType=core` search result."""
    journal = ((result.get("journalInfo") or {}).get("journal") or {})
    pub_types = (result.get("pubTypeList") or {}).get("pubType") or []
    if isinstance(pub_types, str):
        pub_types = [pub_types]
    year = str(result.get("pubYear") or "")
    return {
        "pmid": q.normalise_pmid(result.get("pmid") or result.get("id")),
        "title": plain_text(result.get("title")),
        "abstract": plain_text(result.get("abstractText")),
        "journal": journal.get("title") or result.get("journalTitle") or "",
        "journal_abbrev": journal.get("medlineAbbreviation") or journal.get("isoabbreviation") or "",
        "year": int(year) if year.isdigit() else None,
        "pmcid": result.get("pmcid") or None,
        "doi": result.get("doi") or None,
        "is_open_access": result.get("isOpenAccess") == "Y",
        "in_pmc": result.get("inPMC") == "Y",
        "has_pdf": result.get("hasPDF") == "Y",
        "first_publication_date": result.get("firstPublicationDate"),
        "date_of_creation": result.get("dateOfCreation"),  # close to PubMed's entry date
        "first_index_date": result.get("firstIndexDate"),
        "publication_types": list(pub_types),
        "language": result.get("language"),
    }


def _cache_path(pmid: str) -> Path:
    return cache_dir("epmc") / "pmid" / f"{pmid}.json"


def _read_cache(pmid: str) -> tuple[bool, dict | None] | None:
    """(found, record) from the cache, or None when absent or a stale 'not found'."""
    path = _cache_path(pmid)
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("found"):
        record = data["record"]
        for key in ("title", "abstract"):  # cleaning is idempotent; fixes records cached by older code
            record[key] = plain_text(record.get(key))
        return True, record
    fetched = datetime.fromisoformat(data.get("fetched_at", "1970-01-01T00:00:00+00:00"))
    if datetime.now(timezone.utc) - fetched > NOT_FOUND_TTL:
        return None
    return False, None


def _write_cache(pmid: str, record: dict | None) -> None:
    payload = {"pmid": pmid, "found": record is not None, "fetched_at": q.now_utc(), "record": record}
    write_atomic(_cache_path(pmid), json.dumps(payload, ensure_ascii=False).encode("utf-8"))


def _search_all(session: PoliteSession, query: str, page_size: int) -> list[dict]:
    out, cursor = [], "*"
    while True:
        params = {"query": query, "resultType": "core", "format": "json", "pageSize": page_size, "cursorMark": cursor}
        data = session.get(SEARCH_URL, params=params).json()
        results = (data.get("resultList") or {}).get("result") or []
        out += results
        nxt = data.get("nextCursorMark")
        if not results or not nxt or nxt == cursor or len(out) >= int(data.get("hitCount") or 0):
            return out
        cursor = nxt


def fetch_pmids(pmids: Iterable[str], session: PoliteSession | None = None, refresh: bool = False) -> dict[str, dict | None]:
    """{pmid: slim record, or None if Europe PMC has no MEDLINE record}. Cached; batched."""
    wanted = []
    seen = set()
    for raw in pmids:
        pmid = q.normalise_pmid(raw)
        if pmid and pmid not in seen:
            seen.add(pmid)
            wanted.append(pmid)
    out: dict[str, dict | None] = {}
    todo = []
    for pmid in wanted:
        cached = None if refresh else _read_cache(pmid)
        if cached is None:
            todo.append(pmid)
        else:
            out[pmid] = cached[1]
    if todo:
        session = session or PoliteSession()
        for i in range(0, len(todo), BATCH):
            chunk = todo[i:i + BATCH]
            query = "(" + " OR ".join(f"EXT_ID:{p}" for p in chunk) + ") AND SRC:MED"
            found = {}
            for result in _search_all(session, query, page_size=len(chunk)):
                record = slim_result(result)
                if record["pmid"] in chunk:
                    found[record["pmid"]] = record
            for pmid in chunk:
                _write_cache(pmid, found.get(pmid))
                out[pmid] = found.get(pmid)
    return out


def fill_queue_from_epmc(conn, pmids: Iterable[str], session: PoliteSession | None = None) -> dict:
    """Fills empty metadata (abstract, PMCID, DOI, open-access flag, ...) of papers already queued."""
    queued = [p for p in pmids if p and q.get_paper(conn, p) is not None]
    records = fetch_pmids(queued, session=session)
    found = added = 0
    for pmid, record in records.items():
        if record is None:
            continue
        found += 1
        had_abstract = bool(q.get_paper(conn, pmid)["abstract"])
        q.upsert_metadata(conn, record, source="pmid_list")
        added += int(not had_abstract and bool(record.get("abstract")))
    conn.commit()
    return {"asked": len(queued), "found": found, "abstracts_added": added}

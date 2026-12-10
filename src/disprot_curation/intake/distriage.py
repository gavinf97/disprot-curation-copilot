"""Import DisTriage's weekly ranked PMID lists into the queue.

DisTriage (SIBiLS, BiTeM group, HES-SO Geneva) scores each week's new MEDLINE records with a
fine-tuned PubMedBERT model and publishes the top ~1,000 as static JSON:

    https://triage.sibils.org/distriage_results/week/ids.txt          one week id per line
    https://triage.sibils.org/distriage_results/week/<week>.json      [{_id, score, document{...}, ...}]

A week id is '<monday>_<sunday>', e.g. '2026-11-30_2026-12-06'. Each document carries `_id` (the
PMID), `score` (0-1, sorted high to low), `document` (pmid, pmcid, doi, title, abstract, journal,
pubyear, publication_date, entrez_date, publication_types, ...), `annotations`, `stats`,
`relations` and `fulltext` (a flag). A week file is ~47 MB because of the annotations, so the
cache keeps only the fields listed in `slim_doc` (gzip, ~1 MB a week).

Invalid scores. The DisTriage API README says: "from 3 Aug to 26 Oct 2026 the worker ran a
generic sentiment model because the model variable and volume had been dropped from the Compose
file, and every score was capped at 0.5." What matters is which model *scored* a week, not which
dates the week covers, and the files show it directly (checked 2026-12-09):
  - the nine weeks 2026-08-17 .. 2026-10-11 (files written 26 Aug .. 14 Oct) have no score above
    0.5: capped;
  - the three weeks 2026-10-12 .. 2026-11-01 overlap the window, but their files were rewritten on
    7-8 Nov, after the fix, and their scores reach 0.998;
  - the file for 2026-07-27_2026-08-02 was written on 22 Sep, inside the window, yet its scores
    reach 0.998, which the capped model cannot produce.
So a week's scores are invalid when they show the symptom: no score above 0.5, or one value
throughout (checked when the week has at least 20 scores). For a smaller week the dates decide:
invalid if the file was written in 2026-08-03..2026-10-26, or, with no file date, if the week
overlaps that window. Date conflicts are kept as notes. The rank inside a week is kept either
way; only the score is distrusted.

    python -m disprot_curation.intake.distriage --weeks latest|all|<id>[,<id>...] [--limit N]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

from disprot_curation.intake import queue as q
from disprot_curation.intake.http import PoliteSession, cache_dir, read_json_gz, write_atomic, write_json_gz

BASE_URL = "https://triage.sibils.org/distriage_results/week"
INDEX_URL = f"{BASE_URL}/ids.txt"

INVALID_FROM = date(2026, 8, 3)
INVALID_TO = date(2026, 10, 26)
CAPPED_AT = 0.5
SOURCE_NOTE = ("DisTriage-api api/README.md: from 3 Aug to 26 Oct 2026 the worker ran a generic sentiment "
               "model and every score was capped at 0.5.")

CACHE_FORMAT = 1


@dataclass
class Week:
    """One week's list, slimmed, with where and when it came from."""

    week: str
    docs: list[dict]
    last_modified: str | None = None  # the server's Last-Modified, ISO UTC
    etag: str | None = None
    fetched_at: str | None = None
    raw_sha256: str | None = None
    raw_bytes: int | None = None
    validity: dict = field(default_factory=dict)

    @property
    def score_valid(self) -> bool:
        return bool(self.validity.get("score_valid"))


# ── week ids ──────────────────────────────────────────────────────────────────────────────────


def week_dates(week: str) -> tuple[date, date]:
    """'2026-11-30_2026-12-06' -> (date(2026, 11, 30), date(2026, 12, 6))."""
    start, end = week.strip().split("_")
    return date.fromisoformat(start), date.fromisoformat(end)


def parse_index(text: str) -> list[str]:
    """Week ids from ids.txt, oldest first, without duplicates or malformed lines."""
    weeks = set()
    for line in text.splitlines():
        line = line.strip()
        try:
            week_dates(line)
        except ValueError:
            continue
        weeks.add(line)
    return sorted(weeks, key=week_dates)


def list_weeks(session: PoliteSession | None = None, offline: bool = False) -> list[str]:
    """All published week ids, oldest first. Re-reads ids.txt unless offline (then the cached copy)."""
    path = cache_dir("distriage") / "ids.txt"
    if not offline:
        session = session or PoliteSession()
        text = session.get(INDEX_URL).text
        write_atomic(path, text.encode("utf-8"))
    elif not path.is_file():
        raise FileNotFoundError(f"No cached week index at {path}; run once without --offline.")
    return parse_index(path.read_text(encoding="utf-8"))


def missing_weeks(weeks: list[str]) -> list[str]:
    """Mondays between the first and last listed week that have no list."""
    if not weeks:
        return []
    starts = {week_dates(w)[0] for w in weeks}
    first, last = min(starts), max(starts)
    out, day = [], first
    while day <= last:
        if day not in starts:
            out.append(day.isoformat())
        day = date.fromordinal(day.toordinal() + 7)
    return out


# ── score validity ────────────────────────────────────────────────────────────────────────────


MIN_SCORES_TO_JUDGE = 20


def week_validity(week: str, last_modified: str | None, scores: list[float]) -> dict:
    """Decides whether a week's scores can be trusted. `reasons` invalidate; `notes` only inform."""
    reasons, notes = [], []
    file_day = date.fromisoformat(last_modified[:10]) if last_modified else None
    start, end = week_dates(week)
    overlaps = start <= INVALID_TO and end >= INVALID_FROM
    written_inside = file_day is not None and INVALID_FROM <= file_day <= INVALID_TO
    clean = [s for s in scores if s is not None]
    if len(clean) >= MIN_SCORES_TO_JUDGE:
        top = max(clean)
        if top <= CAPPED_AT + 1e-9:
            reasons.append(f"no score above {CAPPED_AT}: capped, the wrong-model symptom")
        elif len(set(round(s, 9) for s in clean)) == 1:
            reasons.append("every score is the same value")
        elif written_inside:
            notes.append(f"file written {file_day}, inside {INVALID_FROM}..{INVALID_TO}, but scores reach "
                         f"{top:.3f}, which the capped model cannot produce")
        elif overlaps:
            notes.append(f"week overlaps {INVALID_FROM}..{INVALID_TO}, but the file was written "
                         f"{file_day or 'on an unknown date'} and scores reach {top:.3f}")
    elif written_inside:
        reasons.append(f"file written {file_day}, inside {INVALID_FROM}..{INVALID_TO}")
    elif file_day is None and overlaps:
        reasons.append(f"file date unknown and the week overlaps {INVALID_FROM}..{INVALID_TO}")
    return {
        "score_valid": not reasons,
        "reasons": reasons,
        "notes": notes,
        "file_date": file_day.isoformat() if file_day else None,
        "n_scores": len(clean),
        "max_score": max(clean) if clean else None,
        "rule": SOURCE_NOTE,
    }


# ── fetching and parsing ──────────────────────────────────────────────────────────────────────


def _score(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _year(doc: dict) -> int | None:
    for key in ("pubyear", "publication_date"):
        text = str(doc.get(key) or "")[:4]
        if text.isdigit():
            return int(text)
    return None


def slim_doc(raw: dict, rank: int) -> dict:
    """The fields the queue and the reports use. Annotations, stats and relations are dropped."""
    doc = raw.get("document") or {}
    pmid = q.normalise_pmid(raw.get("_id") or doc.get("pmid"))
    return {
        "pmid": pmid,
        "rank": rank,
        "score": _score(raw.get("score")),
        "title": doc.get("title") or "",
        "abstract": doc.get("abstract") or "",
        "journal": doc.get("journal") or "",
        "journal_abbrev": doc.get("medline_ta") or "",
        "year": _year(doc),
        "publication_date": doc.get("publication_date") or None,
        "entrez_date": doc.get("entrez_date") or None,
        "pmcid": doc.get("pmcid") or None,
        "doi": doc.get("doi") or None,
        "language": doc.get("language") or None,
        "publication_types": list(doc.get("publication_types") or []),
        "document_type": (raw.get("interpreted") or {}).get("document_type"),
        "fulltext": bool(raw.get("fulltext")) and raw.get("fulltext") not in ("False", "false", "0"),
    }


def parse_week(raw_docs: list[dict]) -> list[dict]:
    """Slims a week's documents and ranks them by score (1 = best). Keeps one entry per PMID."""
    best: dict[str, tuple[int, dict]] = {}
    for position, raw in enumerate(raw_docs):
        if not isinstance(raw, dict):
            continue
        slim = slim_doc(raw, rank=0)
        if slim["pmid"] is None:
            continue
        held = best.get(slim["pmid"])
        if held is None or (slim["score"] or -1) > (held[1]["score"] or -1):
            best[slim["pmid"]] = (position, slim)
    ordered = sorted(best.values(), key=lambda pair: (-(pair[1]["score"] if pair[1]["score"] is not None else -1),
                                                      pair[0]))
    docs = []
    for rank, (_, slim) in enumerate(ordered, start=1):
        slim["rank"] = rank
        docs.append(slim)
    return docs


def _iso_http_date(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return parsedate_to_datetime(value).astimezone(timezone.utc).replace(microsecond=0).isoformat()
    except (TypeError, ValueError):
        return None


def week_cache_path(week: str) -> Path:
    return cache_dir("distriage") / "weeks" / f"{week}.json.gz"


def _load_cached(path: Path) -> Week | None:
    if not path.is_file():
        return None
    data = read_json_gz(path)
    if data.get("cache_format") != CACHE_FORMAT:
        return None
    # Validity is recomputed, so a change to the rule applies without downloading again.
    validity = week_validity(data["week"], data.get("last_modified"), [d["score"] for d in data["docs"]])
    return Week(week=data["week"], docs=data["docs"], last_modified=data.get("last_modified"), etag=data.get("etag"),
                fetched_at=data.get("fetched_at"), raw_sha256=data.get("raw_sha256"), raw_bytes=data.get("raw_bytes"),
                validity=validity)


def fetch_week(week: str, session: PoliteSession | None = None, refresh: bool = False, offline: bool = False) -> Week:
    """One week's list, from the cache when present. refresh: ask the server whether it changed."""
    week_dates(week)  # refuses a malformed id before any request
    path = week_cache_path(week)
    cached = _load_cached(path)
    if cached is not None and (offline or not refresh):
        return cached
    if offline:
        raise FileNotFoundError(f"Week {week} is not cached at {path}.")
    session = session or PoliteSession()
    headers = {"If-None-Match": cached.etag} if cached is not None and cached.etag else None
    resp = session.get(f"{BASE_URL}/{week}.json", headers=headers, ok_statuses=(200, 304))
    if resp.status_code == 304 and cached is not None:
        return cached
    body = resp.content
    raw_docs = json.loads(body)
    if not isinstance(raw_docs, list):
        raise ValueError(f"Week {week}: expected a JSON array, got {type(raw_docs).__name__}")
    docs = parse_week(raw_docs)
    out = Week(
        week=week,
        docs=docs,
        last_modified=_iso_http_date(resp.headers.get("Last-Modified")),
        etag=resp.headers.get("ETag"),
        fetched_at=q.now_utc(),
        raw_sha256=hashlib.sha256(body).hexdigest(),
        raw_bytes=len(body),
    )
    out.validity = week_validity(week, out.last_modified, [d["score"] for d in docs])
    write_json_gz(path, {"cache_format": CACHE_FORMAT, "week": week, "source_url": f"{BASE_URL}/{week}.json",
                         "last_modified": out.last_modified, "etag": out.etag, "fetched_at": out.fetched_at,
                         "raw_sha256": out.raw_sha256, "raw_bytes": out.raw_bytes, "validity": out.validity,
                         "docs": docs})
    return out


def resolve_weeks(spec: str, available: list[str]) -> list[str]:
    """'latest' | 'all' | comma-separated week ids -> week ids, oldest first."""
    spec = spec.strip()
    if spec == "all":
        return list(available)
    if spec == "latest":
        return available[-1:]
    wanted = [w.strip() for w in spec.split(",") if w.strip()]
    unknown = [w for w in wanted if w not in available]
    if unknown:
        raise ValueError(f"Unknown week id(s): {', '.join(unknown)}. Published weeks: {available[0]} .. {available[-1]}")
    return sorted(wanted, key=week_dates)


# ── import into the queue ─────────────────────────────────────────────────────────────────────


def import_week(conn, week: Week, limit: int | None = None) -> dict:
    """Adds a week's papers (top `limit` by rank) to the queue and records the listing on each."""
    docs = week.docs[:limit] if limit else week.docs
    n_new = 0
    for doc in docs:
        if q.upsert_metadata(conn, doc, source="distriage"):
            n_new += 1
        q.record_distriage_week(conn, doc["pmid"], week.week, doc["score"], doc["rank"], week.score_valid)
    q.record_import(conn, "distriage", week.week, len(docs), n_new, {
        "score_valid": week.score_valid, "validity_reasons": week.validity.get("reasons", []),
        "validity_notes": week.validity.get("notes", []), "last_modified": week.last_modified,
        "etag": week.etag, "raw_sha256": week.raw_sha256, "n_in_file": len(week.docs), "limit": limit,
    })
    conn.commit()
    return {"week": week.week, "n": len(docs), "n_new": n_new, "score_valid": week.score_valid,
            "reasons": week.validity.get("reasons", []), "notes": week.validity.get("notes", [])}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Import DisTriage weekly ranked PMID lists into the queue.")
    parser.add_argument("--weeks", default="latest", help="latest | all | week id(s), comma-separated")
    parser.add_argument("--limit", type=int, default=None, help="import only the top N papers of each week")
    parser.add_argument("--refresh", action="store_true", help="re-check cached weeks with the server")
    parser.add_argument("--offline", action="store_true", help="use only cached files")
    parser.add_argument("--epmc-fill", action="store_true",
                        help="fill missing abstracts and the open-access flag from Europe PMC")
    parser.add_argument("--queue", type=Path, default=None, help="queue file (default data/queue/queue.sqlite)")
    args = parser.parse_args(argv)

    session = PoliteSession()
    available = list_weeks(session, offline=args.offline)
    weeks = resolve_weeks(args.weeks, available)
    with q.opened(args.queue) as conn:
        imported = []
        for week_id in weeks:
            week = fetch_week(week_id, session, refresh=args.refresh, offline=args.offline)
            stats = import_week(conn, week, limit=args.limit)
            imported.append(stats)
            flag = "valid" if stats["score_valid"] else "INVALID scores: " + "; ".join(stats["reasons"])
            print(f"{week_id}: {stats['n']} papers ({stats['n_new']} new), {flag}")
            for note in stats["notes"]:
                print(f"  note: {note}")
        if args.epmc_fill:
            from disprot_curation.intake.epmc import fill_queue_from_epmc

            pmids = sorted({d["pmid"] for w in weeks for d in fetch_week(w, session, offline=True).docs[:args.limit]})
            filled = fill_queue_from_epmc(conn, pmids, session=session)
            print(f"Europe PMC: {filled['found']} of {filled['asked']} found, {filled['abstracts_added']} abstracts added")
        print("Queue stages:", json.dumps(q.stage_counts(conn)))
    return 0


if __name__ == "__main__":
    sys.exit(main())

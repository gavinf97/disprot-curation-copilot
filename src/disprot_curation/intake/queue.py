"""The paper queue: one local SQLite file, data/queue/queue.sqlite, that every later step reads.

Intake adds papers (from DisTriage weekly lists or a plain PMID list), triage writes the model's
label back, and the review app reads the `papers` table read-only. The schema below is a contract:
columns may be added, but never renamed, removed or given a new meaning without raising
SCHEMA_VERSION and saying so in docs/triage.md.

Readers should open the file read-only:
    sqlite3.connect(f"file:{queue_path()}?mode=ro", uri=True)
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Iterator

from disprot_curation import config

SCHEMA_VERSION = 1

# The life of a paper, in order. Intake sets `new`; triage moves `new` to `triaged`; later steps
# (papers, drafting, review, hand-off) own the rest. A step never moves a paper backwards.
STAGES = ("new", "triaged", "needs_pdf", "ready", "drafted", "reviewed", "exported")

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS papers (
  pmid                TEXT PRIMARY KEY,      -- PubMed id, digits only
  title               TEXT,
  abstract            TEXT,                  -- '' when the source had none
  journal             TEXT,
  year                INTEGER,               -- publication year
  pmcid               TEXT,                  -- 'PMC...' or NULL
  doi                 TEXT,
  is_open_access      INTEGER,               -- 1/0 from Europe PMC; NULL = not checked
  source              TEXT NOT NULL,         -- how the paper first arrived: 'distriage' | 'pmid_list'
  first_seen_week     TEXT,                  -- first DisTriage week that listed it, e.g. '2026-11-30_2026-12-06'
  distriage_score     REAL,                  -- highest score from weeks with valid scores; if it was only
                                             -- seen in invalid weeks, the highest invalid score
  distriage_rank      INTEGER,               -- best rank (1 = top of the week) matching distriage_score
  distriage_weeks     TEXT NOT NULL DEFAULT '[]',  -- JSON list of {week, score, rank, score_valid}
  score_valid         INTEGER,               -- 1: distriage_score comes from a valid week; 0: only invalid
                                             -- weeks (see intake/distriage.py); NULL: not from DisTriage
  stage               TEXT NOT NULL DEFAULT 'new',
  llm_label           TEXT,                  -- curatable_experimental | structure_only_missing_residues |
                                             -- prediction_only | not_relevant | undeterminable
  llm_reason          TEXT,                  -- one-line rationale from the model
  llm_model           TEXT,                  -- model id that gave llm_label
  llm_prompt_version  TEXT,
  llm_criteria_sha256 TEXT,                  -- sha256 of criteria/TRIAGE_CRITERIA.md used
  llm_protein_hint    TEXT,
  llm_organism_hint   TEXT,
  llm_method_hint     TEXT,
  llm_triaged_at      TEXT,                  -- UTC ISO time of the triage event
  added_at            TEXT NOT NULL,         -- UTC ISO time the row was created
  updated_at          TEXT NOT NULL          -- UTC ISO time of the last change
);
CREATE INDEX IF NOT EXISTS papers_stage ON papers(stage);
CREATE INDEX IF NOT EXISTS papers_score ON papers(score_valid, distriage_score);

-- One row per import (a DisTriage week or a PMID file), for provenance.
CREATE TABLE IF NOT EXISTS imports (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  source       TEXT NOT NULL,                -- 'distriage' | 'pmid_list'
  ref          TEXT NOT NULL,                -- week id or file name
  n_items      INTEGER NOT NULL,
  n_new        INTEGER NOT NULL,
  imported_at  TEXT NOT NULL,
  details      TEXT NOT NULL DEFAULT '{}'    -- JSON: score validity, file date, sha256, ...
);
"""

PAPER_COLUMNS = (
    "pmid", "title", "abstract", "journal", "year", "pmcid", "doi", "is_open_access", "source",
    "first_seen_week", "distriage_score", "distriage_rank", "distriage_weeks", "score_valid", "stage",
    "llm_label", "llm_reason", "llm_model", "llm_prompt_version", "llm_criteria_sha256",
    "llm_protein_hint", "llm_organism_hint", "llm_method_hint", "llm_triaged_at", "added_at", "updated_at",
)

# Metadata fields a later source may fill when the stored value is empty.
_METADATA = ("title", "abstract", "journal", "year", "pmcid", "doi", "is_open_access")


def queue_path() -> Path:
    return config.data_dir() / "queue" / "queue.sqlite"


def now_utc() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def connect(path: Path | None = None) -> sqlite3.Connection:
    """Opens (and creates if needed) the queue for writing. WAL lets the review app read meanwhile."""
    path = Path(path or queue_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    if row is None:
        conn.execute("INSERT INTO meta VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
        conn.commit()
    elif int(row[0]) != SCHEMA_VERSION:
        raise RuntimeError(f"{path} has queue schema {row[0]}, this code expects {SCHEMA_VERSION}.")
    return conn


def connect_readonly(path: Path | None = None) -> sqlite3.Connection:
    path = Path(path or queue_path())
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


@contextmanager
def opened(path: Path | None = None) -> Iterator[sqlite3.Connection]:
    conn = connect(path)
    try:
        yield conn
    finally:
        conn.close()


def normalise_pmid(value) -> str | None:
    """'PMID: 123', ' 123 ', 123 -> '123'; anything without digits only -> None."""
    if value is None:
        return None
    text = str(value).strip()
    for prefix in ("pmid:", "pmid", "pubmed:"):
        if text.lower().startswith(prefix):
            text = text[len(prefix):].strip()
    if text.endswith(".0"):  # a PMID read from a spreadsheet as a float
        text = text[:-2]
    return text if text.isdigit() and int(text) > 0 else None


def _clean(value):
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return value


def get_paper(conn: sqlite3.Connection, pmid: str) -> dict | None:
    row = conn.execute("SELECT * FROM papers WHERE pmid = ?", (str(pmid),)).fetchone()
    if row is None:
        return None
    out = dict(row)
    out["distriage_weeks"] = json.loads(out["distriage_weeks"] or "[]")
    return out


def upsert_metadata(conn: sqlite3.Connection, paper: dict, source: str) -> bool:
    """Adds a paper or fills its empty metadata fields. Returns True if the row is new.

    Never overwrites a stored non-empty value, never touches stage, scores or triage fields.
    """
    pmid = normalise_pmid(paper.get("pmid"))
    if pmid is None:
        raise ValueError(f"Not a PMID: {paper.get('pmid')!r}")
    now = now_utc()
    existing = conn.execute("SELECT * FROM papers WHERE pmid = ?", (pmid,)).fetchone()
    values = {k: _clean(paper.get(k)) for k in _METADATA}
    if values["year"] is not None:
        try:
            values["year"] = int(str(values["year"])[:4])
        except ValueError:
            values["year"] = None
    if values["is_open_access"] is not None:
        values["is_open_access"] = 1 if values["is_open_access"] in (1, True, "Y", "y", "1", "true") else 0
    if existing is None:
        conn.execute(
            f"INSERT INTO papers (pmid, {', '.join(_METADATA)}, source, stage, added_at, updated_at) "
            f"VALUES (?, {', '.join('?' for _ in _METADATA)}, ?, 'new', ?, ?)",
            (pmid, *[values[k] for k in _METADATA], source, now, now),
        )
        return True
    updates = {k: v for k, v in values.items() if v is not None and existing[k] in (None, "")}
    if updates:
        sets = ", ".join(f"{k} = ?" for k in updates)
        conn.execute(f"UPDATE papers SET {sets}, updated_at = ? WHERE pmid = ?", (*updates.values(), now, pmid))
    return False


def record_distriage_week(conn: sqlite3.Connection, pmid: str, week: str, score: float | None, rank: int | None,
                          score_valid: bool) -> None:
    """Adds one week's listing to a paper and recomputes its best score, rank and validity."""
    row = conn.execute("SELECT distriage_weeks, first_seen_week FROM papers WHERE pmid = ?", (pmid,)).fetchone()
    if row is None:
        raise KeyError(f"PMID {pmid} is not in the queue; add its metadata first.")
    weeks = [w for w in json.loads(row["distriage_weeks"] or "[]") if w.get("week") != week]
    weeks.append({"week": week, "score": score, "rank": rank, "score_valid": bool(score_valid)})
    weeks.sort(key=lambda w: w["week"])
    best = best_listing(weeks)
    first = min(w["week"] for w in weeks)
    conn.execute(
        "UPDATE papers SET distriage_weeks = ?, distriage_score = ?, distriage_rank = ?, score_valid = ?, "
        "first_seen_week = ?, updated_at = ? WHERE pmid = ?",
        (json.dumps(weeks), best["score"] if best else None, best["rank"] if best else None,
         (1 if best["score_valid"] else 0) if best else None, first, now_utc(), pmid),
    )


def best_listing(weeks: list[dict]) -> dict | None:
    """The listing that sets distriage_score: highest valid score, else highest invalid score."""
    scored = [w for w in weeks if w.get("score") is not None]
    valid = [w for w in scored if w.get("score_valid")]
    pool = valid or scored
    if not pool:
        return None
    return max(pool, key=lambda w: (w["score"], -(w.get("rank") or 10**9)))


def record_import(conn: sqlite3.Connection, source: str, ref: str, n_items: int, n_new: int, details: dict) -> None:
    conn.execute(
        "INSERT INTO imports (source, ref, n_items, n_new, imported_at, details) VALUES (?, ?, ?, ?, ?, ?)",
        (source, ref, n_items, n_new, now_utc(), json.dumps(details, sort_keys=True)),
    )


def set_triage(conn: sqlite3.Connection, event: dict) -> None:
    """Writes one triage event's result to the paper. Moves stage `new` to `triaged`, never back."""
    conn.execute(
        "UPDATE papers SET llm_label = ?, llm_reason = ?, llm_model = ?, llm_prompt_version = ?, "
        "llm_criteria_sha256 = ?, llm_protein_hint = ?, llm_organism_hint = ?, llm_method_hint = ?, "
        "llm_triaged_at = ?, stage = CASE WHEN stage = 'new' THEN 'triaged' ELSE stage END, updated_at = ? "
        "WHERE pmid = ?",
        (event["classification"], event.get("rationale"), event["model"], event["prompt_version"],
         event["criteria_sha256"], event.get("protein_hint"), event.get("organism_hint"), event.get("method_hint"),
         event.get("timestamp"), now_utc(), str(event["pmid"])),
    )


def select_papers(conn: sqlite3.Connection, stage: str | None = "new", limit: int | None = None,
                  pmids: Iterable[str] | None = None, require_abstract: bool = False) -> list[dict]:
    """Papers to work on, best DisTriage score first (valid scores before invalid, then unscored)."""
    sql = "SELECT * FROM papers WHERE 1=1"
    params: list = []
    if stage:
        sql += " AND stage = ?"
        params.append(stage)
    if require_abstract:
        sql += " AND abstract IS NOT NULL AND abstract != ''"
    wanted = [p for p in (normalise_pmid(x) for x in (pmids or [])) if p]
    if pmids is not None:
        sql += f" AND pmid IN ({', '.join('?' for _ in wanted) or 'NULL'})"
        params += wanted
    sql += (" ORDER BY COALESCE(score_valid, -1) DESC, COALESCE(distriage_score, -1) DESC, "
            "added_at, CAST(pmid AS INTEGER) DESC")
    if limit:
        sql += " LIMIT ?"
        params.append(int(limit))
    return [dict(r) for r in conn.execute(sql, params)]


def stage_counts(conn: sqlite3.Connection) -> dict[str, int]:
    return {r[0]: r[1] for r in conn.execute("SELECT stage, COUNT(*) FROM papers GROUP BY stage")}

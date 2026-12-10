"""The paper queue (data/queue/queue.sqlite, table `papers`), read-only. The app works without it.

intake/queue.py owns this file and its columns; here only the columns that exist are used.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from disprot_curation.intake.queue import queue_path as _intake_queue_path

SHOWN = ("pmid", "title", "journal", "year", "pmcid", "doi", "is_open_access", "source", "first_seen_week",
         "distriage_score", "distriage_rank", "score_valid", "stage", "llm_label", "llm_reason", "llm_model",
         "llm_triaged_at", "added_at")


def queue_path() -> Path:
    return _intake_queue_path()


class Queue:
    """Opened read-only for each query, so the triage module can keep writing."""

    def __init__(self, path: Path) -> None:
        self.path = path
        with closing(self._connect()) as conn:
            self.columns = {r[1] for r in conn.execute("PRAGMA table_info(papers)")}
        if "pmid" not in self.columns:
            raise sqlite3.DatabaseError("The queue has no papers table with a pmid column.")

    @classmethod
    def open(cls) -> "Queue | None":
        path = queue_path()
        if not path.is_file():
            return None
        try:
            return cls(path)
        except sqlite3.Error:
            return None

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, timeout=5)
        conn.row_factory = sqlite3.Row
        return conn

    def _select(self) -> str:
        cols = [c for c in SHOWN if c in self.columns]
        return "SELECT " + ", ".join(f'"{c}"' for c in cols) + " FROM papers"

    def _where(self, q: str | None, stage: str | None, extra: list[str] | None = None) -> tuple[str, list]:
        parts, params = list(extra or []), []
        if q:
            q = q.strip()
            if q.isdigit():
                parts.append("CAST(pmid AS TEXT) = ?")
                params.append(q)
            elif "title" in self.columns:
                parts.append("lower(title) LIKE ?")
                params.append(f"%{q.lower()}%")
        if stage and "stage" in self.columns:
            parts.append("stage = ?")
            params.append(stage)
        return (" WHERE " + " AND ".join(parts)) if parts else "", params

    def stages(self) -> dict[str, int]:
        if "stage" not in self.columns:
            return {}
        with closing(self._connect()) as conn:
            rows = conn.execute("SELECT COALESCE(stage, 'unknown'), COUNT(*) FROM papers GROUP BY 1 ORDER BY 2 DESC")
            return {str(r[0]): r[1] for r in rows}

    def _order(self) -> str:
        return ' ORDER BY distriage_score DESC, pmid DESC' if "distriage_score" in self.columns else " ORDER BY pmid DESC"

    def papers(self, q: str | None = None, stage: str | None = None, limit: int = 200) -> tuple[list[dict], int]:
        """Matching papers (at most `limit`) and how many match in all."""
        where, params = self._where(q, stage)
        with closing(self._connect()) as conn:
            total = conn.execute("SELECT COUNT(*) FROM papers" + where, params).fetchone()[0]
            rows = conn.execute(self._select() + where + self._order() + " LIMIT ?", params + [limit])
            return [_row(r) for r in rows], total

    def triaged(self, q: str | None = None, label: str | None = None, limit: int = 300) -> tuple[list[dict], int]:
        """Papers with a model triage label."""
        if "llm_label" not in self.columns:
            return [], 0
        extra = ["llm_label IS NOT NULL AND llm_label != ''"]
        where, params = self._where(q, None, extra)
        if label:
            where += " AND llm_label = ?"
            params.append(label)
        with closing(self._connect()) as conn:
            total = conn.execute("SELECT COUNT(*) FROM papers" + where, params).fetchone()[0]
            rows = conn.execute(self._select() + where + self._order() + " LIMIT ?", params + [limit])
            return [_row(r) for r in rows], total

    def labels(self) -> list[str]:
        if "llm_label" not in self.columns:
            return []
        with closing(self._connect()) as conn:
            rows = conn.execute("SELECT DISTINCT llm_label FROM papers WHERE llm_label IS NOT NULL ORDER BY 1")
            return [str(r[0]) for r in rows if r[0]]

    def get(self, pmid: str) -> dict | None:
        with closing(self._connect()) as conn:
            row = conn.execute(self._select() + " WHERE CAST(pmid AS TEXT) = ?", (str(pmid),)).fetchone()
            return _row(row) if row else None

    def get_many(self, pmids: list[str]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        with closing(self._connect()) as conn:
            for i in range(0, len(pmids), 500):
                chunk = pmids[i:i + 500]
                marks = ", ".join("?" for _ in chunk)
                for row in conn.execute(self._select() + f" WHERE CAST(pmid AS TEXT) IN ({marks})", chunk):
                    item = _row(row)
                    out[item["pmid"]] = item
        return out


def _row(row: sqlite3.Row) -> dict:
    out = dict(row)
    out["pmid"] = str(out.get("pmid"))
    if "score_valid" in out and out["score_valid"] is not None:
        out["score_valid"] = bool(out["score_valid"])
    return out

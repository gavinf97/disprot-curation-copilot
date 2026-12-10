"""The review log: every curator action, appended to data/review/review.sqlite and never changed.

Events are the only record of review. The current state of a draft, a suggestion or a triage
decision is derived from them (state.py), so every decision can be traced back. Triggers in the
database refuse any UPDATE or DELETE of an event.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from disprot_curation import config

ACTIONS: dict[str, tuple[str, ...]] = {
    "draft": ("quote_opened", "accepted", "edited", "rejected", "reopened"),
    "suggestion": ("suggestion_applied", "suggestion_dismissed", "reopened"),
    "triage": ("triage_accept", "triage_override", "reopened"),
}
ALL_ACTIONS = sorted({a for actions in ACTIONS.values() for a in actions})

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS events (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  at           TEXT NOT NULL,
  curator_json TEXT NOT NULL,
  object_type  TEXT NOT NULL CHECK (object_type IN ({", ".join(repr(t) for t in ACTIONS)})),
  object_id    TEXT NOT NULL,
  action       TEXT NOT NULL CHECK (action IN ({", ".join(repr(a) for a in ALL_ACTIONS)})),
  before_json  TEXT,
  after_json   TEXT,
  note         TEXT
);
CREATE INDEX IF NOT EXISTS events_object ON events (object_type, object_id, id);
CREATE TRIGGER IF NOT EXISTS events_never_updated BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'review events are append-only'); END;
CREATE TRIGGER IF NOT EXISTS events_never_deleted BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT, 'review events are append-only'); END;
-- The last decision on each object. Opening a quote is not a decision.
CREATE VIEW IF NOT EXISTS current_decisions AS
SELECT e.* FROM events e
JOIN (SELECT object_type, object_id, MAX(id) AS id FROM events
      WHERE action != 'quote_opened' GROUP BY object_type, object_id) last ON e.id = last.id;
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _dump(value: Any) -> str | None:
    return None if value is None else json.dumps(value, ensure_ascii=False, sort_keys=True)


def _event(row: sqlite3.Row) -> dict:
    out = dict(row)
    for key in ("curator_json", "before_json", "after_json"):
        raw = out.pop(key)
        out[key.removesuffix("_json")] = json.loads(raw) if raw else None
    return out


class Store:
    """data/review/review.sqlite, or another path for tests."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path or config.review_db_path())
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn:
            conn.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def append(self, object_type: str, object_id: str, action: str, curator: dict, *,
               before: Any = None, after: Any = None, note: str | None = None) -> dict:
        """Adds one event and returns it. The only way anything is written."""
        if action not in ACTIONS.get(object_type, ()):
            raise ValueError(f"{action} is not an action on a {object_type}")
        if not object_id:
            raise ValueError("object_id is empty")
        row = (now(), _dump(curator or {}), object_type, object_id, action, _dump(before), _dump(after),
               note or None)
        with closing(self._connect()) as conn, conn:
            cur = conn.execute(
                "INSERT INTO events (at, curator_json, object_type, object_id, action, before_json, "
                "after_json, note) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", row)
            event_id = cur.lastrowid
            return _event(conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone())

    def events(self, object_type: str | None = None, object_ids: Iterable[str] | None = None) -> list[dict]:
        """Events in the order they happened, optionally for some objects only."""
        sql, params = "SELECT * FROM events WHERE 1=1", []
        if object_type:
            sql += " AND object_type = ?"
            params.append(object_type)
        with closing(self._connect()) as conn:
            if object_ids is None:
                return [_event(r) for r in conn.execute(sql + " ORDER BY id", params)]
            ids = list(dict.fromkeys(object_ids))
            out: list[dict] = []
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                marks = ", ".join("?" for _ in chunk)
                out += [_event(r) for r in conn.execute(
                    f"{sql} AND object_id IN ({marks}) ORDER BY id", params + chunk)]
            return sorted(out, key=lambda e: e["id"])

    def by_object(self, object_type: str, object_ids: Iterable[str] | None = None) -> dict[str, list[dict]]:
        out: dict[str, list[dict]] = {}
        for event in self.events(object_type, object_ids):
            out.setdefault(event["object_id"], []).append(event)
        return out

    def current_decisions(self, object_type: str) -> dict[str, dict]:
        """The last decision on each object of a type (from the current_decisions view)."""
        with closing(self._connect()) as conn:
            rows = conn.execute("SELECT * FROM current_decisions WHERE object_type = ?", (object_type,))
            return {r["object_id"]: _event(r) for r in rows}

"""Read-only access to a snapshot file (see schema.sql). Every consumer goes through here.

    from disprot_curation.snapshot.reader import Snapshot
    snap = Snapshot.open("best")          # curator snapshot if present, else public
    snap.regions_for_reference("pmid", "26937551")
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from disprot_curation import config


@dataclass
class Snapshot:
    path: Path
    conn: sqlite3.Connection

    @classmethod
    def open(cls, kind: str = "best", path: Path | None = None) -> "Snapshot":
        """kind: curator, public or best (curator if built, else public). Opened read-only."""
        if path is None:
            if kind == "curator":
                path = config.curator_snapshot_path()
            elif kind == "public":
                path = config.public_snapshot_path()
            elif kind == "best":
                cur = config.curator_snapshot_path()
                path = cur if cur.is_file() else config.public_snapshot_path()
            else:
                raise ValueError(f"Unknown snapshot kind {kind}")
        path = Path(path)
        if not path.is_file():
            raise FileNotFoundError(
                f"No snapshot at {path}. Build one: python -m disprot_curation.snapshot.public_api && "
                "python -m disprot_curation.snapshot.build public --raw data/snapshot/raw/public-current"
            )
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return cls(path=path, conn=conn)

    # ── meta ──────────────────────────────────────────────────────────────────────────────────
    def meta(self) -> dict:
        out = {}
        for row in self.conn.execute("SELECT key, value FROM meta"):
            try:
                out[row["key"]] = json.loads(row["value"])
            except (TypeError, ValueError):
                out[row["key"]] = row["value"]
        return out

    @property
    def kind(self) -> str:
        return str(self.meta().get("kind", "unknown"))

    # ── proteins and regions ──────────────────────────────────────────────────────────────────
    @staticmethod
    def acc_variants(acc: str) -> list[str]:
        """'P12345' and 'P12345-1' (the canonical isoform) name the same sequence; DisProt's
        curator collection often uses the suffix, the public release mostly does not. Other
        isoforms ('P12345-2') are matched only exactly."""
        acc = acc.strip()
        base, _, isoform = acc.partition("-")
        return [base, f"{base}-1"] if isoform in ("", "1") else [acc]

    def protein(self, acc_or_id: str) -> dict | None:
        accs = self.acc_variants(acc_or_id)
        row = self.conn.execute(
            f"SELECT * FROM proteins WHERE acc IN ({','.join('?' * len(accs))}) OR disprot_id = ? "
            "ORDER BY obsolete LIMIT 1",
            (*accs, acc_or_id.strip()),
        ).fetchone()
        return dict(row) if row else None

    def regions_for_acc(self, acc: str, include_obsolete: bool = False) -> list[dict]:
        accs = self.acc_variants(acc)
        sql = f"SELECT * FROM regions WHERE acc IN ({','.join('?' * len(accs))})"
        sql += "" if include_obsolete else " AND obsolete = 0"
        return [_region(r) for r in self.conn.execute(sql + ' ORDER BY start, "end"', accs)]

    def regions_for_reference(self, source: str, ref_id: str, include_obsolete: bool = False) -> list[dict]:
        sql = "SELECT * FROM regions WHERE reference_source = ? AND reference_id = ?"
        sql += "" if include_obsolete else " AND obsolete = 0"
        return [_region(r) for r in self.conn.execute(sql + " ORDER BY acc, start", (source.lower(), str(ref_id)))]

    def has_reference(self, pmid: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM regions WHERE reference_source = 'pmid' AND reference_id = ? LIMIT 1", (str(pmid),)
        ).fetchone()
        return row is not None

    def pmids(self, include_obsolete: bool = False) -> set[str]:
        sql = "SELECT DISTINCT reference_id FROM regions WHERE reference_source = 'pmid'"
        sql += "" if include_obsolete else " AND obsolete = 0"
        return {r[0] for r in self.conn.execute(sql) if r[0]}

    # ── terms ─────────────────────────────────────────────────────────────────────────────────
    def term(self, term_id: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM terms WHERE term_id = ?", (term_id,)).fetchone()
        return dict(row) if row else None

    def search_terms(self, query: str, ontology: str | None = None, namespace: str | None = None,
                     limit: int = 20, curation_interface_only: bool = True) -> list[dict]:
        """Case-insensitive search on id and name, most-used first. Plain LIKE: the lists are small."""
        words = [w for w in query.lower().split() if w]
        sql = "SELECT * FROM terms WHERE 1=1"
        params: list = []
        for w in words:
            sql += " AND (lower(term_name) LIKE ? OR lower(term_id) LIKE ?)"
            params += [f"%{w}%", f"%{w}%"]
        if ontology:
            sql += " AND upper(term_ontology) = ?"
            params.append(ontology.upper())
        if namespace:
            sql += " AND term_namespace = ?"
            params.append(namespace)
        if curation_interface_only:
            sql += " AND COALESCE(on_curation_interface, accessible_by_curators, 1) = 1"
        sql += " ORDER BY n_regions DESC, length(term_name) LIMIT ?"
        params.append(limit)
        return [dict(r) for r in self.conn.execute(sql, params)]


def _region(row: sqlite3.Row) -> dict:
    out = dict(row)
    for key in ("statement_json", "cross_refs_json", "confidence_json"):
        out[key.removesuffix("_json")] = json.loads(out.pop(key) or "[]")
    out["raw"] = json.loads(out.pop("raw_json") or "{}")
    return out

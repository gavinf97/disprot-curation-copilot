"""Builds a snapshot SQLite file from exported DisProt JSON.

Two inputs, one schema (schema.sql):

* ``curator``: the files written by export_moros.py (one JSON document per line, MongoDB
  extended JSON), from the live curator collection.
* ``public``: the files written by public_api.py, from the public release at disprot.org/api.

Usage::

    python -m disprot_curation.snapshot.build curator --raw data/snapshot/raw/curator-<date>
    python -m disprot_curation.snapshot.build public  --raw data/snapshot/raw/public-<release>

The output replaces data/snapshot/<kind>.sqlite atomically (written to a temporary file first).
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import tempfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

from disprot_curation import config

SCHEMA = Path(__file__).with_name("schema.sql")


# ── MongoDB extended JSON ─────────────────────────────────────────────────────────────────────

def plain(value: Any) -> Any:
    """Turns MongoDB extended JSON ($oid, $date, $numberLong, ...) into plain JSON values."""
    if isinstance(value, dict):
        if len(value) == 1:
            (key, inner), = value.items()
            if key == "$oid":
                return str(inner)
            if key == "$date":
                if isinstance(inner, dict) and "$numberLong" in inner:
                    ms = int(inner["$numberLong"])
                    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat()
                return str(inner)
            if key in ("$numberLong", "$numberInt"):
                return int(inner)
            if key == "$numberDouble":
                return float(inner)
            if key == "$numberDecimal":
                return float(inner)
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [plain(v) for v in value]
    return value


def read_json_lines(path: Path) -> Iterator[dict]:
    """mongoexport writes one document per line. A JSON array file is also accepted."""
    with open(path, encoding="utf-8") as fh:
        first = fh.read(1)
        fh.seek(0)
        if first == "[":
            for doc in json.load(fh):
                yield plain(doc)
            return
        for line in fh:
            line = line.strip()
            if line:
                yield plain(json.loads(line))


# ── Normalising entries and regions ───────────────────────────────────────────────────────────

def _flag(value: Any) -> int:
    return 1 if value else 0


def _obsolete(value: Any) -> tuple[int, str | None]:
    if isinstance(value, dict) and (value.get("text") or value.get("type")):
        return 1, value.get("text") or value.get("type")
    if value is True:
        return 1, None
    return 0, None


def region_row(entry: dict, region: dict, index: int) -> dict:
    validated = region.get("validated") if isinstance(region.get("validated"), dict) else {}
    obsolete, _ = _obsolete(region.get("obsolete"))
    statements = region.get("statement") or []
    has_statement = any(isinstance(s, dict) and (s.get("text") or "").strip() for s in statements)
    region_id = region.get("region_id") or f"{entry.get('disprot_id')}#unnumbered{index}"
    clean = {k: v for k, v in region.items() if k != "_id"}
    return {
        "region_key": f"{entry.get('disprot_id')}/{index}",
        "region_id": region_id,
        "disprot_id": entry.get("disprot_id"),
        "acc": entry.get("acc"),
        "start": int(region.get("start") or 0),
        "end": int(region.get("end") or 0),
        "term_id": region.get("term_id"),
        "term_name": region.get("term_name"),
        "term_namespace": region.get("term_namespace"),
        "term_ontology": region.get("term_ontology"),
        "disprot_namespace": region.get("disprot_namespace"),
        "ec_id": region.get("ec_id"),
        "ec_name": region.get("ec_name"),
        "ec_ontology": region.get("ec_ontology"),
        "ec_go": region.get("ec_go"),
        "reference_source": (region.get("reference_source") or "").lower() or None,
        "reference_id": str(region.get("reference_id")) if region.get("reference_id") not in (None, "") else None,
        "curator_id": region.get("curator_id"),
        "validated": 1 if validated.get("curator_id") or validated.get("curator_name") else 0,
        "validated_at": validated.get("timestamp"),
        "released": region.get("released"),
        "unpublished": None if region.get("unpublished") is None else _flag(region.get("unpublished")),
        "obsolete": obsolete,
        "date": region.get("date"),
        "version": region.get("version"),
        "has_statement": 1 if has_statement else 0,
        "statement_json": json.dumps(statements, ensure_ascii=False),
        "cross_refs_json": json.dumps(region.get("cross_refs") or [], ensure_ascii=False),
        "confidence_json": json.dumps(region.get("confidence") or [], ensure_ascii=False),
        "raw_json": json.dumps(clean, ensure_ascii=False, default=str),
    }


def protein_row(entry: dict) -> dict:
    obsolete, reason = _obsolete(entry.get("obsolete"))
    return {
        "disprot_id": entry.get("disprot_id"),
        "acc": entry.get("acc"),
        "name": entry.get("name"),
        "organism": entry.get("organism"),
        "ncbi_taxon_id": entry.get("ncbi_taxon_id"),
        "length": entry.get("length") or (len(entry["sequence"]) if entry.get("sequence") else None),
        "sequence": entry.get("sequence"),
        "uniref50": entry.get("uniref50"),
        "uniref90": entry.get("uniref90"),
        "uniref100": entry.get("uniref100"),
        "released": entry.get("released"),
        "date": entry.get("date"),
        "obsolete": obsolete,
        "obsolete_reason": reason,
        "n_regions": len(entry.get("regions") or []),
    }


def _insert(conn: sqlite3.Connection, table: str, rows: Iterable[dict]) -> int:
    n = 0
    sql = None
    for row in rows:
        if sql is None:
            cols = ", ".join(f'"{c}"' for c in row)
            marks = ", ".join("?" for _ in row)
            # Plain INSERT: a duplicate key is an error, never a silent overwrite.
            verb = "INSERT OR REPLACE" if table == "terms" else "INSERT"
            sql = f'{verb} INTO {table} ({cols}) VALUES ({marks})'
        conn.execute(sql, tuple(row.values()))
        n += 1
    return n


def load_entries(conn: sqlite3.Connection, entries: Iterable[dict]) -> Counter:
    counts: Counter = Counter()
    for entry in entries:
        if not entry.get("disprot_id") or not entry.get("acc"):
            counts["skipped_entries"] += 1
            continue
        counts["proteins"] += _insert(conn, "proteins", [protein_row(entry)])
        rows = [region_row(entry, r, i) for i, r in enumerate(entry.get("regions") or []) if isinstance(r, dict)]
        counts["regions"] += _insert(conn, "regions", rows)
    return counts


# ── Terms ─────────────────────────────────────────────────────────────────────────────────────

def _cv_row(doc: dict, source: str) -> dict | None:
    term_id = doc.get("term_id") or doc.get("id") or doc.get("ec_id")
    name = doc.get("term_name") or doc.get("name") or doc.get("ec_name")
    if not term_id or not name:
        return None
    ontology = doc.get("term_ontology") or doc.get("ontology") or str(term_id).split(":")[0]
    return {
        "term_id": term_id,
        "term_name": name,
        "term_namespace": doc.get("term_namespace") or doc.get("namespace"),
        "term_ontology": ontology,
        "on_curation_interface": None if doc.get("accessible_on_curation_interface") is None
        else _flag(doc.get("accessible_on_curation_interface")),
        "accessible_by_curators": None if doc.get("accessible_by_curators") is None
        else _flag(doc.get("accessible_by_curators")),
        "reference_required": None if doc.get("reference_required") is None else _flag(doc.get("reference_required")),
        "go_evidence_code": doc.get("GO_evidence_code") or doc.get("go_evidence_code"),
        "n_regions": 0,
        "source": source,
    }


def load_terms(conn: sqlite3.Connection, docs: Iterable[dict], source: str) -> int:
    return _insert(conn, "terms", (row for row in (_cv_row(d, source) for d in docs) if row))


def add_used_terms(conn: sqlite3.Connection) -> None:
    """Adds GO and other terms used on regions but missing from the vocabulary, and usage counts."""
    for col_id, col_name, col_ns, col_onto in (
        ("term_id", "term_name", "term_namespace", "term_ontology"),
        ("ec_id", "ec_name", None, "ec_ontology"),
    ):
        ns = col_ns or "NULL"
        conn.execute(
            f"""INSERT OR IGNORE INTO terms (term_id, term_name, term_namespace, term_ontology, source)
                SELECT {col_id}, MAX({col_name}), MAX({ns}), MAX(COALESCE({col_onto}, '')), 'used_on_regions'
                FROM regions WHERE {col_id} IS NOT NULL AND {col_id} != '' AND {col_name} IS NOT NULL
                GROUP BY {col_id}"""
        )
    conn.execute(
        """UPDATE terms SET n_regions = (
             SELECT COUNT(*) FROM regions r
             WHERE r.obsolete = 0 AND (r.term_id = terms.term_id OR r.ec_id = terms.term_id))"""
    )


def load_audit(conn: sqlite3.Connection, docs: Iterable[dict]) -> int:
    rows = (
        {
            "action": d.get("action"),
            "entity": d.get("entity"),
            "entity_id": d.get("entity_id"),
            "disprot_id": d.get("disprot_id"),
            "revision": d.get("revision"),
            "at": d.get("at"),
            "actor_role": (d.get("actor") or {}).get("role"),
            "changes_json": json.dumps(d.get("changes") or [], ensure_ascii=False, default=str),
        }
        for d in docs
    )
    return _insert(conn, "audit_events", rows)


# ── Build ─────────────────────────────────────────────────────────────────────────────────────

def _new_db(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA.read_text(encoding="utf-8"))
    return conn


def _set_meta(conn: sqlite3.Connection, meta: dict) -> None:
    for key, value in meta.items():
        conn.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)",
                     (key, value if isinstance(value, str) else json.dumps(value)))


def build(kind: str, raw: Path, out: Path) -> dict:
    raw = Path(raw)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    manifest_path = raw / "manifest.json"
    manifest = json.loads(manifest_path.read_text()) if manifest_path.is_file() else {}

    fd, tmp_name = tempfile.mkstemp(prefix=out.name, suffix=".tmp", dir=out.parent)
    os.close(fd)
    tmp = Path(tmp_name)
    tmp.unlink()
    conn = _new_db(tmp)
    counts: Counter = Counter()
    try:
        if kind == "curator":
            counts.update(load_entries(conn, read_json_lines(raw / "proteins.json")))
            if (raw / "disprot_cv.json").is_file():
                counts["terms_cv"] = load_terms(conn, read_json_lines(raw / "disprot_cv.json"), "disprot_cv")
            if (raw / "curation_audit.json").is_file():
                counts["audit_events"] = load_audit(conn, read_json_lines(raw / "curation_audit.json"))
            release = {}
            if (raw / "release_manager.json").is_file():
                docs = list(read_json_lines(raw / "release_manager.json"))
                if docs:
                    release = {k: docs[0].get(k) for k in ("current_public", "current_curator")}
            meta = {"kind": "curator", "source": "read-only export of the live curator collection",
                    "release": release, "export_manifest": manifest}
        elif kind == "public":
            counts.update(load_entries(conn, read_json_lines(raw / "entries.json")))
            for name in ("terms_IDPO.json", "terms_ECO.json"):
                if (raw / name).is_file():
                    counts[f"terms_{name}"] = load_terms(conn, read_json_lines(raw / name), "disprot_api_v2_terms")
            meta = {"kind": "public", "source": "disprot.org/api public release", "download_manifest": manifest}
        else:
            raise ValueError("kind must be curator or public")
        add_used_terms(conn)
        counts["terms_total"] = conn.execute("SELECT COUNT(*) FROM terms").fetchone()[0]
        stats = summary(conn)
        meta.update({"built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                     "counts": dict(counts), "summary": stats})
        _set_meta(conn, meta)
        conn.commit()
    finally:
        conn.close()
    os.replace(tmp, out)
    return {"out": str(out), "counts": dict(counts), "summary": stats}


def summary(conn: sqlite3.Connection) -> dict:
    q = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731
    return {
        "proteins": q("SELECT COUNT(*) FROM proteins"),
        "proteins_obsolete": q("SELECT COUNT(*) FROM proteins WHERE obsolete = 1"),
        "regions": q("SELECT COUNT(*) FROM regions"),
        "regions_obsolete": q("SELECT COUNT(*) FROM regions WHERE obsolete = 1"),
        "regions_validated": q("SELECT COUNT(*) FROM regions WHERE validated = 1"),
        "regions_with_statement": q("SELECT COUNT(*) FROM regions WHERE has_statement = 1"),
        "distinct_pmids": q("SELECT COUNT(DISTINCT reference_id) FROM regions WHERE reference_source = 'pmid'"),
        "distinct_references": q("SELECT COUNT(DISTINCT COALESCE(reference_source,'') || ':' || COALESCE(reference_id,'')) FROM regions"),
        "region_ids_used_more_than_once": q(
            "SELECT COUNT(*) FROM (SELECT region_id FROM regions GROUP BY region_id HAVING COUNT(*) > 1)"),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("kind", choices=["curator", "public"])
    parser.add_argument("--raw", required=True, type=Path, help="Folder of exported JSON files")
    parser.add_argument("--out", type=Path, help="Default: data/snapshot/<kind>.sqlite")
    args = parser.parse_args(argv)
    out = args.out or (config.curator_snapshot_path() if args.kind == "curator" else config.public_snapshot_path())
    result = build(args.kind, args.raw, out)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

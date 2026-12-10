"""Snapshot reader behaviour that the agent's novelty labels and the audit depend on."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from disprot_curation.snapshot import build
from disprot_curation.snapshot.reader import Snapshot


def _snapshot(tmp_path: Path, entries: list[dict]) -> Snapshot:
    path = tmp_path / "curator.sqlite"
    conn = sqlite3.connect(path)
    conn.executescript(build.SCHEMA.read_text())
    build.load_entries(conn, entries)
    conn.execute("INSERT INTO meta VALUES ('kind', 'curator')")
    conn.commit()
    conn.close()
    return Snapshot.open(path=path)


def _entry(dp: str, acc: str, start: int) -> dict:
    region = {"region_id": f"{dp}r001", "start": start, "end": start + 20, "term_id": "IDPO:00076",
              "term_name": "disorder", "term_namespace": "Structural state", "disprot_namespace": "Structural state",
              "ec_id": "ECO:0006165", "reference_source": "pmid", "reference_id": "100", "validated": {},
              "statement": [], "obsolete": None}
    return {"disprot_id": dp, "acc": acc, "sequence": "M" * 300, "obsolete": None, "regions": [region]}


def test_canonical_isoform_suffix_is_the_same_protein(tmp_path):
    # The curator collection stores many canonical accessions as 'P12345-1'; the agent and the
    # public release use 'P12345'. Both must find the entry, or every draft looks like a new protein.
    snap = _snapshot(tmp_path, [_entry("DP1", "Q8CGN5-1", 1), _entry("DP2", "P04637", 50),
                                _entry("DP3", "P04637-2", 100)])
    assert snap.protein("Q8CGN5")["disprot_id"] == "DP1"
    assert snap.protein("Q8CGN5-1")["disprot_id"] == "DP1"
    assert [r["start"] for r in snap.regions_for_acc("Q8CGN5")] == [1]
    assert snap.protein("P04637-1")["disprot_id"] == "DP2"
    # Another isoform is a different sequence: matched only exactly.
    assert [r["start"] for r in snap.regions_for_acc("P04637")] == [50]
    assert [r["start"] for r in snap.regions_for_acc("P04637-2")] == [100]
    assert snap.protein("DP3")["acc"] == "P04637-2"
    assert Snapshot.acc_variants(" P04637 ") == ["P04637", "P04637-1"]

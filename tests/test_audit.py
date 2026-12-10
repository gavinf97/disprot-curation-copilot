"""Tests for review-existing mode (audit/compare.py) and its benchmark (audit/history.py).

Every suggestion kind is triggered by a small hand-made case and checked against
suggestion.schema.json. Ontologies are the fakes in tests/fixtures/bench/.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import jsonschema
import pytest

from disprot_curation import ontology
from disprot_curation.audit import compare, history
from disprot_curation.bench import terms

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures" / "bench"
SCHEMA = json.loads((ROOT / "skill" / "disprot-curate" / "references" / "suggestion.schema.json").read_text())
DIS, MG, ORDER = "IDPO:0000002", "IDPO:0000003", "IDPO:0000006"
NMR, HSQC, XRAY_MISSING, CD, ITC = "ECO:0006165", "ECO:0005642", "ECO:0006220", "ECO:0006204", "ECO:0005647"


def fake_vocab() -> terms.Vocab:
    def load(name):
        return ontology.parse_obo((FIXTURES / f"{name}_fake.obo").read_text(), name.upper())
    return terms.Vocab(idpo=load("idpo"), eco=load("eco"), go=load("go"), load_missing=False)


def human(rid, start, end, term=DIS, ns="Structural state", ec=NMR, statement=True, xrefs=(), acc="P11111", pmid="100"):
    raw = {"region_id": rid, "start": start, "end": end, "term_id": term, "ec_id": ec,
           "statement": [{"type": "Results", "text": "human quote"}] if statement else [],
           "cross_refs": [{"db": db, "id": i} for db, i in xrefs], "curator_id": "cur"}
    return {"region_key": f"DP1/{rid}", "region_id": rid, "disprot_id": "DP1", "acc": acc, "start": start, "end": end,
            "term_id": term, "term_name": term, "term_namespace": ns, "ec_id": ec, "ec_name": ec,
            "reference_source": "pmid", "reference_id": pmid, "version": 2, "curator_id": "cur", "validated": 1,
            "obsolete": 0, "has_statement": int(statement), "statement": raw["statement"],
            "cross_refs": raw["cross_refs"], "raw": raw}


def draft(n, start, end, term=DIS, ns="Structural state", ec=NMR, verified=True, blocking=(), xrefs=(), acc="P11111"):
    return {"schema": "disprot-draft/0.1", "draft_id": f"RUN/100/{n}", "run_id": "RUN", "paper": {"pmid": "100"},
            "protein": {"acc": acc, "disprot_id": None},
            "region": {"start": start, "end": end, "term_id": term, "term_name": term, "term_namespace": ns,
                       "disprot_namespace": terms.group_of(ns), "ec_id": ec, "ec_name": ec,
                       "statement": [{"type": "Results", "text": f"agent quote {n}"}],
                       "cross_refs": [{"db": db, "id": i} for db, i in xrefs]},
            "checks": {"quotes": [{"text": f"agent quote {n}", "found": verified}], "coordinates": {"status": "ok"},
                       "blocking": list(blocking), "warnings": []}}


FN = "Molecular function"
HUMAN = [
    human("r1", 10, 29, xrefs=[("PDB", "1ABC")]),                # confirmed, plus a BMRB entry it lacks
    human("r2", 100, 199, statement=False),                      # agent's region shorter; no statement
    human("r3", 300, 349, ec=XRAY_MISSING),                      # agent cites CD instead
    human("r4", 400, 449),                                       # agent says order here
    human("r5", 500, 549, term="GO:0005515", ns=FN, ec=ITC),     # agent says DNA binding (unrelated)
    human("r6", 600, 649, term="GO:0005515", ns=FN, ec=ITC),     # agent says binding (more general)
    human("r7", 700, 720),                                       # agent found nothing here
]
DRAFTS = [
    draft(1, 10, 30, ec=HSQC, xrefs=[("PDB", "1abc"), ("BMRB", "5000")]),   # J 20/21
    draft(2, 100, 160),                                                       # J 61/100
    draft(3, 300, 349, ec=CD),
    draft(4, 400, 449, term=ORDER, ec=XRAY_MISSING),
    draft(5, 500, 549, term="GO:0003677", ns=FN, ec=ITC),
    draft(6, 600, 649, term="GO:0005488", ns=FN, ec=ITC),
    draft(7, 800, 850),                                                       # nothing human here
    draft(8, 900, 950, blocking=["coordinates failed"]),                      # never used
    draft(9, 10, 29, ec=CD),                                                  # same as r1 by another method
    draft(10, 1000, 1050, verified=False),                                    # unverified: no missing_region
]


def suggestions(**kw):
    return compare.compare_paper("100", HUMAN, DRAFTS, "RUN", fake_vocab(), **kw)


def by_region(items):
    out = {}
    for s in items:
        key = s["target"]["region_id"] or s["proposed_draft_id"]
        out.setdefault(key, []).append((s["kind"], s["severity"]))
    return out


def test_region_sha256_is_canonical_json():
    raw = {"b": 1, "a": ["é", 2]}
    expected = hashlib.sha256('{"a":["é",2],"b":1}'.encode("utf-8")).hexdigest()
    assert compare.region_sha256(raw) == expected == compare.region_sha256({"a": ["é", 2], "b": 1})


def test_every_suggestion_kind():
    items = suggestions()
    got = by_region(items)
    assert got == {
        "r1": [("confirm", "info"), ("missing_xref", "info")],
        "r2": [("boundary", "minor"), ("missing_statement", "minor")],
        "r3": [("evidence", "minor")],
        "r4": [("possible_error", "major")],
        "r5": [("term", "major")],
        "r6": [("term", "minor")],
        "r7": [("possible_error", "minor")],
        "RUN/100/7": [("missing_region", "minor")],
        "RUN/100/9": [("missing_region", "minor")],
    }
    for s in items:
        jsonschema.validate(s, SCHEMA)
        assert s["decision"] == {"state": "open", "by": None, "at": None, "note": None}
    ids = [s["suggestion_id"] for s in items]
    assert ids == [f"RUN/100/{i:03d}" for i in range(1, len(items) + 1)]


def test_suggestion_details():
    items = {(s["target"]["region_id"] or s["proposed_draft_id"], s["kind"]): s for s in suggestions()}
    xref = items[("r1", "missing_xref")]
    assert xref["proposed"] == [{"db": "BMRB", "id": "5000"}]                # PDB 1ABC already there (case-insensitive)
    assert xref["target"]["region_sha256"] == compare.region_sha256(HUMAN[0]["raw"])
    assert xref["target"]["validated"] is True and xref["target"]["version"] == 2
    boundary = items[("r2", "boundary")]
    assert (boundary["current"], boundary["proposed"]) == ({"start": 100, "end": 199}, {"start": 100, "end": 160})
    assert boundary["proposed_draft_id"] == "RUN/100/2"
    assert boundary["evidence"] == [{"text": "agent quote 2", "found": True}]
    assert items[("r2", "missing_statement")]["proposed"] == [{"type": "Results", "text": "agent quote 2"}]
    assert items[("r6", "term")]["proposed"]["term_id"] == "GO:0005488"
    missing = items[("RUN/100/7", "missing_region")]
    assert missing["target"]["region_id"] is None and missing["target"]["disprot_id"] == "DP1"
    assert missing["proposed"]["start"] == 800 and missing["target"]["region_sha256"] is None
    assert "other evidence" in items[("RUN/100/9", "missing_region")]["rationale"]
    assert items[("r7", "possible_error")]["field"] == "region" and items[("r7", "possible_error")]["evidence"] == []


def test_boundary_severity_and_confirm_rules():
    v = fake_vocab()
    # Jaccard 0.95 but an end 5 residues away: a boundary suggestion, not a confirmation.
    s = compare.compare_paper("100", [human("a", 1, 100)], [draft(1, 1, 95)], "RUN", v)
    assert [(x["kind"], x["severity"]) for x in s] == [("boundary", "minor")]
    # Jaccard 0.4: boundary, major. Below 0.3: no pairing at all (and no "no support" flag: it overlaps).
    s = compare.compare_paper("100", [human("a", 1, 100)], [draft(1, 1, 40)], "RUN", v)
    assert [(x["kind"], x["severity"]) for x in s] == [("boundary", "major")]
    s = compare.compare_paper("100", [human("a", 1, 100)], [draft(1, 1, 20)], "RUN", v)
    assert [x["kind"] for x in s] == ["missing_region"]   # 1-20 is only partly covered (Jaccard 0.2)
    # A more specific term on the same residues: a term suggestion, no confirmation.
    s = compare.compare_paper("100", [human("a", 1, 100)], [draft(1, 1, 100, term=MG)], "RUN", v)
    assert [x["kind"] for x in s] == ["term"]


def test_unsupported_flag_and_empty_runs():
    assert ("possible_error", "minor") not in by_region(suggestions(flag_unsupported=False)).get("r7", [])
    assert compare.compare_paper("100", HUMAN, [], "RUN", fake_vocab()) == []          # agent drafted nothing
    blocked = [draft(1, 10, 29, blocking=["quote not found"])]
    assert compare.compare_paper("100", HUMAN, blocked, "RUN", fake_vocab()) == []     # only blocked drafts


def test_obsolete_human_regions_are_ignored():
    gone = dict(human("old", 10, 29), obsolete=1)
    assert compare.compare_paper("100", [gone], [draft(1, 10, 29)], "RUN", fake_vocab())[0]["kind"] == "missing_region"


# ── history ───────────────────────────────────────────────────────────────────────────────────

def test_reason_categories():
    cases = {
        "Wrong boundaries.": "boundary",
        "wrong annotation: the boundaries are completely off.": "boundary",
        "duplicated evidence": "duplicate",
        "wrong uniprot": "protein",
        "this publication is about another strain": "protein",
        "method not used to assess this function": "evidence",
        "wrong term": "term",
        "NMR was used to assess the flexibility of the C-term domain": "unsupported",
        "wrong annotation": "unsupported",
        "[auto]the sequence are changed on the uniprot": "automatic",
    }
    assert {t: history.reason_category(t) for t in cases} == cases


def _region(rid, start, end, pmid="100", term=DIS, ec=NMR, statement="", obsolete=None, ns="Structural state"):
    return {"region_id": rid, "start": start, "end": end, "term_id": term, "term_name": "t", "term_namespace": ns,
            "ec_id": ec, "ec_name": "e", "reference_source": "pmid", "reference_id": pmid, "acc": "P1",
            "disprot_id": "DP1", "statement": [{"text": statement}] if statement else [],
            "obsolete": 1 if obsolete else 0, "raw": {"region_id": rid, "start": start, "end": end,
                                                      **({"obsolete": obsolete} if obsolete else {})}}


def test_release_pairing_and_change_kinds():
    v = fake_vocab()
    old = {"DP1": {"acc": "P1", "obsolete": False, "sequence": "MA", "regions": [
        _region("r1", 1, 50),                          # boundary change
        _region("r2", 60, 80, term="00076"),           # legacy id -> same term: no change
        _region("r3", 90, 99, ec=NMR),                 # evidence, same family
        _region("r4", 100, 120, ec=NMR),               # evidence, family changed
        _region("r5", 130, 140),                       # statement added
        _region("r6", 150, 160),                       # made obsolete by a curator
        _region("r7", 170, 180),                       # removed
        _region("dup", 200, 210), _region("dup", 300, 310),   # a reused id: paired by overlap
    ]}, "DP9": {"acc": "P9", "obsolete": False, "sequence": "MA", "regions": [_region("x1", 1, 10, pmid="900")]}}
    new = {"DP1": {"acc": "P1", "obsolete": False, "sequence": "MA", "regions": [
        _region("r1", 1, 45), _region("r2", 60, 80, term=DIS), _region("r3", 90, 99, ec=HSQC),
        _region("r4", 100, 120, ec=CD), _region("r5", 130, 140, statement="now with a quote"),
        _region("r6", 150, 160, obsolete={"type": "reason_curator", "text": "Wrong boundaries"}),
        _region("dup", 300, 315), _region("dup", 200, 210),
        _region("r9", 400, 420),                       # added to a paper that had regions
        _region("r10", 500, 520, pmid="555"),          # a new paper: not a correction
    ]}, "DP9": {"acc": "P9", "obsolete": True, "sequence": "MA", "regions": []}}
    rows = history.corrections(old, new, v)
    got = sorted((r["region_id"], r["kind"], r["detail"], r["targetable"]) for r in rows)
    assert got == sorted([
        ("r1", "boundary", "", 1), ("r3", "evidence", "same_family", 0), ("r4", "evidence", "family_changed", 1),
        ("r5", "statement", "added", 1), ("r6", "obsolete", "boundary", 1), ("r7", "obsolete", "removed", 1),
        ("dup", "boundary", "", 1), ("r9", "added", "", 1), ("x1", "obsolete", "entry_obsolete", 0)])
    dup = next(r for r in rows if r["region_id"] == "dup")
    assert (dup["before"], dup["after"]) == ("300-310", "300-315")
    assert next(r for r in rows if r["region_id"] == "r1")["old_region_sha256"] == compare.region_sha256(
        old["DP1"]["regions"][0]["raw"])
    # The same boundary change after a UniProt sequence update is a remapping, not a correction.
    new["DP1"]["sequence"] = "MAA"
    remap = [r for r in history.corrections(old, new, v) if r["region_id"] == "r1"]
    assert [(r["detail"], r["targetable"]) for r in remap] == [("sequence_changed", 0)]


def test_history_score_by_hand():
    h1, h2, h3 = _region("h1", 1, 50), _region("h2", 60, 80), _region("h3", 90, 99)
    sha = {r["region_id"]: compare.region_sha256(r["raw"]) for r in (h1, h2, h3)}
    rows = [
        {"pmid": "100", "acc": "P1", "region_id": "h1", "old_region_sha256": sha["h1"], "kind": "boundary",
         "detail": "", "targetable": "1", "start": "1", "end": "50", "open_access": "1"},
        {"pmid": "100", "acc": "P1", "region_id": "h2", "old_region_sha256": sha["h2"], "kind": "obsolete",
         "detail": "unsupported", "targetable": "1", "start": "60", "end": "80", "open_access": "1"},
        {"pmid": "100", "acc": "P1", "region_id": "n1", "old_region_sha256": "", "kind": "added",
         "detail": "", "targetable": "1", "start": "200", "end": "240", "open_access": "1"},
        {"pmid": "200", "acc": "P1", "region_id": "z", "old_region_sha256": "x", "kind": "term",
         "detail": "", "targetable": "1", "start": "1", "end": "5", "open_access": "0"},   # not open access
    ]

    def sugg(kind, rid=None, severity="minor", proposed=None):
        return {"pmid": "100", "kind": kind, "severity": severity, "proposed": proposed,
                "target": {"acc": "P1", "region_id": rid, "region_sha256": sha.get(rid)}}

    items = [sugg("boundary", "h1"), sugg("confirm", "h2"),                  # boundary found; h2 wrongly confirmed
             sugg("missing_statement", "h2"),                               # completeness: does not question h2
             sugg("evidence", "h3"), sugg("possible_error", "h3"),          # two noise suggestions on unchanged h3
             sugg("missing_xref", "h3", severity="info"),                   # completeness: not noise
             sugg("missing_region", proposed={"start": 205, "end": 240})]   # added region: Jaccard 36/41
    result = history.score(rows, items, {"100": [h1, h2, h3]})
    assert result["papers"] == 1 and result["targetable_events"] == 3
    assert result["by_kind"]["boundary"]["recall_expected_kind"] == 1.0
    assert result["by_kind"]["obsolete/unsupported"] == {"events": 1, "expected_kind": 0, "questioned": 0,
                                                         "recall_expected_kind": 0.0, "recall_questioned": 0.0,
                                                         "confirmed_by_agent": 1}
    assert result["by_kind"]["added"]["expected_kind"] == 1
    assert result["recall_expected_kind"] == pytest.approx(round(2 / 3, 4))
    assert result["recall_questioned"] == pytest.approx(round(2 / 3, 4))
    # Questioning suggestions on regions: boundary(h1), evidence(h3), possible_error(h3) -> 2 noise of 3.
    assert (result["region_flags"], result["noise_suggestions"], result["noise_rate"]) == (3, 2, 0.6667)
    assert result["noise_by_kind"] == {"evidence": 1, "possible_error": 1}
    assert result["unchanged_regions"] == 1 and result["unchanged_regions_flagged"] == 1
    assert result["unchanged_flag_rate"] == 1.0
    assert result["completeness_suggestions"] == {"missing_region": 1, "missing_statement": 1, "missing_xref": 1}


def _snapshot(tmp_path: Path, entries: list[dict]):
    from disprot_curation.snapshot import build
    from disprot_curation.snapshot.reader import Snapshot

    path = tmp_path / "snap.sqlite"
    conn = sqlite3.connect(path)
    conn.executescript(build.SCHEMA.read_text())
    build.load_entries(conn, entries)
    conn.execute("INSERT INTO meta VALUES ('kind', 'public')")
    conn.commit()
    conn.close()
    return Snapshot.open(path=path)


def test_obsoleted_set_and_restored_state(tmp_path):
    def reg(rid, start, end, obsolete=None):
        return {"region_id": rid, "start": start, "end": end, "term_id": DIS, "term_namespace": "Structural state",
                "ec_id": NMR, "reference_source": "pmid", "reference_id": "100", "statement": [], "obsolete": obsolete}
    snap = _snapshot(tmp_path, [
        {"disprot_id": "DP1", "acc": "P1", "regions": [
            reg("r1", 1, 50), reg("r2", 1, 80, obsolete={"type": "reason_curator", "text": "Wrong boundaries"}),
            reg("r3", 5, 9, obsolete={"type": "automatic", "text": "Region too short"})]},
        {"disprot_id": "DP2", "acc": "P2", "obsolete": True, "regions": [                 # an obsolete entry
            reg("q1", 1, 50), reg("q2", 1, 80, obsolete={"type": "reason_curator", "text": "wrong term"})]}])
    rows = history.obsoleted(history.load_release(snap))
    assert [(r["region_id"], r["kind"], r["detail"], r["targetable"]) for r in rows] == [("r2", "obsolete", "boundary", 1)]
    restored = {r["region_id"]: r for r in history.restored_regions(snap, "100")}
    assert sorted(restored) == ["r1", "r2"] and not any(r["obsolete"] for r in restored.values())
    assert [r["region_id"] for r in compare.paper_regions(snap, "100")] == ["r1"]  # nothing from DP2
    # The restored region hashes like the event row, so suggestions on it are matched to the correction.
    assert compare.region_sha256(restored["r2"]["raw"]) == rows[0]["old_region_sha256"]


def test_committed_audit_files_match_manifest():
    d = history.splits_dir()
    if not (d / history.MANIFEST_FILE).is_file():
        pytest.skip("audit benchmark not built")
    manifest = json.loads((d / history.MANIFEST_FILE).read_text())
    for name, entry in manifest["sets"].items():
        path = d / entry["file"]
        assert hashlib.sha256(path.read_bytes()).hexdigest() == entry["sha256"], name
        text = path.read_text(encoding="utf-8")
        assert "curator_name" not in text and "curator_id" not in text


def test_statement_residues_finds_regions_left_in_the_papers_numbering(tmp_path):
    # A paper numbers a protein without its 18-residue signal peptide. The statement names its
    # residues in that numbering. DP1 kept the paper's numbers for the region (wrong stretch of the
    # stored sequence), DP2 moved them by 18 (right), and DP3's paper uses UniProt's numbering.
    import random

    from disprot_curation.audit import statement_residues
    from disprot_curation.snapshot import build
    from disprot_curation.snapshot.reader import Snapshot

    rng = random.Random(7)
    seq = "".join(rng.choice("ACDEFGHIKLMNPQRSTVWY") for _ in range(300))
    name = statement_residues.NAME

    def text(shift):
        a, b, c, d, e = (f"{name[seq[n + shift - 1]]}{n}" for n in (40, 55, 70, 85, 100))
        return f"The construct {a}-{e} is disordered by NMR, and {b}, {c} and {d} line the binding site."

    def entry(dp, start, end, shift):
        region = {"region_id": f"{dp}r001", "start": start, "end": end, "term_id": "IDPO:0000002",
                  "term_name": "disorder", "term_namespace": "Structural state",
                  "disprot_namespace": "Structural state", "ec_id": "ECO:0006165", "reference_source": "pmid",
                  "reference_id": "100", "validated": {}, "obsolete": None,
                  "statement": [{"type": "Results", "text": text(shift)}]}
        return {"disprot_id": dp, "acc": f"P0000{dp[-1]}", "sequence": seq, "obsolete": None, "regions": [region]}

    path = tmp_path / "public.sqlite"
    conn = sqlite3.connect(path)
    conn.executescript(build.SCHEMA.read_text())
    build.load_entries(conn, [entry("DP1", 40, 100, 18), entry("DP2", 58, 118, 18), entry("DP3", 40, 100, 0)])
    conn.commit()
    conn.close()
    rows = {r["disprot_id"]: r for r in statement_residues.check(Snapshot.open(path=path))}
    assert (rows["DP1"]["verdict"], rows["DP1"]["shift"], rows["DP1"]["fit_at_shift"]) == ("paper_numbering", 18, 5)
    assert (rows["DP2"]["verdict"], rows["DP2"]["shift"]) == ("remapped", 18)
    assert rows["DP3"]["verdict"] == "fits"
    # NMR relaxation names (R1, T2, S2) are not residues; a mutation names its wild-type residue.
    assert statement_residues.named_residues("R1 and T2 rates, S2 order parameters; Tyr34 and K120A") == {
        ("Y", 34), ("K", 120)}

"""Tests for the curation benchmark (bench/): matching, metrics, statistics, splits, report.

Expected values are worked out by hand in the comments. Ontologies are small fakes in
tests/fixtures/bench/, so no test reads or downloads the real OBO files (one test compares a
constant with the real IDPO file when it is present).
"""

from __future__ import annotations

import hashlib
import json
import random
from pathlib import Path

import pytest

from disprot_curation import ontology
from disprot_curation.bench import adjudicate, distriage, europepmc, gold, metrics, repeat, report, runs, splits, terms
from disprot_curation.bench.match import base_accession, make_region, match_regions, span_jaccard

FIXTURES = Path(__file__).parent / "fixtures" / "bench"


def fake_vocab() -> terms.Vocab:
    def load(name):
        return ontology.parse_obo((FIXTURES / f"{name}_fake.obo").read_text(), name.upper())
    return terms.Vocab(idpo=load("idpo"), eco=load("eco"), go=load("go"), load_missing=False)


def region(key, acc, start, end, term, namespace="Structural state", ec="ECO:0006165", pmid="1", **kw):
    return make_region(key=key, pmid=pmid, acc=acc, start=start, end=end, term_id=term, namespace=namespace,
                       ec_id=ec, **kw)


DIS, MG, ORDER = "IDPO:0000002", "IDPO:0000003", "IDPO:0000006"
FN = "Molecular function"


# ── vocabulary ────────────────────────────────────────────────────────────────────────────────

def test_disorder_states_match_the_real_idpo_file():
    path = ontology.obo_path("IDPO")
    if not path.is_file():
        pytest.skip("IDPO file not downloaded")
    idpo = ontology.parse_obo(path.read_text(encoding="utf-8"), "IDPO")
    assert terms.DISORDER_STATES == idpo.descendants("IDPO:0000002", include_self=True)
    assert "IDPO:0000006" in idpo.terms


def test_term_relations_and_legacy_ids():
    v = fake_vocab()
    assert v.relation(DIS, MG) == "descendant"      # prediction more specific than gold
    assert v.relation(MG, DIS) == "ancestor"        # prediction more general than gold
    assert v.relation(DIS, ORDER) == "sibling"
    assert v.relation(DIS, "GO:0005515") == "unrelated"
    assert v.relation("00076", DIS) == "exact"      # legacy DisProt id for disorder
    assert v.relation("GO:0005515", "GO:0003677") == "unrelated"
    assert v.is_same_or_ancestor("GO:0005488", "GO:0005515")
    assert not v.is_same_or_ancestor("GO:0003674", "GO:0005515")  # roots earn no credit
    assert not v.is_same_or_ancestor("GO:0005515", "GO:0005488")


def test_eco_families():
    v = fake_vocab()
    assert v.eco_family("ECO:0006220") == "xray_missing_residues"
    assert v.eco_family("ECO:0005670") == "xray"
    assert v.eco_family("ECO:0005642") == "nmr"          # HSQC is under NMR
    assert v.eco_family("ECO:0006204") == "cd"
    assert v.eco_family("ECO:0006210") == "saxs_sans"    # SAXS before light scattering
    assert v.eco_family("ECO:0007064") == "light_scattering"
    assert v.eco_family("ECO:0005647") == "interaction_assay"
    assert v.eco_family("00130") == "xray_missing_residues"  # legacy "Missing electron density"
    assert v.eco_family("0006165") == "nmr"               # bare number gets its prefix back
    assert v.eco_family("") == "none"
    assert v.eco_family("ECO:0009999") == "other"
    assert v.evidence_agreement("ECO:0006165", "ECO:0005642") == "family"
    assert v.evidence_agreement("ECO:0006165", "ECO:0006165") == "exact"
    assert v.evidence_agreement("ECO:0006165", "ECO:0006204") == "different"
    assert v.evidence_agreement("ECO:0009999", "ECO:0009998") == "different"  # "other" is not a family
    assert v.evidence_agreement("", "ECO:0006165") == "missing"
    assert v.evidence_stratum("ECO:0006224") == "other"  # not in the fake ECO: no family


# ── matching ──────────────────────────────────────────────────────────────────────────────────

def test_span_jaccard_and_accessions():
    assert span_jaccard(1, 10, 6, 15) == pytest.approx(5 / 15)
    assert span_jaccard(1, 10, 3, 7) == 0.5
    assert span_jaccard(1, 10, 1, 10) == 1.0
    assert span_jaccard(1, 10, 11, 20) == 0.0
    assert span_jaccard(10, 1, 1, 10) == 0.0  # an invalid range never overlaps
    assert base_accession(" p04637-2 ") == "P04637"


def test_greedy_matching_is_one_to_one_within_protein_and_group():
    golds = [region("G1", "A", 1, 100, DIS), region("G2", "A", 101, 200, DIS),
             region("G3", "A", 1, 100, "GO:0005515", namespace=FN)]
    preds = [region("P1", "A", 1, 90, DIS),        # J(G1) = 90/100
             region("P2", "A", 50, 150, DIS),      # J(G1) = 51/150, J(G2) = 50/151: below 0.5
             region("P3", "A", 120, 200, DIS),     # J(G2) = 81/100
             region("P4", "A", 1, 100, "GO:0005515", namespace=FN),
             region("P5", "B", 1, 100, DIS)]       # protein not in gold
    pairs = match_regions(preds, golds)
    assert [(p.pred.key, p.gold.key, round(p.jaccard, 4)) for p in pairs] == [
        ("P4", "G3", 1.0), ("P1", "G1", 0.9), ("P3", "G2", 0.81)]
    # Two predictions want the same gold region: the better one wins, the other stays unmatched.
    pairs = match_regions([region("Q1", "A", 1, 95, DIS), region("Q2", "A", 1, 100, DIS)], [golds[0]])
    assert [(p.pred.key, p.gold.key) for p in pairs] == [("Q2", "G1")]
    # Equal Jaccard: the gold region with the same term wins the tie.
    tie_golds = [region("T1", "A", 1, 10, ORDER), region("T2", "A", 1, 10, DIS)]
    pairs = match_regions([region("Q3", "A", 1, 10, DIS)], tie_golds)
    assert pairs[0].gold.key == "T2"


# ── one paper, every metric by hand ───────────────────────────────────────────────────────────

GOLD = [
    region("G1", "P11111", 10, 29, DIS, ec="ECO:0006165"),                       # 20 residues, NMR
    region("G2", "P11111", 50, 59, DIS, ec="ECO:0006220"),                       # 10 residues, X-ray missing
    region("G3", "P11111", 10, 29, "GO:0005515", namespace=FN, ec="ECO:0005647"),
    region("G4", "Q22222", 1, 10, DIS, ec="ECO:0006204"),
]
PREDS = [
    region("D1", "P11111", 12, 29, DIS, ec="ECO:0005642"),                       # J 18/20, HSQC = NMR family
    region("D2", "P11111-2", 50, 64, MG, ec="ECO:0006220"),                      # J 10/15, more specific term
    region("D3", "P11111", 10, 29, "GO:0005488", namespace=FN, ec="ECO:0005647"),  # ancestor term
    region("D4", "P33333", 1, 5, DIS, ec="ECO:0006165"),                         # protein not in gold
    region("D5", "P11111", 100, 110, ORDER, ec="ECO:0006220"),                   # no gold here
]


def scored_example(**kw):
    run = {"total_cost_usd": 0.6, "duration_ms": 30000, "num_turns": 12, "verdict": "curatable"}
    return metrics.score_paper("1", GOLD, PREDS, fake_vocab(), run=run, **kw)


def test_score_paper_counts():
    p = scored_example()
    assert p["verdict_correct"] is True
    assert p["protein"] == {"tp": 1, "fp": 1, "fn": 1}          # {P11111,P33333} vs {P11111,Q22222}
    # Disorder residues. P11111: gold 10-29 + 50-59 (30), predicted 12-29 + 50-64 (33):
    # tp 18 + 10 = 28, fp 60-64 = 5, fn 10-11 = 2. Q22222: fn 10. P33333: fp 5. Order (D5) ignored.
    assert {u["acc"]: (u["tp"], u["fp"], u["fn"]) for u in p["residue_units"]} == {
        "P11111": (28, 5, 2), "P33333": (0, 5, 0), "Q22222": (0, 0, 10)}
    assert (p["region"]["tp"], p["region"]["n_pred"], p["region"]["n_gold"]) == (3, 5, 4)
    pairs = {x["pred"]: x for x in p["region"]["pairs"]}
    assert (pairs["D1"]["d_start"], pairs["D1"]["d_end"], pairs["D1"]["term"], pairs["D1"]["evidence"]) == (2, 0, "exact", "family")
    assert (pairs["D2"]["d_start"], pairs["D2"]["d_end"], pairs["D2"]["term"], pairs["D2"]["evidence"]) == (0, 5, "descendant", "exact")
    assert (pairs["D3"]["term"], pairs["D3"]["evidence"], pairs["D3"]["ontology"]) == ("ancestor", "exact", "GO")
    assert {u["key"]: u["novelty"] for u in p["region"]["unmatched"]} == {"D4": "novel_protein", "D5": "novel_region"}
    assert p["region"]["missed"] == ["G4"]
    # Function units: predicted (P11111, binding), gold (P11111, protein binding), residues shared.
    assert p["function"] == {"n_pred": 1, "n_gold": 1, "tp_pred": 0, "tp_gold": 0, "anc_tp_pred": 1, "anc_tp_gold": 1}


def test_headline_metrics_by_hand():
    h = metrics.headline([scored_example()])
    assert h["verdict_accuracy"] == 1.0
    assert (h["protein_precision"], h["protein_recall"], h["protein_f1"]) == (0.5, 0.5, 0.5)
    assert h["residue_precision"] == pytest.approx(28 / 38)
    assert h["residue_recall"] == pytest.approx(28 / 40)
    assert h["residue_f1"] == pytest.approx(56 / 78)
    # Macro over (paper, protein) units: F1 = (56/63 + 0 + 0) / 3; P over units with predictions:
    # (28/33 + 0/5) / 2; R over units with gold: (28/30 + 0/10) / 2.
    assert h["residue_f1_macro"] == pytest.approx((56 / 63) / 3)
    assert h["residue_precision_macro"] == pytest.approx((28 / 33) / 2)
    assert h["residue_recall_macro"] == pytest.approx((28 / 30) / 2)
    assert (h["region_precision"], h["region_recall"]) == (0.6, 0.75)
    assert h["region_f1"] == pytest.approx(6 / 9)
    assert (h["function_precision"], h["function_recall"], h["function_f1"]) == (0.0, 0.0, 0.0)
    assert (h["function_precision_ancestor"], h["function_recall_ancestor"], h["function_f1_ancestor"]) == (1.0, 1.0, 1.0)
    assert h["cost_per_paper_usd"] == 0.6
    assert h["region_precision_adjudicated"] == 0.6  # nothing adjudicated yet


def test_f1_when_one_side_is_empty():
    assert metrics.harmonic(0.5, 1.0) == pytest.approx(2 / 3)
    assert metrics.harmonic(None, 0.0) == 0.0 == metrics.harmonic(0.0, None)  # 2TP / (2TP + FP + FN) = 0
    assert metrics.harmonic(None, None) is None
    # Gold has a function, the run drafted none: precision undefined, recall 0, F1 0 (not missing).
    gold = [region("G", "P1", 1, 50, "GO:0003677", namespace=FN, ec="ECO:0005647")]
    paper = metrics.score_paper("1", gold, [region("D", "P1", 1, 50, DIS)], fake_vocab())
    h = metrics.headline([paper])
    assert (h["function_precision"], h["function_recall"], h["function_f1"]) == (None, 0.0, 0.0)


def test_summary_boundaries_terms_evidence_cost():
    s = metrics.summarize([scored_example()])
    b = s["boundary"]
    # |Δstart| = [2, 0, 0], |Δend| = [0, 5, 0] (sorted [0, 0, 5]); q3 by linear interpolation:
    # position 1.5 -> 0 + 0.5 * (2 - 0) = 1.0 for starts, 2.5 for ends.
    assert (b["start"]["median"], b["start"]["q1"], b["start"]["q3"]) == (0, 0, 1.0)
    assert (b["end"]["median"], b["end"]["q3"]) == (0, 2.5)
    assert b["start"]["within"] == {"0": 0.6667, "3": 1.0, "5": 1.0}
    assert b["end"]["within"] == {"0": 0.6667, "3": 0.6667, "5": 1.0}
    assert b["both_within"] == {"0": 0.3333, "3": 0.6667, "5": 1.0}
    assert s["term_relation"]["all"]["counts"] == {"exact": 1, "ancestor": 1, "descendant": 1, "sibling": 0, "unrelated": 0}
    assert s["term_relation"]["GO"]["counts"]["ancestor"] == 1
    assert s["evidence"]["counts"] == {"exact": 2, "family": 1, "different": 0, "missing": 0}
    assert s["novelty"]["unmatched_share"] == 0.4
    assert s["novelty"]["counts"]["novel_protein"] == 1
    assert s["cost"]["usd_per_correct_region"] == 0.2  # 0.6 / 3 matched regions
    assert s["cost"]["mean_duration_s"] == 30.0


def test_integrity_counts():
    drafts = [
        {"draft_id": "r/1/1", "protein": {"acc": "P1"}, "region": {"start": 1, "end": 5, "term_id": DIS, "term_namespace": "Structural state"},
         "checks": {"quotes": [{"text": "a", "found": True}], "coordinates": {"status": "ok"}, "blocking": []}},
        {"draft_id": "r/1/2", "protein": {"acc": "P1"}, "region": {"start": 1, "end": 5, "term_id": DIS, "term_namespace": "Structural state"},
         "checks": {"quotes": [{"text": "a", "found": True}, {"text": "b", "found": False}],
                    "coordinates": {"status": "ambiguous"}, "blocking": ["quote not found"]}},
        {"draft_id": "r/1/3", "protein": {"acc": "P1"}, "region": {"start": "x", "end": 5, "term_id": DIS, "term_namespace": "Structural state"},
         "checks": {"quotes": [], "coordinates": {}, "blocking": []}},
    ]
    preds = [runs.draft_region(d, "1", i) for i, d in enumerate(drafts)]
    assert [p.quotes_verified for p in preds] == [True, False, False]
    assert not preds[2].valid  # a start that is not a number makes the region invalid, not a crash
    s = metrics.summarize([metrics.score_paper("1", [], preds, fake_vocab())])
    assert s["integrity"] == {"drafts": 3, "quotes_all_verified": 0.3333, "with_blocking_problems": 0.3333,
                              "coordinates_ok_or_mapped": 0.3333, "coordinates_ambiguous_or_failed": 0.3333,
                              "coordinates_unknown": 0.3333}


def test_negative_papers_verdict():
    v = fake_vocab()
    clean = metrics.score_paper("9", [], [], v, negative=True)
    noisy = metrics.score_paper("9", [], [region("X", "P1", 1, 10, DIS)], v, negative=True)
    assert clean["verdict_correct"] and not noisy["verdict_correct"]
    h = metrics.headline([clean, noisy])
    assert h["verdict_accuracy"] == 0.5
    assert h["region_precision"] == 0.0 and h["region_recall"] is None  # all drafts on negatives are false


def test_adjudicated_precision():
    p = scored_example(decisions={"D4": "Valid", "D5": "invalid"})
    s = metrics.summarize([p])
    assert s["adjudication"]["precision_raw"] == 0.6
    assert s["adjudication"]["precision_adjudicated"] == 0.8      # (3 matched + 1 valid) / 5
    assert s["adjudication"]["precision_upper_bound"] == 0.8      # nothing unsure or undecided left
    assert s["headline"]["region_precision_adjudicated"] == 0.8
    p = scored_example(decisions={"D4": "valid", "D5": "maybe"})  # unknown word = undecided
    assert metrics.summarize([p])["adjudication"]["precision_upper_bound"] == 1.0


# ── statistics ────────────────────────────────────────────────────────────────────────────────

def test_percentile_matches_linear_interpolation():
    assert metrics.percentile([4, 1, 3, 2], 50) == 2.5
    assert metrics.percentile([1, 2, 3, 4], 25) == 1.75
    assert metrics.percentile([1, 2, 3, 4], 97.5) == pytest.approx(3.925)
    assert metrics.percentile([], 50) is None


def _paper(pmid, tp, n_pred, n_gold):
    """A minimal scored paper with region counts only."""
    return {"pmid": pmid, "negative": False, "status": "ok", "n_drafts": n_pred, "agent_verdict": None,
            "verdict_correct": n_pred > 0, "protein": {"tp": 0, "fp": 0, "fn": 0}, "residue_units": [],
            "region": {"n_pred": n_pred, "n_gold": n_gold, "tp": tp, "pairs": [], "unmatched": [], "missed": []},
            "function": {"n_pred": 0, "n_gold": 0, "tp_pred": 0, "tp_gold": 0, "anc_tp_pred": 0, "anc_tp_gold": 0},
            "integrity": {}, "cost": {"usd": None, "duration_ms": None, "num_turns": None}}


def test_bootstrap_is_deterministic_and_sensible():
    papers = [_paper(str(i), tp=i % 3, n_pred=3, n_gold=4) for i in range(30)]
    a = metrics.bootstrap(papers, n_boot=1000, seed=7)
    b = metrics.bootstrap(papers, n_boot=1000, seed=7)
    c = metrics.bootstrap(papers, n_boot=1000, seed=8)
    assert a == b and a != c
    point = metrics.headline(papers)["region_recall"]  # 30 tp / 120 gold
    assert point == 0.25
    lo, hi = a["region_recall"]
    assert lo < point < hi
    same = [_paper(str(i), tp=1, n_pred=2, n_gold=2) for i in range(10)]
    assert metrics.bootstrap(same, n_boot=200, seed=1)["region_precision"] == [0.5, 0.5]
    assert metrics.bootstrap(same, n_boot=200, seed=1)["function_precision"] is None


def test_paired_bootstrap():
    base = [_paper(str(i), tp=1, n_pred=2, n_gold=4) for i in range(20)]
    better = [_paper(str(i), tp=2, n_pred=2, n_gold=4) for i in range(20)]
    same = metrics.paired_bootstrap(base, base, n_boot=500, seed=3)["region_recall"]
    assert same["diff"] == 0 and same["ci"] == [0, 0] and same["p_value"] == 1.0
    diff = metrics.paired_bootstrap(better, base, n_boot=500, seed=3)["region_recall"]
    assert diff["diff"] == 0.25 and diff["ci"] == [0.25, 0.25]
    assert diff["a_better_share"] == 1.0
    assert diff["p_value"] == pytest.approx(2 * (1 + 0) / (500 + 1))  # no resample at or below 0
    # A better on paper 1, B on paper 2, a tie on 3. A resample's difference is (k1 - k2) / 3 for k_i
    # draws of paper i: P(<= 0) = P(>= 0) = 17/27, so p = 2 x ~0.63 capped at 1.
    a = [_paper("1", tp=2, n_pred=2, n_gold=2), _paper("2", tp=0, n_pred=2, n_gold=2), _paper("3", 1, 2, 2)]
    b = [_paper("1", tp=0, n_pred=2, n_gold=2), _paper("2", tp=2, n_pred=2, n_gold=2), _paper("3", 1, 2, 2)]
    sym = metrics.paired_bootstrap(a, b, n_boot=2000, seed=5)["region_recall"]
    assert sym["diff"] == 0.0 and sym["p_value"] == 1.0
    with pytest.raises(ValueError):
        metrics.paired_bootstrap(base, base[::-1], n_boot=10)


# ── splits and gold ───────────────────────────────────────────────────────────────────────────

def test_allocate_largest_remainder():
    assert splits.allocate({"a": 50, "b": 30, "c": 20}, 10) == {"a": 5, "b": 3, "c": 2}
    # quotas 3.5, 1.0, 0.5: floors 3, 1, 0; one draw left; a and c tie on 0.5 -> the larger cell a
    assert splits.allocate({"a": 7, "b": 2, "c": 1}, 5) == {"a": 4, "b": 1, "c": 0}
    # a 4-paper stratum among 661 gets its rounded share of 150 (quota 0.91)
    assert splits.allocate({"saxs": 4, "rest": 657}, 150) == {"saxs": 1, "rest": 149}
    assert splits.allocate({"a": 2, "b": 1}, 5) == {"a": 2, "b": 1}


def test_stratified_sample_is_seeded_and_proportional():
    papers = {str(1000 + i): {"evidence_family": "nmr" if i < 30 else "cd", "n_regions_band": str(i % 3),
                              "has_function": i % 2, "year_band": "x"} for i in range(100)}
    one = splits.stratified_sample(papers, 10, random.Random("s"))
    two = splits.stratified_sample(papers, 10, random.Random("s"))
    assert one == two and len(one) == 10 and len(set(one)) == 10
    assert sum(papers[p]["evidence_family"] == "nmr" for p in one) == 3  # 30% of the population


def test_strata_of_a_paper():
    v = fake_vocab()
    regions = [region("a", "P1", 1, 10, DIS, ec="ECO:0006165"), region("b", "P1", 20, 30, DIS, ec="ECO:0006220"),
               region("c", "P1", 1, 10, "GO:0005515", namespace=FN, ec="ECO:0005647"),
               region("d", "P1", 1, 10, "GO:0005515", namespace=FN, ec="ECO:0005647")]
    s = gold.paper_strata(regions, 2025, v)
    # structural regions: one NMR, one missing-residue -> tie -> missing_residues comes first
    assert s["evidence_family"] == "missing_residues"
    assert (s["n_regions_band"], s["has_function"], s["year_band"], s["recent"]) == ("4+", 1, ">=2025", 1)
    assert gold.paper_strata(regions[2:], 2012, v)["evidence_family"] == "other"  # only function regions
    assert [gold.region_band(n) for n in (1, 2, 3, 4)] == ["1", "2-3", "2-3", "4+"]
    assert gold.year_band(2012) == "<=2012" and gold.year_band(None) == "unknown"


def _snapshot(tmp_path: Path, entries: list[dict]):
    """A real snapshot file built from synthetic entries with the project's own builder."""
    import sqlite3

    from disprot_curation.snapshot import build
    from disprot_curation.snapshot.reader import Snapshot

    path = tmp_path / "public.sqlite"
    conn = sqlite3.connect(path)
    conn.executescript(build.SCHEMA.read_text())
    build.load_entries(conn, entries)
    conn.execute("INSERT INTO meta VALUES ('kind', 'public')")
    conn.commit()
    conn.close()
    return Snapshot.open(path=path)


def _entry(dp, acc, regions, obsolete=None):
    return {"disprot_id": dp, "acc": acc, "sequence": "M" * 300, "obsolete": obsolete, "regions": regions}


def _reg(rid, start, end, pmid, term=DIS, ns="Structural state", ec="ECO:0006165", validated=True,
         statement=True, obsolete=None):
    return {"region_id": rid, "start": start, "end": end, "term_id": term, "term_name": "t", "term_namespace": ns,
            "disprot_namespace": terms.group_of(ns) or ns, "ec_id": ec, "reference_source": "pmid",
            "reference_id": pmid, "validated": {"curator_id": "someone"} if validated else {},
            "statement": [{"type": "Results", "text": "quote"}] if statement else [], "obsolete": obsolete,
            "curator_name": "A Curator"}


def test_gold_from_snapshot(tmp_path):
    snap = _snapshot(tmp_path, [
        _entry("DP1", "P1", [_reg("DP1r001", 1, 10, "100"), _reg("DP1r002", 20, 30, "100", validated=False),
                             _reg("DP1r003", 1, 5, "200", validated=False),
                             _reg("DP1r004", 40, 50, "300", obsolete={"text": "wrong annotation"}),
                             _reg("DP1r005", 1, 9, "400", ns="Interaction partner")]),
        _entry("DP2", "P2", [_reg("DP2r001", 1, 10, "500")], obsolete={"text": "merged"}),
    ])
    # 100: validated region with statement. 200: never validated. 300: obsolete. 400: unscorable
    # namespace. 500: obsolete entry.
    assert gold.eligible_pmids(snap) == {"100"}
    rows = gold.snapshot_gold_rows(snap)
    assert [r["region_id"] for r in rows["100"]] == ["DP1r001", "DP1r002"]  # unvalidated regions count as gold
    assert "curator_name" not in json.dumps(rows) and "A Curator" not in json.dumps(rows)
    assert gold.all_referenced_pmids(snap) >= {"100", "200", "300", "400", "500"}
    path = tmp_path / "gold.csv"
    gold.write_gold_csv(path, rows, ["100"])
    back = gold.read_gold_csv(path)["100"]
    assert [(r.region_id, r.start, r.end, r.validated) for r in back] == [("DP1r001", 1, 10, True), ("DP1r002", 20, 30, False)]


# ── Europe PMC and DisTriage, without the network ─────────────────────────────────────────────

class _FakeResponse:
    def __init__(self, data):
        self.data = data

    def json(self):
        return self.data


class _FakeSession:
    def __init__(self):
        self.queries = []

    def get(self, url, params=None):
        self.queries.append(params["query"])
        record = {"pmid": "11", "pmcid": "PMC1", "isOpenAccess": "Y", "inEPMC": "Y", "license": "cc by",
                  "pubYear": "2025", "journalInfo": {"journal": {"title": "J"}},
                  "pubTypeList": {"pubType": ["research-article"]}}
        return _FakeResponse({"resultList": {"result": [record]}})


def test_europepmc_lookup_batches_and_caches(tmp_path, monkeypatch):
    monkeypatch.setenv("DISPROT_CURATION_DATA", str(tmp_path))
    session = _FakeSession()
    metas = europepmc.lookup(["11", "12"], session=session)
    assert session.queries == ["(EXT_ID:11 OR EXT_ID:12) AND SRC:MED"]
    assert europepmc.is_open_full_text(metas["11"]) and metas["11"]["journal"] == "J"
    assert metas["12"]["found"] is False and not europepmc.is_open_full_text(metas["12"])
    again = europepmc.lookup(["11", "12"], session=session)  # served from the cache
    assert len(session.queries) == 1 and again["11"]["pmcid"] == "PMC1"
    assert not europepmc.is_open_full_text({"found": True, "isOpenAccess": "N", "inEPMC": "Y", "pmcid": "PMC2"})


def test_distriage_negatives_drop_borderline(tmp_path):
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Negative pmid"
    ws.append(["Negative pmid", "Lit suggest score", "Comment"])
    ws.append(["38159591", "0.6038", None])
    ws.append(["38225149", "0.5730", "borderline"])
    ws.append(["not a pmid", "0.1", None])
    path = tmp_path / "neg.xlsx"
    wb.save(path)
    assert distriage.negatives(path) == [{"pmid": "38159591", "litsuggest_score": 0.6038, "borderline": False},
                                         {"pmid": "38225149", "litsuggest_score": 0.573, "borderline": True}]


# ── runs, report and adjudication end to end ──────────────────────────────────────────────────

def _draft(pmid, n, acc, start, end, term=DIS, ns="Structural state", ec="ECO:0006165"):
    return {"schema": "disprot-draft/0.1", "draft_id": f"RUN/{pmid}/{n}", "run_id": "RUN", "paper": {"pmid": pmid},
            "protein": {"acc": acc},
            "region": {"start": start, "end": end, "term_id": term, "term_name": "t", "term_namespace": ns,
                       "disprot_namespace": terms.group_of(ns), "ec_id": ec, "ec_name": "e", "statement": [
                           {"type": "Results", "text": "verbatim words"}]},
            "checks": {"quotes": [{"text": "verbatim words", "found": True}], "coordinates": {"status": "ok"},
                       "blocking": [], "warnings": []}}


def _write_run(root: Path, run_id: str, papers: dict[str, list[dict]], cost: float = 1.0, mode: str = "normal"):
    for pmid, drafts in papers.items():
        folder = root / run_id / pmid
        folder.mkdir(parents=True)
        (folder / "run.json").write_text(json.dumps({"pmid": pmid, "model": "m", "harness": "h", "mode": mode,
                                                     "total_cost_usd": cost, "duration_ms": 1000, "num_turns": 3,
                                                     "verdict": "curatable" if drafts else "not_curatable",
                                                     "exit_status": "ok"}))
        (folder / "drafts.jsonl").write_text("".join(json.dumps(d) + "\n" for d in drafts))


def _split_dir(tmp_path: Path) -> Path:
    """test split: papers 100 and 200; negatives: 900; frozen gold; manifest with checksums."""
    d = tmp_path / "splits"
    d.mkdir()
    cols = splits.POSITIVE_COLUMNS
    base = {"pmcid": "", "doi": "", "year": "2020", "journal": "J", "licence": "cc by", "has_function": "0",
            "year_band": "2019-2024", "new_in_release": "0", "n_regions_band": "1"}
    rows = [base | {"pmid": "100", "evidence_family": "nmr", "recent": "0", "n_gold_regions": "1"},
            base | {"pmid": "200", "evidence_family": "cd", "recent": "1", "n_gold_regions": "1"}]
    splits._write_csv(d / "curation_test.csv", cols, rows)
    splits._write_csv(d / "curation_negatives.csv", splits.NEGATIVE_COLUMNS, [{"pmid": "900", "n_gold_regions": 0}])
    gold_rows = {"100": [{"pmid": "100", "acc": "P1", "region_key": "DP1/0", "region_id": "DP1r001", "start": 1,
                          "end": 100, "term_id": DIS, "term_namespace": "Structural state", "ec_id": "ECO:0006165",
                          "validated": 1}],
                 "200": [{"pmid": "200", "acc": "P2", "region_key": "DP2/0", "region_id": "DP2r001", "start": 1,
                          "end": 50, "term_id": DIS, "term_namespace": "Structural state", "ec_id": "ECO:0006204",
                          "validated": 1}]}
    gold.write_gold_csv(d / splits.GOLD_FILE, gold_rows, ["100", "200"])
    sha = lambda name: hashlib.sha256((d / name).read_bytes()).hexdigest()  # noqa: E731
    manifest = {"splits": {"test": {"file": "curation_test.csv", "sha256": sha("curation_test.csv")},
                           "negatives": {"file": "curation_negatives.csv", "sha256": sha("curation_negatives.csv")}},
                "gold": {"file": splits.GOLD_FILE, "sha256": sha(splits.GOLD_FILE)}}
    (d / splits.MANIFEST_FILE).write_text(json.dumps(manifest))
    return d


def test_report_scores_missing_papers_as_failures(tmp_path):
    split_dir, root = _split_dir(tmp_path), tmp_path / "runs"
    _write_run(root, "A", {"100": [_draft("100", 1, "P1", 1, 100)]})                 # 200 missing
    _write_run(root, "B", {"100": [_draft("100", 1, "P1", 1, 60)], "200": [_draft("200", 1, "P2", 1, 50)]})
    result = report.run_report("test", ["A", "B"], root=root, split_dir=split_dir, vocab=fake_vocab(), n_boot=200,
                               decisions_dir=tmp_path / "bench")
    a, b = result["runs"]["A"], result["runs"]["B"]
    assert a["missing_papers"] == ["200"] and a["overall"]["status"] == {"ok": 1, "missing": 1}
    assert a["overall"]["headline"]["verdict_accuracy"] == 0.5          # the missing paper counts as a failure
    assert a["overall"]["headline"]["region_recall"] == 0.5             # 1 of 2 gold regions
    assert b["overall"]["headline"]["region_recall"] == 1.0             # 1-60 vs 1-100: Jaccard 0.6
    assert b["overall"]["boundary"]["end"]["median"] == 20              # |60 - 100| and 0
    assert a["subsets"]["recent"]["papers"] == 1 and a["subsets"]["recent"]["headline"]["region_recall"] == 0.0
    assert set(a["strata"]["evidence_family"]) == {"cd", "nmr"}
    comp = result["comparisons"][0]
    assert (comp["a"], comp["b"]) == ("A", "B") and comp["metrics"]["region_recall"]["diff"] == -0.5
    text = report.markdown(result)
    assert "missing papers (scored as failures): 200" in text and "| A | m | normal | 1/1/0 |" in text


def test_report_refuses_foreign_runs_and_changed_splits(tmp_path):
    split_dir, root = _split_dir(tmp_path), tmp_path / "runs"
    _write_run(root, "C", {"100": [], "555": []})
    with pytest.raises(report.SplitMismatch, match="outside this split"):
        report.run_report("test", ["C"], root=root, split_dir=split_dir, vocab=fake_vocab(), n_boot=50,
                          decisions_dir=tmp_path / "bench")
    result = report.run_report("test", ["C"], root=root, split_dir=split_dir, vocab=fake_vocab(), n_boot=50,
                               allow_extra=True, decisions_dir=tmp_path / "bench")
    assert result["runs"]["C"]["ignored_extra_papers"] == ["555"]
    _write_run(root, "D", {"777": []})
    with pytest.raises(report.SplitMismatch):
        report.run_report("test", ["D"], root=root, split_dir=split_dir, vocab=fake_vocab(), n_boot=50,
                          allow_extra=True, decisions_dir=tmp_path / "bench")
    with open(split_dir / "curation_test.csv", "a") as fh:
        fh.write("300,,,2020,J,,nmr,1,0,2019-2024,0,0,1\n")
    with pytest.raises(report.SplitMismatch, match="differ from the manifest"):
        report.run_report("test", ["C"], root=root, split_dir=split_dir, vocab=fake_vocab(), n_boot=50,
                          allow_extra=True, decisions_dir=tmp_path / "bench")


def test_report_with_negatives(tmp_path):
    split_dir, root = _split_dir(tmp_path), tmp_path / "runs"
    _write_run(root, "E", {"100": [_draft("100", 1, "P1", 1, 100)], "200": [_draft("200", 1, "P2", 1, 50)],
                           "900": [_draft("900", 1, "P9", 1, 10)]})
    result = report.run_report("test,negatives", ["E"], root=root, split_dir=split_dir, vocab=fake_vocab(),
                               n_boot=50, decisions_dir=tmp_path / "bench")
    e = result["runs"]["E"]
    assert result["negatives"] == 1 and result["split"] == "test+negatives"
    assert e["positives"]["headline"]["verdict_accuracy"] == 1.0
    assert e["negatives"]["headline"]["verdict_accuracy"] == 0.0   # a draft survived on a negative paper
    assert e["overall"]["headline"]["region_precision"] == pytest.approx(2 / 3)


def test_repeat_compares_two_runs_of_one_set_up(tmp_path):
    split_dir, root = _split_dir(tmp_path), tmp_path / "runs"
    # Paper 100: both runs draw DisProt's 1-100 (B ends at 98); A also draws 200-260, which B does not.
    # Paper 200: B failed, so it is left out of both runs.
    _write_run(root, "A", {"100": [_draft("100", 1, "P1", 1, 100), _draft("100", 2, "P1", 200, 260)],
                           "200": [_draft("200", 1, "P2", 1, 50)]})
    _write_run(root, "B", {"100": [_draft("100", 1, "P1", 1, 98)], "200": []})
    failed = root / "B" / "200" / "run.json"
    failed.write_text(json.dumps({**json.loads(failed.read_text()), "exit_status": "no_output"}))
    result = report.run_report("test", ["A", "B"], root=root, split_dir=split_dir, vocab=fake_vocab(), n_boot=50,
                               decisions_dir=tmp_path / "bench")
    out = repeat.compare(result, "A", "B", root=root, n_boot=200)
    assert out["papers_both_finished"] == 1
    assert out["measures"]["region_recall"]["diff"] == 0.0           # both found the one DisProt region
    c = out["changes"]
    assert (c["drafts_differ"], c["region_count_differs"], c["found_set_differs"], c["verdict_differs"]) == (1, 1, 0, 0)
    assert (c["found_by_both"], c["found_by_both_same_details"], c["found_by_both_other_details"]) == (1, 0, 1)
    g = out["agreement"]
    # A's 1-100 and B's 1-98 agree and both match DisProt; A's 200-260 is A's alone and matches nothing.
    assert g["both_runs"] == {"regions": 2, "match_disprot": 2, "share": 1.0}
    assert (g["one_run"]["regions"], g["one_run"]["share"], g["one_run"]["papers"], g["difference"]) == (1, 0.0, 1, 1.0)
    assert "1 of 2 papers finished by both" in repeat.markdown(out)
    none_left = repeat.compare(result, "A", "B", root=root, n_boot=50, leave_out={"100"})
    assert none_left["papers_both_finished"] == 0 and none_left["agreement"]["difference"] is None
    assert "left out: 100" in repeat.markdown(none_left)
    with pytest.raises(KeyError, match="no run 'Z'"):
        repeat.compare(result, "A", "Z", root=root)


def test_report_refuses_unknown_split_names(tmp_path):
    split_dir, root = _split_dir(tmp_path), tmp_path / "runs"
    _write_run(root, "G", {"100": []})
    for bad in ("tset", "test,nope", " , "):
        with pytest.raises(report.SplitMismatch, match="Unknown split"):
            report.run_report(bad, ["G"], root=root, split_dir=split_dir, vocab=fake_vocab(), n_boot=50)


def test_hand_made_set_is_frozen_and_scored_apart(tmp_path):
    """A private set: freeze writes its manifest; results default to <set>/results/, not benchmarks/."""
    mine = _split_dir(tmp_path)
    (mine / splits.MANIFEST_FILE).unlink()
    manifest = splits.freeze(mine)
    assert manifest["splits"]["test"]["papers"] == 2 and manifest["gold"] == {
        "file": splits.GOLD_FILE, "sha256": hashlib.sha256((mine / splits.GOLD_FILE).read_bytes()).hexdigest(),
        "rows": 2, "papers": 2}
    assert splits.check(mine) == []
    with pytest.raises(SystemExit, match="already frozen"):
        splits.freeze(mine)
    root = tmp_path / "runs"
    _write_run(root, "H", {"100": [_draft("100", 1, "P1", 1, 100)], "200": []})
    result = report.run_report("test", ["H"], root=root, split_dir=mine, vocab=fake_vocab(), n_boot=50,
                               decisions_dir=tmp_path / "bench")
    assert result["runs"]["H"]["overall"]["headline"]["region_recall"] == 0.5
    assert report.default_out("test", ["H"], mine) == mine / "results" / "curation_test_H.json"
    assert report.default_out("test", ["H", "I"]) == report.results_dir() / "curation_test_H__I.json"
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / splits.GOLD_FILE).write_text("pmid,acc,start,end\n1,P1,1,10\n")
    (bad / "curation_test.csv").write_text("pmid\n1\n")
    with pytest.raises(SystemExit, match="term_id, term_namespace, ec_id"):
        splits.freeze(bad)


def test_run_loader_statuses(tmp_path):
    root = tmp_path / "runs"
    _write_run(root, "F", {"100": [_draft("100", 1, "P1", 1, 10)], "200": []})
    (root / "F" / "200" / "drafts.jsonl").write_text("{not json\n")
    (root / "F" / "300").mkdir()
    run300 = root / "F" / "400"
    run300.mkdir()
    (run300 / "run.json").write_text(json.dumps({"exit_status": "error"}))
    assert runs.list_papers("F", root) == ["100", "200", "300", "400"]
    assert runs.load_paper("F", "100", root).status == "ok"
    assert runs.load_paper("F", "200", root).status == "error"
    assert runs.load_paper("F", "300", root).status == "missing"
    assert runs.load_paper("F", "400", root).status == "error"
    assert runs.load_paper("F", "999", root).status == "missing"
    with pytest.raises(ValueError):
        runs.run_dir("../escape", root)


def test_adjudication_export_keeps_and_copies_decisions(tmp_path, monkeypatch):
    monkeypatch.setenv("DISPROT_CURATION_DATA", str(tmp_path))
    paper = scored_example()
    gold_by = {"1": GOLD}
    rows = adjudicate.export_rows([paper], {"1": PREDS}, gold_by)
    assert [r["draft_id"] for r in rows] == ["D4", "D5"]
    assert rows[0]["link"] == "https://europepmc.org/article/MED/1" and rows[0]["novelty"] == "novel_protein"
    # An earlier decision in another run for the same prediction is copied; this run's own wins.
    other = [dict(rows[0], draft_id="OTHER/1/4", decision="valid", note="seen")]
    adjudicate.write_rows(adjudicate.adjudication_path("OTHER"), other)
    adjudicate.write_rows(adjudicate.adjudication_path("THIS"), [dict(rows[1], decision="unsure")])
    merged = adjudicate.merge_previous([dict(r) for r in rows], "THIS")
    assert (merged[0]["decision"], merged[0]["decision_source"]) == ("valid", "copied from run OTHER")
    assert merged[1]["decision"] == "unsure"
    adjudicate.write_rows(adjudicate.adjudication_path("THIS"), merged)
    assert adjudicate.read_decisions("THIS") == {"D4": "valid", "D5": "unsure"}
    assert adjudicate.status("THIS")["valid"] == 1


def test_split_files_are_consistent_with_manifest():
    """The committed splits: checksums, sizes and no dev/test overlap (skipped before they exist)."""
    d = splits.splits_dir()
    if not (d / splits.MANIFEST_FILE).is_file():
        pytest.skip("splits not built")
    assert splits.check(d) == []
    manifest = json.loads((d / splits.MANIFEST_FILE).read_text())
    test, dev = splits.read_split("test"), splits.read_split("dev")
    assert len(test) == manifest["splits"]["test"]["papers"] == splits.N_TEST
    assert len(dev) == splits.N_DEV
    assert not {r["pmid"] for r in test} & {r["pmid"] for r in dev}
    assert all(r["recent"] == "0" and r["new_in_release"] == "0" for r in dev)
    gold_pmids = set(gold.read_gold_csv(d / splits.GOLD_FILE))
    assert {r["pmid"] for r in test + dev + splits.read_split("recent")} <= gold_pmids
    assert not {r["pmid"] for r in splits.read_split("negatives")} & gold_pmids
    every = {r["pmid"] for name in splits.SPLIT_FILES for r in splits.read_split(name)}
    assert not every & splits.DEVELOPMENT_PMIDS  # papers the skill was tuned on are never scored
    assert set(manifest["development_papers"]["pmids"]) == splits.DEVELOPMENT_PMIDS
    with open(d / splits.GOLD_FILE) as fh:
        assert "curator" not in fh.readline()  # no curator columns in public files

"""Tests for coords/: UniProt entries, SIFTS missing residues, coordinate mapping, the skill scripts and the
benchmark helpers. Offline: every download is served from tiny synthetic fixtures (tests/fixtures/coords)
placed in a temporary cache, with DISPROT_CURATION_OFFLINE=1 so nothing can reach the network.

The made-up protein X9TST1 (30 residues):  MKLLV AYSTR PEDGH WNQCF IKLMP RSTVE
signal peptide 1-5, propeptide 6-8, chain 9-30. The made-up PDB entry 9tst has two chains of it (UniProt
6-30 after a 3-residue tag) and a peptide chain; see the comment in sifts_9tst.xml.
"""

from __future__ import annotations

import copy
import gzip
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from disprot_curation.coords import mapping, net, resolve, sifts, uniprot, validate
from disprot_curation.coords.mapping import map_range, parse_residue

FIX = Path(__file__).parent / "fixtures" / "coords"
ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skill" / "disprot-curate" / "scripts"
SEQ = "MKLLVAYSTRPEDGHWNQCFIKLMPRSTVE"

network = pytest.mark.skipif(os.environ.get("DISPROT_CURATION_NETWORK_TESTS") != "1",
                             reason="network test: set DISPROT_CURATION_NETWORK_TESTS=1")


def _cache_uniprot(folder: Path, acc: str, body: dict | None, status: int = 200) -> None:
    raw = {"http_status": status, "release": "test", "fetched_at": "2026-12-01T00:00:00Z", "data": body}
    (folder / f"{acc}.json").write_text(json.dumps(raw))


def _public_snapshot(data_dir: Path) -> None:
    """A tiny public snapshot: X9TST1 is DisProt entry DP99999 with one region."""
    from disprot_curation.snapshot.build import SCHEMA

    path = data_dir / "snapshot" / "public.sqlite"
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA.read_text())
    conn.execute("INSERT INTO meta VALUES ('kind', 'public')")
    conn.execute("INSERT INTO proteins (disprot_id, acc, name, obsolete) VALUES ('DP99999', 'X9TST1', 'test', 0)")
    conn.execute("""INSERT INTO regions (region_key, region_id, disprot_id, acc, start, "end", ec_id, raw_json)
                    VALUES ('DP99999/0', 'DP99999r001', 'DP99999', 'X9TST1', 6, 10, 'ECO:0006220', '{}')""")
    conn.commit()
    conn.close()


@pytest.fixture
def data(tmp_path, monkeypatch):
    """A data directory whose cache holds the fixtures; network switched off."""
    monkeypatch.setenv("DISPROT_CURATION_DATA", str(tmp_path))
    monkeypatch.setenv("DISPROT_CURATION_OFFLINE", "1")
    folder = tmp_path / "cache" / "uniprot"
    folder.mkdir(parents=True)
    _cache_uniprot(folder, "X9TST1", json.loads((FIX / "uniprot_X9TST1.json").read_text()))
    _cache_uniprot(folder, "X9TST9", json.loads((FIX / "uniprot_X9TST9_merged.json").read_text()), status=303)
    folder = tmp_path / "cache" / "sifts"
    folder.mkdir(parents=True)
    with gzip.open(folder / "9tst.xml.gz", "wb") as fh:
        fh.write((FIX / "sifts_9tst.xml").read_bytes())
    shutil.copy(FIX / "pdbe_residue_listing_9tst.json", folder / "9tst.residue_listing.json")
    sifts._parse.cache_clear()
    sifts._author_numbers.cache_clear()
    yield tmp_path
    sifts._parse.cache_clear()
    sifts._author_numbers.cache_clear()


@pytest.fixture
def entry(data):
    return uniprot.fetch_entry("X9TST1")


def _entry_with(entry: dict, features: list[dict]) -> dict:
    out = copy.deepcopy(entry)
    out["features"] = features
    return out


# ── UniProt ──────────────────────────────────────────────────────────────────────────────────────

def test_fetch_entry_summarises_the_entry(entry):
    assert entry["status"] == "current" and entry["acc"] == "X9TST1" and entry["reviewed"] is True
    assert entry["sequence"] == SEQ and entry["length"] == 30
    assert entry["gene"] == "tst1" and entry["organism"] == "synthetic construct"
    assert len(entry["sequence_md5"]) == 32
    assert [(f["type"], f["start"], f["end"]) for f in entry["features"]] == [
        ("Signal", 1, 5), ("Propeptide", 6, 8), ("Chain", 9, 30)]  # Helix is not a processing feature


def test_fetch_entry_follows_a_merged_accession(data):
    entry = uniprot.fetch_entry("x9tst9")
    assert entry["status"] == "merged" and entry["acc"] == "X9TST1" and entry["query"] == "X9TST9"
    assert "merged" in entry["notes"][0] and entry["sequence"] == SEQ


def test_fetch_entry_reports_deleted_split_missing_and_invalid(data):
    folder = data / "cache" / "uniprot"
    _cache_uniprot(folder, "X9DEL1", {"entryType": "Inactive", "primaryAccession": "X9DEL1",
                                      "inactiveReason": {"inactiveReasonType": "DELETED", "deletedReason": "test"}})
    _cache_uniprot(folder, "X9DMG1", {"entryType": "Inactive", "primaryAccession": "X9DMG1", "inactiveReason": {
        "inactiveReasonType": "DEMERGED", "mergeDemergeTo": ["X9TST1", "X9PEP1"]}})
    _cache_uniprot(folder, "X9NON1", None, status=404)
    assert uniprot.fetch_entry("X9DEL1")["status"] == "deleted"
    split = uniprot.fetch_entry("X9DMG1")
    assert split["status"] == "demerged" and split["replaced_by"] == ["X9TST1", "X9PEP1"] and split["sequence"] is None
    assert uniprot.fetch_entry("X9NON1")["status"] == "not_found"
    assert uniprot.fetch_entry("not an accession")["status"] == "invalid"


def test_offline_mode_never_downloads(data):
    with pytest.raises(net.FetchError):
        uniprot.fetch_entry("X9ABC1")


def test_mature_offsets_from_signal_and_propeptide(entry):
    assert [o for o, _ in uniprot.mature_offsets(entry)] == [5, 8]


def test_search_lists_reviewed_entries_first(data, monkeypatch):
    queries = []

    class Reply:
        status_code = 200

        def __init__(self, results):
            self.results = results

        def json(self):
            return {"results": self.results}

    def fake_get(url, params=None, **kwargs):
        queries.append(params)
        reviewed = "reviewed:true" in params["query"]
        acc = "X9TST1" if reviewed else "X9TRE1"
        return Reply([{"primaryAccession": acc, "entryType": "UniProtKB reviewed (Swiss-Prot)" if reviewed else
                       "UniProtKB unreviewed (TrEMBL)", "organism": {"scientificName": "Homo sapiens"},
                       "sequence": {"length": 30}}])

    monkeypatch.setattr(net, "get", fake_get)
    found = uniprot.search("p53 (TP53)", organism="Homo sapiens", limit=3)
    assert [c["acc"] for c in found] == ["X9TST1", "X9TRE1"] and found[0]["reviewed"] and not found[1]["reviewed"]
    assert queries[0]["query"] == '(p53 TP53) AND (organism_name:"Homo sapiens") AND (reviewed:true)'
    assert queries[1]["size"] == "2"
    uniprot.search("p53", organism="9606", limit=1)
    assert queries[-1]["query"] == "(p53) AND (organism_id:9606) AND (reviewed:true)"


# ── SIFTS ────────────────────────────────────────────────────────────────────────────────────────

def test_residue_map_reads_chains_tags_and_annotations(data):
    chains = sifts.residue_map("9TST")
    assert list(chains) == ["A", "B", "C"] and len(chains["A"]) == 28
    tag = chains["A"][0]
    assert tag.acc is None and "Expression tag" in tag.annotations and not tag.observed
    first = chains["A"][3]
    assert (first.acc, first.position, first.author_number, first.observed) == ("X9TST1", 6, None, False)
    filled = sifts.residue_map("9tst", with_author_numbers=True)["A"][3]
    assert filled.author_number == 1  # from the PDBe residue listing, since SIFTS has none for unobserved residues


def test_unobserved_segments_per_chain_and_all_chains(data):
    u = sifts.unobserved_segments("9tst", "X9TST1")
    a, b = u["chains"]
    assert a["chain"] == "A" and a["construct"] == [[6, 30]]
    assert a["unobserved"] == [[6, 10], [18, 19], [29, 30]] and a["observed"] == [[11, 17], [20, 28]]
    assert a["residues_without_uniprot"] == 3 and a["annotations"] == {"Engineered mutation": 1}
    assert b["unobserved"] == [[6, 12], [18, 19]]
    assert u["all_chains"]["unobserved"] == [[6, 10], [18, 19]]  # observed in no chain
    assert u["other_accessions"] == {"X9PEP1": ["C"]}


def test_unobserved_segments_chain_choice_and_unmapped(data):
    assert [c["chain"] for c in sifts.unobserved_segments("9tst", "X9TST1", chain="B")["chains"]] == ["B"]
    wrong_chain = sifts.unobserved_segments("9tst", "X9TST1", chain="C")
    assert wrong_chain["chains"] == [] and "Chain C" in wrong_chain["notes"][0]
    other = sifts.unobserved_segments("9tst", "X9ZZZ1")
    assert other["chains"] == [] and "X9PEP1" in other["notes"][0]


def test_author_to_uniprot(data):
    assert sifts.author_to_uniprot("9tst", "A", 1)["position"] == 6  # unobserved: number from the residue listing
    assert sifts.author_to_uniprot("9tst", "A", "6")["position"] == 11
    assert sifts.author_to_uniprot("9tst", "B", 6)["position"] == 6
    assert sifts.author_to_uniprot("9tst", "A", -2)["acc"] is None  # expression tag
    assert sifts.author_to_uniprot("9tst", "A", 99) is None
    assert sifts.author_to_uniprot("9tst", "A", "7A") is None  # insertion code not present
    with pytest.raises(ValueError):
        sifts.author_to_uniprot("9tst", "A", "seven")


def test_missing_residues_flags_short_segments(data):
    out = sifts.missing_residues("9tst", "X9TST1", chain="A")
    assert out["status"] == "ok" and out["chains_agree"]
    assert [(s["start"], s["end"], s["where"], s["short"]) for s in out["chains"][0]["unobserved"]] == [
        (6, 10, "N-terminal", True), (18, 19, "internal", True), (29, 30, "C-terminal", True)]
    relaxed = sifts.missing_residues("9tst", "X9TST1", chain="A", min_length=2)
    assert not any(s["short"] for s in relaxed["chains"][0]["unobserved"])
    both = sifts.missing_residues("9tst", "X9TST1")
    assert not both["chains_agree"] and "curator should choose" in both["notes"][-1]
    assert sifts.missing_residues("9tst", "X9ZZZ1")["status"] == "not_mapped"


def test_sifts_helpers(data):
    assert sifts.segments([9, 3, 4, 5]) == [[3, 5], [9, 9]] and sifts.segments([]) == []
    assert sifts.normalise_pdb_id(" 5EFM") == "5efm" and sifts.normalise_pdb_id("pdb_00005efm") == "5efm"
    with pytest.raises(ValueError):
        sifts.normalise_pdb_id("14782")
    (data / "cache" / "sifts" / "8zzz.missing").write_text("404")
    with pytest.raises(sifts.SiftsNotFound):
        sifts.residue_map("8zzz")


# ── map_range ────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("given", ["Y34", "Tyr34", "tyr-34", ("Y", 34), {"residue": "Y", "position": 34}])
def test_parse_residue(given):
    assert parse_residue(given) == ("Y", 34)


@pytest.mark.parametrize("bad", ["X34", "Foo34", "34", "Y"])
def test_parse_residue_rejects(bad):
    with pytest.raises(ValueError):
        parse_residue(bad)


def test_uniprot_frame_without_named_residues_is_ok_but_unchecked(entry):
    out = map_range("X9TST1", 6, 15, "uniprot", entry=entry)
    assert (out["status"], out["start"], out["end"], out["offset"]) == ("ok", 6, 15, 0)
    assert "No residue named, mapping unchecked." in out["notes"]


def test_uniprot_frame_with_matching_residues(entry):
    out = map_range("X9TST1", 6, 16, "uniprot", named_residues=["Y7", "Trp16"], entry=entry)
    assert out["status"] == "ok" and out["anchors_checked"] == 2 and out["anchors_passed"] == 2


def test_uniprot_frame_finds_the_initiator_methionine_shift(entry):
    # The paper does not count Met1: its Y6 and W15 are UniProt Y7 and W16.
    out = map_range("X9TST1", 5, 15, "uniprot", named_residues=["Y6", "W15"], entry=entry)
    assert (out["status"], out["start"], out["end"], out["offset"]) == ("mapped", 6, 16, 1)
    assert "initiator methionine" in out["method"]


def test_uniprot_frame_finds_mature_numbering(entry):
    # Numbered from the end of the signal peptide: mature Y2 and W11 are UniProt Y7 and W16.
    out = map_range("X9TST1", 1, 10, "uniprot", named_residues=["Y2", "W11"], entry=entry)
    assert (out["status"], out["start"], out["end"], out["offset"]) == ("mapped", 6, 15, 5)
    assert "signal" in out["method"]


def test_uniprot_frame_ambiguous_when_two_shifts_fit():
    entry = {"acc": "X9GAG1", "status": "current", "sequence": "GAGAGAGAGA", "length": 10, "features": [], "notes": []}
    out = map_range("X9GAG1", 2, 4, "uniprot", named_residues=["G2"], entry=entry)
    assert out["status"] == "ambiguous" and out["start"] is None
    assert sorted(c["offset"] for c in out["candidates"]) == [-1, 1]


def test_uniprot_frame_fails_when_nothing_fits(entry):
    out = map_range("X9TST1", 1, 5, "uniprot", named_residues=["W3"], entry=entry)
    assert out["status"] == "failed" and out["start"] is None and out["anchors_passed"] == 0
    assert any("W3 is L at UniProt 3" in n for n in out["notes"])


def test_bounds_are_checked(entry):
    assert map_range("X9TST1", 25, 35, "uniprot", entry=entry)["status"] == "failed"
    assert map_range("X9TST1", 0, 5, "uniprot", entry=entry)["status"] == "failed"
    assert map_range("X9TST1", 10, 5, "uniprot", entry=entry)["status"] == "failed"
    assert map_range("X9TST1", 20, 28, "construct", offset=5, entry=entry)["status"] == "failed"


def test_mature_frame_is_ambiguous_between_signal_and_propeptide(entry):
    out = map_range("X9TST1", 1, 10, "mature", entry=entry)
    assert out["status"] == "ambiguous"
    assert [(c["start"], c["end"]) for c in out["candidates"]] == [(6, 15), (9, 18)]


def test_mature_frame_named_residue_decides(entry):
    out = map_range("X9TST1", 1, 10, "mature", named_residues=["Y2"], entry=entry)
    assert (out["status"], out["start"], out["end"]) == ("mapped", 6, 15)
    assert "Only one named residue" in " ".join(out["notes"])


def test_mature_frame_with_signal_peptide_only(entry):
    signal_only = _entry_with(entry, [f for f in entry["features"] if f["type"] == "Signal"])
    out = map_range("X9TST1", 1, 10, "mature", entry=signal_only)
    assert (out["status"], out["start"], out["end"], out["offset"]) == ("mapped", 6, 15, 5)


def test_mature_frame_needs_processing_features(entry):
    out = map_range("X9TST1", 1, 10, "mature", entry=_entry_with(entry, []))
    assert out["status"] == "failed" and "cannot be converted" in out["notes"][-1]


def test_construct_frame_with_offset(entry):
    out = map_range("X9TST1", 1, 10, "construct", offset=5, named_residues=["Y2"], entry=entry)
    assert (out["status"], out["start"], out["end"], out["method"]) == ("mapped", 6, 15, "construct offset +5 as given")
    bad = map_range("X9TST1", 1, 10, "construct", offset=5, named_residues=["W2"], entry=entry)
    assert bad["status"] == "failed"


def test_construct_frame_from_sequence_with_tag(entry):
    construct = "GSH" + SEQ[5:]  # tag, then UniProt 6-30: construct residue 4 is UniProt 6
    out = map_range("X9TST1", 4, 13, "construct", construct_sequence=construct, entry=entry)
    assert (out["status"], out["start"], out["end"], out["offset"]) == ("mapped", 6, 15, 2)
    into_tag = map_range("X9TST1", 1, 10, "construct", construct_sequence=construct, entry=entry)
    assert into_tag["status"] == "failed" and "Only 4-10 map, to UniProt 6-12" in " ".join(into_tag["notes"])


def test_construct_frame_from_fragments(entry):
    for fragment in ("1:AYSTRPEDGH", "AYSTRPEDGH"):
        out = map_range("X9TST1", 1, 10, "construct", fragments=[fragment], entry=entry)
        assert (out["status"], out["start"], out["end"], out["offset"]) == ("mapped", 6, 15, 5)
    missing = map_range("X9TST1", 1, 10, "construct", fragments=["WWWWWW"], entry=entry)
    assert missing["status"] == "failed" and "not in the UniProt sequence" in missing["notes"][0]


def test_construct_frame_sources_that_disagree(entry):
    out = map_range("X9TST1", 1, 10, "construct", offset=4, fragments=["1:AYSTRPEDGH"], entry=entry)
    assert out["status"] == "ambiguous" and any("disagree" in n for n in out["notes"])
    decided = map_range("X9TST1", 1, 10, "construct", offset=4, fragments=["1:AYSTRPEDGH"],
                        named_residues=["Y2"], entry=entry)
    assert (decided["status"], decided["offset"]) == ("mapped", 5)


def test_construct_frame_needs_an_offset_source(entry):
    out = map_range("X9TST1", 1, 10, "construct", entry=entry)
    assert out["status"] == "failed" and "needs an offset" in out["notes"][-1]


def test_pdb_author_frame_through_sifts(entry):
    # Chain A is numbered from 1 at UniProt 6; chain B has no residue 1, so only chain A answers.
    out = map_range("X9TST1", 1, 5, "pdb_author", named_residues=["A1", "R5"], pdb_id="9TST", entry=entry)
    assert (out["status"], out["start"], out["end"], out["offset"]) == ("mapped", 6, 10, 5)
    assert out["anchors_passed"] == 2 and out["pdb"]["pdb_id"] == "9tst" and "chain A" in out["method"]


def test_pdb_author_frame_chains_that_disagree(entry):
    out = map_range("X9TST1", 6, 10, "pdb_author", pdb_id="9tst", entry=entry)
    assert out["status"] == "ambiguous"
    assert sorted((c["start"], c["end"], c["chains"][0]) for c in out["candidates"]) == [(6, 10, "B"), (11, 15, "A")]
    chosen = map_range("X9TST1", 6, 10, "pdb_author", pdb_id="9tst", chain="B", entry=entry)
    assert (chosen["status"], chosen["start"], chosen["end"], chosen["offset"]) == ("mapped", 6, 10, 0)


def test_pdb_author_frame_failures(entry):
    tag = map_range("X9TST1", -2, 2, "pdb_author", pdb_id="9tst", chain="A", entry=entry)
    assert tag["status"] == "failed" and "no UniProt mapping" in " ".join(tag["notes"])
    assert "needs the PDB id" in map_range("X9TST1", 1, 5, "pdb_author", entry=entry)["notes"][-1]


def test_unknown_frame(entry):
    none_named = map_range("X9TST1", 1, 10, "unknown", entry=entry)
    assert none_named["status"] == "ambiguous" and none_named["candidates"][0]["offset"] == 0
    unique = map_range("X9TST1", 1, 10, "unknown", named_residues=["Y2", "W11", "C14"], entry=entry)
    assert (unique["status"], unique["start"], unique["end"], unique["offset"]) == ("mapped", 6, 15, 5)
    several = map_range("X9TST1", 1, 5, "unknown", named_residues=["L3"], entry=entry)
    assert several["status"] == "ambiguous" and [c["offset"] for c in several["candidates"]] == [0, 1, 20]


def test_bad_input_and_missing_entries(data, entry):
    assert map_range("X9TST1", 1, 5, "paper", entry=entry)["status"] == "failed"
    assert map_range("X9TST1", 1, 5, "uniprot", named_residues=["X3"], entry=entry)["status"] == "failed"
    folder = data / "cache" / "uniprot"
    _cache_uniprot(folder, "X9DEL1", {"entryType": "Inactive", "primaryAccession": "X9DEL1",
                                      "inactiveReason": {"inactiveReasonType": "DELETED"}})
    gone = map_range("X9DEL1", 1, 5, "uniprot")
    assert gone["status"] == "failed" and "deleted" in gone["notes"][0]
    offline = map_range("X9ABC1", 1, 5, "uniprot")
    assert offline["status"] == "failed" and "not available" in offline["notes"][0]


def test_every_result_says_how_it_was_obtained(entry):
    for out in (map_range("X9TST1", 6, 15, "uniprot", entry=entry),
                map_range("X9TST1", 1, 10, "construct", offset=5, entry=entry),
                map_range("X9TST1", 5, 15, "uniprot", named_residues=["Y6", "W15"], entry=entry)):
        assert out["start"] is not None and out["method"]


# ── protein resolution ───────────────────────────────────────────────────────────────────────────

def test_resolve_by_accession_gives_disprot_id_but_no_regions(data):
    _public_snapshot(data)
    out = resolve.resolve_protein(acc="X9TST9")
    assert out["disprot_checked"] and out["candidates"][0]["acc"] == "X9TST1"
    assert out["candidates"][0]["disprot_id"] == "DP99999" and out["candidates"][0]["uniprot_status"] == "merged"
    assert "DP99999r001" not in json.dumps(out) and "region" not in json.dumps(out)


def test_resolve_by_name_without_snapshot(data, monkeypatch):
    monkeypatch.setattr(uniprot, "search", lambda q, organism=None, limit=10: [
        {"acc": "X9TST1", "reviewed": True, "protein_name": "test", "gene": "tst1", "organism": "x", "length": 30}])
    out = resolve.resolve_protein(query="test protein")
    assert out["candidates"][0]["acc"] == "X9TST1" and not out["disprot_checked"]
    _public_snapshot(data)
    assert resolve.resolve_protein(query="test protein")["candidates"][0]["disprot_id"] == "DP99999"


# ── skill scripts ────────────────────────────────────────────────────────────────────────────────

def _script(name: str, *args: str, data_dir: Path) -> tuple[int, dict]:
    env = os.environ | {"DISPROT_CURATION_DATA": str(data_dir), "DISPROT_CURATION_OFFLINE": "1"}
    done = subprocess.run([sys.executable, str(SCRIPTS / name), *args], capture_output=True, text=True,
                          cwd=data_dir, env=env, timeout=60)
    return done.returncode, json.loads(done.stdout)


def test_pdb_missing_script(data):
    code, out = _script("pdb_missing.py", "--pdb", "9TST", "--acc", "X9TST1", data_dir=data)
    assert code == 0 and out["status"] == "ok" and out["all_chains"]["unobserved"][0]["start"] == 6
    code, out = _script("pdb_missing.py", "--pdb", "9TST", "--acc", "X9ZZZ1", data_dir=data)
    assert code == 1 and out["status"] == "not_mapped"


def test_map_coordinates_script(data):
    code, out = _script("map_coordinates.py", "--acc", "X9TST1", "--start", "1", "--end", "10", "--frame",
                        "construct", "--offset", "5", "--residue", "Y2", data_dir=data)
    assert code == 0 and (out["status"], out["start"], out["end"]) == ("mapped", 6, 15)
    code, out = _script("map_coordinates.py", "--acc", "X9TST1", "--start", "1", "--end", "10", "--frame", "mature",
                        data_dir=data)
    assert code == 1 and out["status"] == "ambiguous"
    code, out = _script("map_coordinates.py", "--acc", "X9TST1", "--start", "1", "--frame", "uniprot", data_dir=data)
    assert code == 1 and out["status"] == "failed" and "--end" in out["error"]


def test_resolve_protein_script(data):
    _public_snapshot(data)
    code, out = _script("resolve_protein.py", "--acc", "X9TST1", data_dir=data)
    assert code == 0 and out["candidates"][0]["disprot_id"] == "DP99999"


# ── benchmark helpers ────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("segments, category", [
    ([[10, 20]], "exact"),
    ([[8, 22]], "within_3"),
    ([[10, 22]], "within_3"),
    ([[2, 20]], "jaccard_50"),
    ([[10, 15], [18, 20]], "jaccard_50"),  # one segment covers most of the region: no merge needed
    ([[10, 13], [16, 18]], "merged_segments"),
    ([[1, 60]], "region_inside_segment"),
    ([[14, 15]], "segment_inside_region"),
    ([[18, 40]], "partial_overlap"),
    ([[30, 40]], "no_overlap"),
    ([], "no_unobserved"),
])
def test_classify(segments, category):
    assert validate.classify([10, 20], segments)["category"] == category


def test_wilson_interval():
    assert validate.wilson(0, 0) is None
    low, high = validate.wilson(5, 10)
    assert abs(low - 0.2366) < 1e-3 and abs(high - 0.7634) < 1e-3
    assert validate.wilson(10, 10)[1] == 1.0 and validate.wilson(0, 10)[0] == 0.0


def test_pdb_refs_are_cleaned():
    refs, bad = validate.pdb_refs([{"db": "PDB", "id": "1IK9:A"}, {"db": "pdb", "id": " 5OSG"},
                                   {"db": "PDB", "id": "4TTB;PDB:4TTC"}, {"db": "PDB", "id": "14782"},
                                   {"db": "EMDB", "id": "1234"}])
    assert refs == [("1ik9", "A"), ("5osg", None), ("4ttb", None), ("4ttc", None)] and bad == ["14782"]


def test_stratified_sample_is_proportional_and_repeatable():
    regions = [{"ec_id": "ECO:A", "region_key": f"a{i}"} for i in range(300)]
    regions += [{"ec_id": "ECO:B", "region_key": f"b{i}"} for i in range(100)]
    one = validate.stratified_sample(regions, 40, seed=1)
    assert sum(r["ec_id"] == "ECO:A" for r in one) == 30 and len(one) == 40
    assert one == validate.stratified_sample(regions, 40, seed=1) != validate.stratified_sample(regions, 40, seed=2)


def test_evaluate_region_against_the_fixture_entry(data):
    region = {"region_id": "DP99999r001", "region_key": "DP99999/0", "disprot_id": "DP99999", "acc": "X9TST1",
              "start": 6, "end": 12, "ec_id": "ECO:0006220", "term_id": "IDPO:0000002",
              "term_namespace": "Structural state", "pdb_refs": [("9tst", None), ("8zzz", None)], "bad_pdb_refs": []}
    out = validate.evaluate_region(region, SEQ)
    assert (out["outcome"]["per_chain_best"]["category"], out["outcome"]["per_chain_best"]["chain"]) == ("exact", "B")
    assert out["outcome"]["first_chain"]["category"] == "within_3"
    assert out["outcome"]["all_chains"]["category"] == "within_3"
    assert out["outcome"]["any_chain"]["category"] == "exact"
    ok, failed = out["per_pdb"]
    assert ok["sequence_mismatches"] == 0 and ok["chains_agree"] is False and failed["status"] == "error"


# ── network (public APIs) ────────────────────────────────────────────────────────────────────────

@pytest.mark.network
@network
def test_dp01149r019_missing_residues_come_from_sifts():
    """Public region DP01149r019: BECN1 (Q14457), PDB 5EFM, residues 141-156 missing (ECO:0006220)."""
    u = sifts.unobserved_segments("5EFM", "Q14457")
    assert [c["unobserved"] for c in u["chains"]] == [[[141, 156]]]
    out = map_range("Q14457", 141, 156, "pdb_author", named_residues=["T141", "E156"], pdb_id="5EFM")
    assert (out["status"], out["start"], out["end"], out["anchors_passed"]) == ("mapped", 141, 156, 2)
    assert mapping.map_range("Q14457", 141, 156, "uniprot", named_residues=["T141"])["status"] == "ok"


def test_merge_entries_groups_stretches_across_entries():
    """Kif7 (PMID 22281744): two entries, stretches a few residues apart. DisProt has one region per
    stretch: 261-273 (missing in both) and 230-241 (the common part, 233-241, is under 10)."""
    def entry(pdb, segs):
        return {"pdb_id": pdb, "status": "ok", "all_chains": {"unobserved": [
            {"start": s, "end": e, "length": e - s + 1, "short": e - s + 1 < 10} for s, e in segs]}}

    merged = sifts.merge_entries([entry("4a14", [(107, 114), (230, 241), (260, 273)]),
                                  entry("2xt3", [(233, 242), (261, 273)]),
                                  {"pdb_id": "9zzz", "status": "not_mapped", "all_chains": None}])
    assert [m["entries"] for m in merged] == [["2xt3", "4a14"], ["2xt3", "4a14"]]  # 107-114 is short everywhere
    first, second = merged
    assert first["common"] == {"start": 233, "end": 241, "length": 9} and first["use"] is None and first["note"]
    assert second["use"] == {"start": 261, "end": 273, "length": 13}

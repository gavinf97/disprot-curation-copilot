"""Tests for the curation skill's text handling, checks, post-processing and harness. Offline."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from disprot_curation.agent import checks, postprocess, run
from disprot_curation.papers.fetch import jats_to_text
from disprot_curation.papers.text import Quotes, read_chunks, section_marker

ROOT = Path(__file__).resolve().parents[1]

JATS = """<?xml version="1.0"?>
<!DOCTYPE article PUBLIC "-//NLM//DTD JATS//EN" "JATS.dtd">
<article><front><article-meta>
  <title-group><article-title>The N-terminal tail of ProtX is disordered</article-title></title-group>
  <abstract><p>Using NMR we show that residues 1&#8211;40 of ProtX are intrinsically disordered.</p></abstract>
</article-meta></front>
<body>
  <sec sec-type="intro"><title>Introduction</title><p>ProtX is a kinase [<xref>1</xref>].</p></sec>
  <sec><title>Results</title>
    <sec><title>NMR shows a flexible tail</title>
      <p>Residues 1-40 gave sharp peaks (<xref ref-type="fig">Figure 1</xref>) with low dispersion, typical of a disordered segment.</p>
      <fig id="f1"><label>Figure 1</label><caption><p>HSQC spectrum of ProtX(1-40).</p></caption></fig>
    </sec>
  </sec>
  <sec><title>Acknowledgements</title><p>We thank our funders.</p></sec>
</body>
<back><ref-list><ref>A reference that must not appear.</ref></ref-list></back>
</article>"""


def test_jats_sections_figures_and_skips():
    text = jats_to_text(JATS)
    chunks = read_chunks(text)
    kinds = [(c["type"], c["label"]) for c in chunks]
    assert ("Title", "Title") in kinds
    assert ("Abstract", "Abstract") in kinds
    assert ("Introduction", "Introduction | Introduction") in kinds
    assert ("Results", "Results | Results > NMR shows a flexible tail") in kinds
    assert ("Figure", "Figure | Figure 1") in kinds
    assert "We thank our funders" not in text
    assert "must not appear" not in text
    assert "HSQC spectrum" not in next(c["text"] for c in chunks if c["type"] == "Results")
    # Text after an inline element (a citation) belongs to the paragraph and must be kept.
    assert "ProtX is a kinase [ 1 ]." in text or "ProtX is a kinase [1]." in text
    assert "typical of a disordered segment" in text


def test_quotes_found_with_section_and_tolerant_spacing():
    text = jats_to_text(JATS)
    q = Quotes(text)
    hit = q.find("Residues 1-40 gave sharp peaks (Figure 1) with low   dispersion,\ntypical of a disordered segment.")
    assert hit["found"] and hit["type"] == "Results"
    assert q.find("residues 1–40 of ProtX are intrinsically disordered")["type"] == "Abstract"
    miss = q.find("Residues 1-40 gave broad peaks typical of a folded domain.")
    assert miss["found"] is False
    assert q.find("short")["reason"].startswith("too short")


def test_page_marks_and_marker_format():
    text = "--- Page 1 ---\nAbstract text here about disorder.\n\n--- Page 2 ---\nMore results on page two."
    chunks = read_chunks(text)
    assert [c["page"] for c in chunks] == [1, 2]
    assert section_marker("Results", "A --- b") == "--- Section: Results | A - b ---"


class FakeVocab:
    """Stands in for the snapshot vocabulary."""

    terms = {
        "IDPO:0000002": {"id": "IDPO:0000002", "name": "disorder", "namespace": "Structural state", "ontology": "IDPO",
                         "on_curation_interface": True, "used_in_disprot": 7000, "obsolete_in_ontology": False, "replaced_by": []},
        "IDPO:0000033": {"id": "IDPO:0000033", "name": "flexible linker", "namespace": "Disorder function", "ontology": "IDPO",
                         "on_curation_interface": True, "used_in_disprot": 400, "obsolete_in_ontology": False, "replaced_by": []},
        "ECO:0006165": {"id": "ECO:0006165", "name": "nuclear magnetic resonance spectroscopy evidence used in manual assertion",
                        "namespace": "Evidence code", "ontology": "ECO", "on_curation_interface": True, "used_in_disprot": 2800,
                        "obsolete_in_ontology": False, "replaced_by": []},
    }

    def info(self, term_id):
        return self.terms.get(term_id)

    def is_experimental_evidence(self, eco_id):
        return True


def _output(**changes):
    annotation = {
        "acc": "P00001", "as_stated": {"start": 1, "end": 40, "frame": "uniprot", "text": "residues 1-40"},
        "term_id": "IDPO:0000002", "term_name": "disorder", "term_namespace": "Structural state", "term_ontology": "IDPO",
        "ec_id": "ECO:0006165", "ec_name": "NMR", "confidence": "high",
        "statement": [{"type": "Results", "text": "Residues 1-40 gave sharp peaks (Figure 1) with low dispersion, typical of a disordered segment."}],
    }
    annotation.update(changes)
    return {"pmid": "123", "verdict": "curatable", "verdict_reason": "NMR", "text_source": "europepmc_xml",
            "proteins": [{"acc": "P00001", "name": "ProtX", "organism": "Homo sapiens", "evidence_quote": "The N-terminal tail of ProtX is disordered"}],
            "annotations": [annotation], "notes": ""}


def test_checks_pass_on_a_good_annotation():
    report = checks.check_output(_output(), jats_to_text(JATS), FakeVocab(), lengths={"P00001": 300}, pmid="123")
    assert report["ok"], report["blocking"]
    assert report["annotations"][0]["range"] == [1, 40]


@pytest.mark.parametrize("change, expected", [
    ({"statement": [{"type": "Results", "text": "This sentence was never written by the authors."}]}, "statement not verified"),
    ({"statement": [{"type": "Curator statement", "text": "My own summary of the evidence."}]}, "no statement from the paper"),
    ({"as_stated": {"start": 1, "end": 8, "frame": "uniprot"}}, "at least 10"),
    ({"as_stated": {"start": 1, "end": 40, "frame": "construct"}}, "map_coordinates.py was not run"),
    ({"term_id": "IDPO:9999999"}, "is unknown"),
    ({"term_namespace": "Disorder function"}, "belongs to 'Structural state'"),
    ({"as_stated": {"start": 290, "end": 340, "frame": "uniprot"}}, "goes past the end"),
])
def test_checks_block_bad_annotations(change, expected):
    report = checks.check_output(_output(**change), jats_to_text(JATS), FakeVocab(), lengths={"P00001": 300}, pmid="123")
    assert not report["ok"]
    assert any(expected in m for m in report["blocking"]), report["blocking"]


def test_checks_schema_and_verdict():
    bad = _output()
    del bad["notes"]
    assert any(m.startswith("schema") for m in checks.check_output(bad, None, FakeVocab())["blocking"])
    empty = {**_output(), "annotations": []}
    assert "no annotations" in checks.check_output(empty, None, FakeVocab())["blocking"][0]
    assert "PMID" in checks.check_output(_output(), None, FakeVocab(), pmid="999")["blocking"][0]


def test_mapped_status_decides_the_range():
    ambiguous = _output(as_stated={"start": 5, "end": 44, "frame": "construct"},
                        mapped={"start": 1, "end": 40, "method": "construct offset", "status": "ambiguous"})
    report = checks.check_output(ambiguous, jats_to_text(JATS), FakeVocab(), pmid="123")
    assert any("not confirmed" in m for m in report["blocking"])
    mapped = _output(as_stated={"start": 5, "end": 44, "frame": "construct"},
                     mapped={"start": 1, "end": 40, "method": "construct offset", "status": "mapped"})
    assert checks.check_output(mapped, jats_to_text(JATS), FakeVocab(), pmid="123")["annotations"][0]["range"] == [1, 40]


def test_widen_short_function_regions():
    assert postprocess.widen(14, 17, 300) == (13, 17)
    assert postprocess.widen(1, 2, 300) == (1, 5)
    assert postprocess.widen(298, 300, 300) == (296, 300)
    assert postprocess.widen(10, 30, 300) == (10, 30)


class FakeSnapshot:
    kind = "public"

    def __init__(self, regions):
        self.regions = regions

    def protein(self, acc):
        return {"disprot_id": "DP00001"} if acc == "P00001" else None

    def regions_for_acc(self, acc):
        return self.regions


def _region(start, end, term="IDPO:0000002", ec="ECO:0006165", ref="123", ns="Structural state"):
    return {"region_id": f"DP00001r{start}", "start": start, "end": end, "term_id": term, "ec_id": ec,
            "reference_id": ref, "term_namespace": ns}


@pytest.mark.parametrize("regions, term, expected", [
    ([], "IDPO:0000002", "new_region"),
    ([_region(1, 40)], "IDPO:0000002", "duplicate"),
    ([_region(1, 40, ref="999")], "IDPO:0000002", "new_evidence"),
    ([_region(1, 30)], "IDPO:0000002", "boundary_variant"),  # same paper, term and evidence; 1-40 vs 1-30
    ([_region(1, 40, term="IDPO:0000006")], "IDPO:0000002", "conflict"),
    ([_region(1, 40, term="IDPO:0000006"), _region(1, 40, ref="999")], "IDPO:0000002", "new_evidence"),
    ([_region(1, 40, term="IDPO:0000004")], "IDPO:0000002", "new_term_on_region"),
    ([_region(200, 260)], "IDPO:0000002", "new_region"),
])
def test_novelty_classes(regions, term, expected):
    assert postprocess.novelty(FakeSnapshot(regions), "P00001", (1, 40), term, "ECO:0006165", "Structural state", "123")["class"] == expected
    assert postprocess.novelty(FakeSnapshot(regions), "Q99999", (1, 40), term, "ECO:0006165", "Structural state", "123")["class"] == "new_protein"


def test_harness_limits_tools_and_hides_secrets(monkeypatch, tmp_path):
    cmd = run.claude_command("claude", "prompt", "opus", closed_book=False)
    assert "--bare" not in cmd  # --bare would ignore the curator's subscription login
    allowed = cmd[cmd.index("--allowedTools") + 1: cmd.index("--disallowedTools")]
    bash = [a for a in allowed if a.startswith("Bash(")]
    assert bash == [f"Bash({run.RUN_SCRIPT} *)"]
    assert "WebFetch" in cmd and "WebSearch" in cmd
    closed = run.claude_command("claude", "prompt", "opus", closed_book=True)
    assert closed[closed.index("--tools") + 1] == ""

    monkeypatch.setenv("DISPROT_SNAPSHOT_MONGO_URI", "mongodb://example.invalid/disprot8")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("HF_TOKEN", "hf-test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "aws-test")
    monkeypatch.setenv("MY_DATABASE_URL", "postgres://example.invalid/x")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "oauth-test")
    env = run.agent_env("claude", "opus", None)
    assert "DISPROT_SNAPSHOT_MONGO_URI" not in env and "DEEPSEEK_API_KEY" not in env and "CLAUDECODE" not in env
    assert not {"HF_TOKEN", "AWS_SECRET_ACCESS_KEY", "MY_DATABASE_URL"} & set(env)
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "oauth-test" and "HOME" in env and "PATH" in env
    env = run.agent_env("deepseek", "deepseek-v4-flash", tmp_path)
    assert env["ANTHROPIC_AUTH_TOKEN"] == "sk-test" and env["CLAUDE_CONFIG_DIR"] == str(tmp_path)
    assert "DISPROT_SNAPSHOT_MONGO_URI" not in env and "CLAUDE_CODE_OAUTH_TOKEN" not in env


def test_skill_scripts_run_from_anywhere(tmp_path):
    (tmp_path / "main.txt").write_text(jats_to_text(JATS))
    out = subprocess.run([str(ROOT / "skill" / "disprot-curate" / "scripts" / "run"), "check_quotes", "--text", "main.txt",
                          "--quote", "typical of a disordered segment"], cwd=tmp_path, capture_output=True, text=True,
                         env={**os.environ, "DISPROT_PY": sys.executable})
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout)["results"][0]["section"].startswith("Results")
    bad = subprocess.run([str(ROOT / "skill" / "disprot-curate" / "scripts" / "run"), "../etc/passwd"], capture_output=True, text=True)
    assert bad.returncode == 2


def test_cli_lists_commands(capsys):
    from disprot_curation import cli

    assert cli.main(["--help"]) == 0
    assert "agent-run" in capsys.readouterr().out
    assert cli.main(["no-such-command"]) == 2


def test_a_paper_that_cannot_be_fetched_fails_alone(monkeypatch, tmp_path):
    monkeypatch.setattr(run.config, "runs_dir", lambda: tmp_path)

    def broken(pmid, work, force=False):
        raise RuntimeError("HTTP 500")

    monkeypatch.setattr(run, "prepare", broken)
    meta = run.run_paper("123", "batch", "deepseek", "deepseek-v4-flash", "claude", False, 60, False)
    assert meta["exit_status"] == "fetch_error" and "HTTP 500" in meta["note"]
    assert json.loads((tmp_path / "batch" / "123" / "run.json").read_text())["exit_status"] == "fetch_error"


def test_ncbi_copy_is_used_when_europe_pmc_fails(monkeypatch, tmp_path):
    import requests

    from disprot_curation.papers import fetch

    def down(pmcid):
        raise requests.HTTPError("HTTP 500")

    article = JATS[JATS.index("<article>"):]
    monkeypatch.setattr(fetch, "epmc_record", lambda pmid: {"pmcid": "PMC1", "isOpenAccess": "Y", "title": "T"})
    monkeypatch.setattr(fetch, "inbox_pdf", lambda pmid: None)
    monkeypatch.setattr(fetch, "paper_pdb_entries", lambda pmid, warnings: [])
    monkeypatch.setattr(fetch, "fulltext_xml", down)
    monkeypatch.setattr(fetch, "ncbi_pmc_xml", lambda pmcid: f"<pmc-articleset>{article}</pmc-articleset>")
    meta = fetch.prepare("123", tmp_path / "a")
    assert meta["text_source"] == "ncbi_pmc_xml" and "NCBI PMC's copy" in meta["warnings"][0]
    assert "typical of a disordered segment" in (tmp_path / "a" / "main.txt").read_text()
    assert meta["third_party_models_allowed"]  # same article, same open-access licence
    # NCBI has no full text either: the abstract is used, and the warning says why.
    monkeypatch.setattr(fetch, "ncbi_pmc_xml", lambda pmcid: None)
    meta = fetch.prepare("123", tmp_path / "b")
    assert meta["text_source"] == "abstract_only" and "NCBI PMC has no full text" in meta["warnings"][0]


def test_paper_json_lists_the_papers_own_pdb_entries(monkeypatch, tmp_path):
    from disprot_curation.papers import fetch
    from disprot_curation.triage import structure

    monkeypatch.setattr(fetch, "epmc_record", lambda pmid: {"pmcid": "PMC1", "isOpenAccess": "Y", "title": "T"})
    monkeypatch.setattr(fetch, "inbox_pdf", lambda pmid: None)
    monkeypatch.setattr(fetch, "fulltext_xml", lambda pmcid: JATS)
    monkeypatch.setattr(structure, "pdb_ids_for_pmid", lambda pmid: ["6iqe"])
    assert fetch.prepare("123", tmp_path / "a")["pdb_entries"] == ["6iqe"]  # the text names no entry

    def down(pmid):
        raise structure.net.FetchError("PDBe answered HTTP 503")

    monkeypatch.setattr(structure, "pdb_ids_for_pmid", down)
    meta = fetch.prepare("123", tmp_path / "b")  # PDBe down: the paper still goes ahead
    assert meta["pdb_entries"] is None and meta["text_source"] == "europepmc_xml"
    assert any("PDBe could not list" in w for w in meta["warnings"])


def test_a_paid_batch_stops_at_its_spending_cap(monkeypatch, capsys):
    calls = []

    def paper(pmid, *rest):
        calls.append(pmid)
        return {"pmid": pmid, "exit_status": "ok", "total_cost_usd": 0.6}

    monkeypatch.setattr(run, "find_claude", lambda: "claude")
    monkeypatch.setattr(run, "run_paper", paper)
    five = [arg for p in "12345" for arg in ("--pmid", p)]
    assert run.main(["--run-id", "b", "--provider", "deepseek", "--model", "deepseek-v4-flash", *five,
                     "--confirm", "--max-usd", "1"]) == 0
    assert calls == ["1", "2"]  # 1.2 spent after two papers: the third is not started
    assert "spending cap" in json.loads(capsys.readouterr().out.splitlines()[-1])["stopped"]
    calls.clear()
    run.main(["--run-id", "b", "--provider", "claude", "--model", "opus", *five, "--confirm"])
    assert len(calls) == 5  # a subscription run has no money cap unless one is given


def test_a_batch_stops_when_the_provider_refuses_the_account(monkeypatch, capsys):
    calls = []

    def paper(pmid, *rest):
        calls.append(pmid)
        if pmid == "2":  # what DeepSeek answered when its balance ran out during a dev run
            return {"pmid": pmid, "exit_status": "no_output", "api_error_status": 402, "total_cost_usd": 0.0}
        return {"pmid": pmid, "exit_status": "ok", "total_cost_usd": 0.01}

    monkeypatch.setattr(run, "find_claude", lambda: "claude")
    monkeypatch.setattr(run, "run_paper", paper)
    five = [arg for p in "12345" for arg in ("--pmid", p)]
    assert run.main(["--run-id", "b", "--provider", "deepseek", "--model", "deepseek-v4-flash", *five,
                     "--confirm"]) == 0
    assert calls == ["1", "2"]  # papers 3 to 5 would fail the same way: not started
    totals = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert "HTTP 402" in totals["stopped"] and "no credit" in totals["stopped"]


def test_a_closed_book_run_fetches_only_the_citation(monkeypatch, tmp_path):
    from disprot_curation.papers import fetch

    def never(*args, **kwargs):
        raise AssertionError("a closed-book run must not fetch text or structures")

    monkeypatch.setattr(fetch, "epmc_record", lambda pmid: {
        "pmcid": "PMC1", "isOpenAccess": "N", "title": "A <i>disordered</i> tail", "pubYear": "2019",
        "journalInfo": {"journal": {"title": "J Mol Biol"}}})
    for name in ("fulltext_xml", "ncbi_pmc_xml", "paper_pdb_entries", "inbox_pdf"):
        monkeypatch.setattr(fetch, name, never)
    meta = fetch.prepare_closed_book("123", tmp_path / "a")
    assert meta["text_source"] == "none" and meta["closed_book"] and meta["pdb_entries"] is None
    assert (meta["title"], meta["journal"], meta["year"]) == ("A disordered tail", "J Mol Biol", 2019)
    assert not (tmp_path / "a" / "main.txt").exists()
    assert json.loads((tmp_path / "a" / "paper.json").read_text()) == meta

    # The runner takes this path: a paper whose full text Europe PMC cannot serve still runs.
    monkeypatch.setattr(run.config, "runs_dir", lambda: tmp_path)
    monkeypatch.setattr(run, "prepare", never)

    def search_down(pmid, work):
        raise RuntimeError("HTTP 500 from the search")

    monkeypatch.setattr(run, "prepare_closed_book", search_down)
    meta = run.run_paper("123", "closed", "deepseek", "deepseek-v4-flash", "claude", True, 60, False)
    assert meta["exit_status"] == "fetch_error" and "search" in meta["note"]

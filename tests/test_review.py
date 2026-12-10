"""The review app, end to end on a synthetic snapshot and a synthetic run (tests/fixtures/review/).

Everything runs in a temporary data folder. The fixture paper is made up: one run, three drafts on
two made-up proteins (X9REV1, X9REV2), and two suggestions.
"""

from __future__ import annotations

import ast
import gzip
import json
import re
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator

from disprot_curation.review import demo, runs
from disprot_curation.review.app import create_app
from disprot_curation.review.paths import Unsafe, inside, part
from disprot_curation.review.store import Store
from disprot_curation.review.text import PaperText, fold
from disprot_curation.snapshot.build import build
from disprot_curation.snapshot.reader import Snapshot

ROOT = Path(__file__).resolve().parents[1]
FIX = Path(__file__).with_name("fixtures") / "review"
PKG = ROOT / "src" / "disprot_curation"
REFS = ROOT / "skill" / "disprot-curate" / "references"
BASE = "http://127.0.0.1:8765"
ME = {"name": "Test Curator", "orcid": "0000-0002-1825-0097", "curator_id": "test.curator"}
D1, D2, D3 = (f"testrun/99000001/{n}" for n in (1, 2, 3))
BLOCKING = "residue numbering not confirmed by code: a curator must check it"
QUOTE_1 = ('Residues 41-80 gave "random coil" chemical shifts in the HSQC spectrum, and the final assignment '
           "confirmed this.")


@pytest.fixture
def data(tmp_path, monkeypatch):
    """A data folder with the synthetic public snapshot, the run and the suggestions."""
    root = tmp_path / "data"
    monkeypatch.setenv("DISPROT_CURATION_DATA", str(root))
    build("public", FIX / "snapshot", root / "snapshot" / "public.sqlite")
    shutil.copytree(FIX / "runs", root / "runs")
    shutil.copytree(FIX / "audit", root / "audit")
    return root


@pytest.fixture
def client(data):
    with TestClient(create_app(), base_url=BASE) as c:
        yield c


@pytest.fixture
def signed(client):
    """The client, with a curator saved in Settings."""
    assert client.put("/api/curator", json=ME).status_code == 200
    return client


def opened(c, draft_id, index=0):
    r = c.post("/api/draft/quote-opened", json={"draft_id": draft_id, "index": index})
    assert r.status_code == 200, r.text
    return r.json()


# ── Quote matching ──────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("paper, quote", [
    ("the ﬁnal assignment", "the final assignment"),               # ligature
    ("intrinsically disor-\ndered", "intrinsically disordered"),        # hyphen at a line end
    ("gave “random coil” shifts", 'gave "random coil" shifts'),  # curly quotes
    ("residues 1–40", "residues 1-40"),                            # en dash
    ("sharp   peaks\nwith  little", "sharp peaks with little"),          # line breaks and spaces
    ("dis­order", "disorder"),                                      # soft hyphen
])
def test_quotes_match_whatever_the_layout(paper, quote):
    assert PaperText(paper).contains(quote)


def test_quotes_must_be_word_for_word():
    text = PaperText("--- Page 1 ---\n--- Section: Results ---\nResidues 41-80 are disordered.\n")
    assert text.contains("Residues 41-80 are disordered.")
    assert not text.contains("Residues 41-81 are disordered.")
    assert not text.contains("residues 41-80 are disordered.")
    assert text.contains_ignoring_case("residues 41-80 are disordered.")
    assert not text.contains("Section: Results")  # the markers are not paper text
    assert text.sections() == ["Results"]


FOLD_EXAMPLES = ["the ﬁnal", "disor-\ndered", "“x” ‘y’", "1–40", "a ­ b​c",
                 "N-terminal", "x − y", "Ｆｕｌｌ", "co‐operative", "end -\n start"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_browser_folds_text_like_python():
    """static/js/fold.js highlights statements in the browser: it must fold exactly as text.py does."""
    script = (f"import {{ fold }} from {json.dumps((PKG / 'review/static/js/fold.js').as_uri())};"
              "console.log(JSON.stringify(JSON.parse(process.argv[1]).map(fold)));")
    out = subprocess.run(["node", "--input-type=module", "-e", script, json.dumps(FOLD_EXAMPLES)],
                         capture_output=True, text=True, check=True, timeout=60)
    assert json.loads(out.stdout) == [fold(x) for x in FOLD_EXAMPLES]


# ── The review log and paths ────────────────────────────────────────────────────────────────────

def test_review_log_is_append_only(tmp_path):
    store = Store(tmp_path / "review.sqlite")
    event = store.append("draft", D1, "quote_opened", ME, after={"index": 0})
    conn = sqlite3.connect(tmp_path / "review.sqlite")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("UPDATE events SET note = 'changed' WHERE id = ?", (event["id"],))
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("DELETE FROM events")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO events (at, curator_json, object_type, object_id, action) "
                     "VALUES ('now', '{}', 'draft', 'x', 'deleted')")
    conn.close()
    with pytest.raises(ValueError):
        store.append("draft", D1, "triage_accept", ME)
    store.append("draft", D1, "accepted", ME, after={"state": "accepted"})
    assert [e["action"] for e in store.events("draft", [D1])] == ["quote_opened", "accepted"]
    assert store.current_decisions("draft")[D1]["action"] == "accepted"


def test_names_from_addresses_must_be_plain(data):
    for bad in ("..", "../x", "a/b", ".hidden", "", "x" * 200, "a\\b", "~root", None):
        with pytest.raises(Unsafe):
            part(bad)
    assert part("testrun") == "testrun"
    with pytest.raises(Unsafe):
        inside(data / ".." / "elsewhere")
    with pytest.raises(runs.NotFound):
        runs.paper_ref("..", "99000001")


@pytest.mark.parametrize("url", [
    "/static/..%2f..%2fhandoff%2fexternal_submission.schema.json",  # a served suffix, outside static/
    "/static/..%2fapp.py",
    "/static/%2e%2e/%2e%2e/review/app.py",
    "/static/js/..%2f..%2f..%2fconfig.py",
    "/api/papers/testrun/..%2f..%2fsnapshot/text",
    "/api/papers/..%2f..%2fsnapshot/99000001",
    "/api/papers/testrun/%2e%2e/text",
    "/paper/testrun/..%2f..",
    "/api/exports/..%2f..%2fsnapshot/manifest.json",
    "/api/suggestions?run=..%2f..%2fruns",
])
def test_paths_out_of_bounds_are_refused(client, url):
    assert client.get(url).status_code in (400, 404)


def test_a_link_out_of_the_data_folder_is_never_followed(data, tmp_path, client):
    outside = tmp_path / "outside" / "99000009"
    outside.mkdir(parents=True)
    (outside / "main.txt").write_text("not for the app")
    (data / "runs" / "elsewhere").symlink_to(tmp_path / "outside")
    assert "elsewhere" not in runs.list_runs()
    assert client.get("/api/papers/elsewhere/99000009").status_code == 404
    assert client.get("/api/papers/elsewhere/99000009/text").status_code == 404


# ── Pages, headers and the guard ────────────────────────────────────────────────────────────────

def test_pages_and_static_files(client):
    home = client.get("/", follow_redirects=False)
    assert home.status_code == 303 and home.headers["location"] == "/queue"
    for url in ("/queue", "/triage", "/suggestions", "/settings", "/paper/testrun/99000001"):
        r = client.get(url)
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/html"), url
        assert "connect-src 'self'" in r.headers["content-security-policy"]
        assert r.headers["x-frame-options"] == "DENY" and r.headers["cache-control"] == "no-store"
    assert client.get("/paper/testrun/12345").status_code == 404
    kinds = {"/static/app.css": "text/css", "/static/js/paper.js": "text/javascript",
             "/static/vendor/pdfjs/pdf.min.mjs": "text/javascript",
             "/static/vendor/pdfjs/wasm/openjpeg.wasm": "application/wasm",
             "/static/vendor/pdfjs/LICENSE": "text/plain"}
    for url, kind in kinds.items():
        r = client.get(url)
        assert r.status_code == 200 and r.headers["content-type"].startswith(kind), url
        assert r.headers["x-content-type-options"] == "nosniff"
    assert client.get("/static/nothing.js").status_code == 404
    assert client.get("/health").json() == {"status": "ok"}


def test_other_web_pages_cannot_drive_the_app(client):
    assert client.get("/api/info", headers={"host": "example.org"}).status_code == 403
    assert client.get("/api/info", headers={"host": "127.0.0.1:9999"}).status_code == 403
    assert client.get("/api/info", headers={"origin": "http://example.org"}).status_code == 403
    assert client.get("/api/info", headers={"sec-fetch-site": "cross-site"}).status_code == 403
    plain = client.post("/api/draft/accept", content=json.dumps({"draft_id": D1}),
                        headers={"content-type": "text/plain"})
    assert plain.status_code == 415
    assert client.put("/api/curator", data={"name": "x"}).status_code == 415  # an HTML form post
    assert client.get("/api/info", headers={"origin": BASE}).status_code == 200


def test_pages_load_nothing_from_other_sites():
    static = PKG / "review" / "static"
    for path in [*static.glob("*.html"), *(static / "js").glob("*.js"), static / "app.css"]:
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"""\b(src|href)\s*=\s*["']https?://""", text), path.name
        assert not re.search(r"""\b(fetch|import)\s*\(\s*["'`]https?://""", text), path.name
        assert not re.search(r"""\bfrom\s+["']https?://""", text), path.name
        assert not re.search(r"""@import\s+(url\()?\s*["']?https?://""", text), path.name


NETWORK_MODULES = {"requests", "httpx", "urllib.request", "urllib3", "http.client", "aiohttp", "socket", "ftplib",
                   "smtplib", "disprot_curation.coords.net", "disprot_curation.intake.http",
                   "disprot_curation.snapshot.public_api", "disprot_curation.snapshot.export_moros"}


def test_review_and_handoff_code_sends_nothing():
    """No module of the review app or the hand-off imports anything that can reach another server."""
    for path in [*(PKG / "review").glob("*.py"), *(PKG / "handoff").glob("*.py")]:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module, *(f"{node.module}.{a.name}" for a in node.names)]
            for name in names:
                if path.name == "app.py" and name == "socket":
                    continue  # to listen on 127.0.0.1; it never connects anywhere
                assert name not in NETWORK_MODULES, f"{path.name} imports {name}"


# ── Settings, queue and triage ──────────────────────────────────────────────────────────────────

def test_decisions_are_signed_by_the_curator_in_settings(client, data):
    first = client.post("/api/draft/quote-opened", json={"draft_id": D1, "index": 0})
    assert first.status_code == 400 and first.json()["settings"] is True
    assert client.put("/api/curator", json={**ME, "orcid": "0000-0002-1825-0098"}).status_code == 400
    assert client.put("/api/curator", json={**ME, "name": "  "}).status_code == 400
    saved = client.put("/api/curator", json={**ME, "orcid": "https://orcid.org/0000-0002-1825-0097"})
    assert saved.json()["curator"] == ME
    assert json.loads((data / "review" / "curator.json").read_text()) == ME
    assert client.get("/api/info").json()["curator"] == ME


def test_queue_lists_papers_with_drafts(client):
    body = client.get("/api/queue").json()
    assert body["queue"] is False and body["stages"] == {"drafted": 1}
    (row,) = body["papers"]
    assert row["pmid"] == "99000001" and row["stage"] == "drafted"
    (run,) = row["runs"]
    assert run["run_id"] == "testrun" and run["drafts"] == 3 and run["proposed"] == 3
    assert run["text"] is True and run["pdf"] is False


def make_queue(data: Path) -> None:
    """A queue file in intake's schema: two triaged papers."""
    from disprot_curation.intake.queue import SCHEMA

    path = data / "queue" / "queue.sqlite"
    path.parent.mkdir(parents=True)
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    rows = [("99000001", "A synthetic paper for testing the review app", "ready", "curatable_experimental", 0.91, 1),
            ("99000002", "Another synthetic paper", "triaged", "prediction_only", 0.42, 0)]
    for pmid, title, stage, label, score, valid in rows:
        conn.execute(
            "INSERT INTO papers (pmid, title, journal, year, source, stage, llm_label, llm_reason, llm_model, "
            "distriage_score, score_valid, first_seen_week, added_at, updated_at) VALUES (?, ?, 'J Synth Biol', "
            "2099, 'distriage', ?, ?, 'Synthetic reason.', 'synthetic-model', ?, ?, '2099-01-01_2099-01-07', 't', 't')",
            (pmid, title, stage, label, score, valid))
    conn.commit()
    conn.close()


def test_queue_and_triage_read_the_queue_file(data, signed):
    make_queue(data)
    body = signed.get("/api/queue").json()
    assert body["queue"] is True and body["stages"] == {"ready": 1, "triaged": 1}
    assert [p["pmid"] for p in body["papers"]] == ["99000001", "99000002"]  # papers with drafts first
    assert body["papers"][0]["runs"] and body["papers"][1]["score_valid"] is False
    assert [p["pmid"] for p in signed.get("/api/queue?stage=triaged").json()["papers"]] == ["99000002"]

    triage = signed.get("/api/triage").json()
    assert triage["labels"] == ["curatable_experimental", "structure_only_missing_residues", "prediction_only",
                                "not_relevant", "undeterminable"]

    def decide(**body):
        return signed.post("/api/triage/decide", json=body)

    assert decide(pmid="99000001", action="accept").json()["decision"]["decision"] == "accepted"
    assert decide(pmid="99000001", action="accept").status_code == 409
    assert decide(pmid="99000002", action="override", label="made_up").status_code == 400
    assert decide(pmid="99000002", action="override", label="prediction_only").status_code == 400
    override = decide(pmid="99000002", action="override", label="curatable_experimental", note="Has NMR data.")
    assert override.json()["decision"] | {"at": None} == {"decision": "overridden", "label": "curatable_experimental",
                                                          "by": "Test Curator", "at": None, "note": "Has NMR data."}
    assert decide(pmid="99000001", action="reopen").json()["decision"] is None
    assert [p["pmid"] for p in signed.get("/api/triage?decision=decided").json()["papers"]] == ["99000002"]
    assert decide(pmid="12345", action="accept").status_code == 404
    assert [e["action"] for e in Store().events("triage")] == ["triage_accept", "triage_override", "reopened"]


# ── Papers and drafts ───────────────────────────────────────────────────────────────────────────

def test_paper_page_data(client, data):
    body = client.get("/api/papers/testrun/99000001").json()
    assert body["sections"] == ["Title", "Abstract", "Results", "Discussion"]
    assert body["files"] == {"pdf": False, "text": True} and body["snapshot"] == "public"
    d1, d2, d3 = body["drafts"]
    assert [s["found"] for s in d1["statements"]] == [True]
    assert [s["found"] for s in d2["statements"]] == [True]  # hyphen at a line end and an en dash in the paper
    assert [s["found"] for s in d3["statements"]] == [True, False, None]  # own words cannot be checked
    assert d1["protein"]["in_disprot"] and d1["protein"]["length"] == 120
    assert [r["region_id"] for r in d1["protein"]["regions"]] == ["DP99901r001", "DP99901r002"]
    assert d2["unresolved"] == [BLOCKING] and d2["novelty"]["class"] == "duplicate"
    assert d2["pdb_unobserved"] == [{"pdb_id": "9zzz", "chain": "A", "cached": False, "unobserved": []}]
    assert all(d["state"] == "proposed" for d in body["drafts"])
    assert "Open at least one statement in the paper first." in d1["problems"]
    text = client.get("/api/papers/testrun/99000001/text")
    assert text.headers["content-type"].startswith("text/plain") and "--- Section: Results ---" in text.text
    assert client.get("/api/papers/testrun/99000001/pdf").status_code == 404


def test_pdf_is_served_inline(client, data):
    import pymupdf

    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Residues 41-80 gave random coil chemical shifts.")
    doc.save(data / "runs" / "testrun" / "99000001" / "paper.pdf")
    doc.close()
    r = client.get("/api/papers/testrun/99000001/pdf")
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    assert r.headers["content-disposition"].startswith("inline") and r.content.startswith(b"%PDF")
    assert client.get("/api/papers/testrun/99000001").json()["files"]["pdf"] is True


def test_accept_only_after_a_quote_was_opened(signed):
    early = signed.post("/api/draft/accept", json={"draft_id": D1})
    assert early.status_code == 409 and "Open at least one statement" in early.json()["detail"]
    view = opened(signed, D1)
    assert view["evidence_seen"] and view["opened"][0]["index"] == 0
    assert signed.post("/api/draft/quote-opened", json={"draft_id": D1, "index": 5}).status_code == 400
    accepted = signed.post("/api/draft/accept", json={"draft_id": D1, "note": "Looks right."}).json()
    assert accepted["state"] == "accepted" and accepted["decision"]["by"] == "Test Curator"
    assert signed.post("/api/draft/accept", json={"draft_id": D1}).status_code == 409
    assert signed.post("/api/draft/reject", json={"draft_id": D1, "reason": "x"}).status_code == 409
    assert signed.post("/api/draft/reopen", json={"draft_id": D1}).json()["state"] == "proposed"
    assert [e["action"] for e in Store().events("draft", [D1])] == ["quote_opened", "accepted", "reopened"]
    assert signed.post("/api/draft/accept", json={"draft_id": "testrun/99000001/9"}).status_code == 404


def test_own_words_do_not_count_as_looking_at_the_paper(signed):
    own = signed.post("/api/draft/quote-opened", json={"draft_id": D3, "index": 2})  # a Curator statement
    assert own.status_code == 400 and "own words" in own.json()["detail"]
    assert signed.post("/api/draft/accept", json={"draft_id": D3}).status_code == 409
    r = signed.post("/api/draft/quote-opened", json={"draft_id": D3, "index": 0, "shown": True})
    assert r.status_code == 200 and r.json()["evidence_seen"]
    (event,) = Store().events("draft", [D3])
    assert event["after"] | {"text": None} == {"index": 0, "type": "Results", "text": None, "found": True, "shown": True}


def test_blocking_check_needs_an_override_note(signed):
    opened(signed, D2)
    r = signed.post("/api/draft/accept", json={"draft_id": D2})
    assert r.status_code == 409 and r.json()["problems"] == [f"Resolve by an edit, or override with a note: {BLOCKING}"]
    assert signed.post("/api/draft/accept", json={"draft_id": D2, "overrides": {BLOCKING: "  "}}).status_code == 409
    view = signed.post("/api/draft/accept",
                       json={"draft_id": D2, "overrides": {BLOCKING: "Residue 1 checked in Figure 2."}}).json()
    assert view["state"] == "accepted" and view["unresolved"] == []
    assert view["blocking"][0]["how"] == "override" and view["blocking"][0]["note"] == "Residue 1 checked in Figure 2."


def test_an_edit_can_fix_a_blocking_check(signed):
    opened(signed, D2)
    assert signed.post("/api/draft/edit", json={"draft_id": D2, "changes": {"start": 3}}).status_code == 409
    view = signed.post("/api/draft/edit",
                       json={"draft_id": D2, "changes": {"start": 3}, "resolves": [BLOCKING]}).json()
    assert view["state"] == "edited" and view["region"]["start"] == 3 and view["edited_fields"] == ["start"]
    assert view["blocking"][0]["how"] == "edit" and view["unresolved"] == []


@pytest.mark.parametrize("changes, message", [
    ({"start": 81}, "end at least start"),
    ({"end": 121}, "past the end of the protein"),
    ({"start": 0}, "Start must be 1 or more"),
    ({"start": "x"}, "whole number"),
    ({"term_id": "IDPO:0000999"}, "not a region term"),  # not offered on DisProt's curation interface
    ({"term_id": "00076"}, "not a region term"),         # a legacy id
    ({"term_id": "ECO:0006165"}, "not a region term"),
    ({"ec_id": "IDPO:0000002"}, "not an ECO evidence term"),
    ({"statement": [{"type": "Results", "text": "Residues 41-80 are folded."}]}, "word for word"),
    ({"statement": [{"type": "Opinion", "text": "x"}]}, "type must be one of"),
    ({"statement": []}, "one to 30 statements"),
    ({"cross_refs": [{"db": "FTP", "id": "x"}]}, "database must be one of"),
    ({"acc": "P12345"}, "cannot be edited here"),
    ({"statement": [{"type": "Results", "text": QUOTE_1.replace(" and the", "\n and the")}]}, "Nothing was changed"),
])
def test_edits_are_checked(signed, changes, message):
    opened(signed, D1)
    r = signed.post("/api/draft/edit", json={"draft_id": D1, "changes": changes})
    assert r.status_code == 400 and message in r.json()["detail"], r.json()


def test_an_edit_keeps_before_and_after(signed):
    opened(signed, D1)
    changes = {"start": 42, "term_id": "IDPO:0000011", "ec_id": "ECO:0006204",
               "statement": [{"type": "Results", "text": QUOTE_1},
                             {"type": "Curator statement", "text": "Boundary from Figure 3."}],
               "cross_refs": [{"db": "PDB", "id": "9zzz"}]}
    view = signed.post("/api/draft/edit", json={"draft_id": D1, "changes": changes, "note": "Start moved."}).json()
    assert view["state"] == "edited"
    assert view["region"]["term_name"] == "disorder to order"
    assert view["region"]["disprot_namespace"] == "Structural transition"
    assert {"start", "term_id", "ec_id", "statement", "cross_refs"} <= set(view["edited_fields"])
    (event,) = [e for e in Store().events("draft", [D1]) if e["action"] == "edited"]
    assert event["before"]["region"]["start"] == 41 and event["after"]["region"]["start"] == 42
    assert event["before"]["region"]["term_id"] == "IDPO:0000002" and event["note"] == "Start moved."


def test_go_terms_used_in_disprot_can_be_picked(signed):
    opened(signed, D3)
    view = signed.post("/api/draft/edit", json={"draft_id": D3, "changes": {"term_id": "GO:0005515"}}).json()
    assert view["region"]["term_name"] == "protein binding"
    assert view["region"]["disprot_namespace"] == "Disorder function"


def test_reject_needs_a_reason(signed):
    assert signed.post("/api/draft/reject", json={"draft_id": D3}).status_code == 400
    view = signed.post("/api/draft/reject", json={"draft_id": D3, "reason": "Not supported by the paper."}).json()
    assert view["state"] == "rejected" and view["decision"]["note"] == "Not supported by the paper."


def test_term_search_offers_only_disprot_terms(client):
    def ids(**query):
        return [t["term_id"] for t in client.get("/api/terms", params=query).json()["terms"]]

    assert ids(q="disorder", ontology="IDPO") == ["IDPO:0000002", "IDPO:0000011"]
    assert ids(q="disorder", ontology="IDPO", namespace="Structural transition") == ["IDPO:0000011"]
    assert ids(q="synthetic hidden", ontology="IDPO") == []
    assert ids(q="nuclear magnetic", ontology="ECO") == ["ECO:0006165"]
    assert ids(q="binding") == ["GO:0005515"]
    assert ids(q="") == []


def test_pdb_segments_come_from_the_local_cache_only(data, monkeypatch):
    from disprot_curation.coords import sifts
    from disprot_curation.review import pdb

    def no_download(*args, **kwargs):
        raise AssertionError("the review app must not download anything")

    monkeypatch.setattr(sifts.net, "get", no_download)
    draft = {"protein": {"acc": "X9TST1"}, "checks": {"coordinates": {"pdb": {"pdb_id": "9TST", "chain": "A"}}},
             "region": {"cross_refs": [{"db": "PDB", "id": "1abc"}, {"db": "PDB", "id": "9tst"}]}}
    assert pdb.unobserved(draft) == [{"pdb_id": "9tst", "chain": "A", "cached": False, "unobserved": []},
                                     {"pdb_id": "1abc", "chain": None, "cached": False, "unobserved": []}]
    folder = data / "cache" / "sifts"
    folder.mkdir(parents=True)
    with gzip.open(folder / "9tst.xml.gz", "wb") as fh:
        fh.write((ROOT / "tests" / "fixtures" / "coords" / "sifts_9tst.xml").read_bytes())
    expected = sifts.unobserved_segments("9tst", "X9TST1", "A")["chains"][0]["unobserved"]
    first = pdb.unobserved(draft)[0]
    assert expected and first["cached"] and first["unobserved"] == expected


# ── Suggestions ─────────────────────────────────────────────────────────────────────────────────

def test_suggestion_decisions_are_recorded_and_nothing_else(signed, data):
    body = signed.get("/api/suggestions").json()
    assert body["runs"] == ["testrun"]
    views = {s["suggestion_id"]: s for s in body["suggestions"]}
    boundary, xref = views["testrun-boundary-1"], views["testrun-xref-2"]
    assert boundary["region_changed"] is False and xref["region_changed"] is True  # its region_sha256 is old
    assert boundary["human_region"]["start"] == 1 and boundary["paper_link"] == "/paper/testrun/99000001"
    file = data / "audit" / "testrun" / "suggestions.jsonl"
    before = file.read_bytes()

    def decide(**body):
        return signed.post("/api/suggestion/decide", json=body)

    applied = decide(suggestion_id="testrun-boundary-1", action="applied", note="Changed in DisProt.")
    assert applied.json()["decision"]["state"] == "applied_by_curator"
    assert decide(suggestion_id="testrun-boundary-1", action="dismissed", note="x").status_code == 409
    assert decide(suggestion_id="testrun-xref-2", action="dismissed").status_code == 400  # a note is needed
    dismissed = decide(suggestion_id="testrun-xref-2", action="dismissed", note="Another construct.")
    assert dismissed.json()["decision"]["state"] == "dismissed"
    assert decide(suggestion_id="nothing", action="applied").status_code == 404
    assert decide(suggestion_id="testrun-xref-2", action="reopen").json()["decision"]["state"] == "open"
    events = Store().events("suggestion")
    assert [e["action"] for e in events] == ["suggestion_applied", "suggestion_dismissed", "reopened"]
    assert events[0]["curator"]["name"] == "Test Curator"
    assert file.read_bytes() == before  # the suggestions file is never changed
    still_open = signed.get("/api/suggestions?state=open").json()["suggestions"]
    assert [s["suggestion_id"] for s in still_open] == ["testrun-xref-2"]


def test_region_changes_are_not_judged_across_snapshots(signed, data):
    (data / "audit" / "testrun" / "summary.json").write_text(json.dumps({"snapshot_kind": "curator"}))
    views = signed.get("/api/suggestions").json()["suggestions"]
    assert {s["region_changed"] for s in views} == {None}


# ── Export from the app ─────────────────────────────────────────────────────────────────────────

def test_export_from_the_app(signed):
    nothing = signed.post("/api/export", json={})
    assert nothing.status_code == 400 and "Nothing to export" in nothing.json()["detail"]
    opened(signed, D1)
    assert signed.post("/api/draft/accept", json={"draft_id": D1}).status_code == 200
    result = signed.post("/api/export", json={"run": "testrun"}).json()
    assert result["counts"]["exported"] == 1
    assert signed.get("/api/exports").json()["exports"][0]["stamp"] == result["stamp"]
    r = signed.get(f"/api/exports/{result['stamp']}/external_submissions.jsonl")
    assert r.status_code == 200 and r.headers["content-disposition"].startswith("attachment")
    assert json.loads(r.text.splitlines()[0])["ai_provenance"]["draft_id"] == D1
    assert signed.get(f"/api/exports/{result['stamp']}/review.sqlite").status_code == 404
    assert signed.post("/api/export", json={"run": "../runs"}).status_code == 404


# ── Demo ────────────────────────────────────────────────────────────────────────────────────────

def test_demo_is_built_from_the_public_snapshot(data):
    result = demo.build(papers=2, snapshot=Snapshot.open("public"))
    assert result["papers"] == ["99000003"]  # the only synthetic paper with two regions
    folder = data / "runs" / "demo" / "99000003"
    assert (folder / "main.txt").read_text().startswith("DEMO DATA")
    drafts = runs.read_jsonl(folder / "drafts.jsonl")
    suggestions = runs.read_jsonl(data / "audit" / "demo" / "suggestions.jsonl")
    for items, schema in ((drafts, "draft.schema.json"), (suggestions, "suggestion.schema.json")):
        validator = Draft202012Validator(json.loads((REFS / schema).read_text()))
        assert items and all(not list(validator.iter_errors(item)) for item in items)
    assert drafts[1]["checks"]["blocking"] and drafts[1]["novelty"]["class"] == "conflict"
    text = PaperText.read(folder / "main.txt")
    assert all(text.contains(s["text"]) for d in drafts for s in d["region"]["statement"]
               if s["type"] != "Curator statement")
    assert all(s["target"]["region_sha256"] for s in suggestions)
    (data / "runs" / "demo" / "run.json").write_text("{}")  # a run called demo that is not the demo
    with pytest.raises(SystemExit):
        demo.build(papers=2, snapshot=Snapshot.open("public"))

"""Intake: DisTriage weekly lists, Europe PMC metadata, PMID lists, the queue and the cross-reference.

Every HTTP call is mocked; the one live check is marked `network` and skipped by default.
"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

import pytest

from disprot_curation.intake import distriage, epmc, pmids, queue as q, xref
from disprot_curation.intake.http import HostNotAllowed, PoliteSession

FIXTURES = Path(__file__).parent / "fixtures" / "triage"
network = pytest.mark.skipif(os.environ.get("DISPROT_CURATION_NETWORK_TESTS") != "1",
                             reason="network tests need DISPROT_CURATION_NETWORK_TESTS=1")


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    """Every test writes caches and queues under its own temporary data/ folder."""
    monkeypatch.setenv("DISPROT_CURATION_DATA", str(tmp_path / "data"))
    return tmp_path / "data"


class FakeResponse:
    def __init__(self, body: bytes = b"", status: int = 200, headers: dict | None = None):
        self.content = body
        self.status_code = status
        self.headers = headers or {}

    @property
    def text(self) -> str:
        return self.content.decode("utf-8")

    def json(self):
        return json.loads(self.content)


class FakeSession:
    """Stands in for PoliteSession: answers from a function, records every call."""

    def __init__(self, answer):
        self.answer = answer
        self.calls = []

    def get(self, url, params=None, headers=None, ok_statuses=(200,)):
        self.calls.append({"url": url, "params": params, "headers": headers})
        return self.answer(url, params, headers)


WEEK = "2026-11-30_2026-12-06"
CAPPED_WEEK = "2026-09-07_2026-09-13"


def week_answer(url, params, headers):
    if url.endswith("ids.txt"):
        return FakeResponse(f"{WEEK}\n{CAPPED_WEEK}\nnot-a-week\n{WEEK}\n".encode())
    if url.endswith(f"{WEEK}.json"):
        if headers and headers.get("If-None-Match") == '"etag-1"':
            return FakeResponse(status=304)
        return FakeResponse((FIXTURES / "distriage_week.json").read_bytes(), headers={
            "Last-Modified": "Wed, 09 Dec 2026 07:11:59 GMT", "ETag": '"etag-1"'})
    if url.endswith(f"{CAPPED_WEEK}.json"):
        docs = [{"_id": str(91000000 + i), "score": 0.30 + i * 0.008, "document": {"title": f"Capped {i}",
                                                                                   "abstract": "x"}}
                for i in range(25)]
        return FakeResponse(json.dumps(docs).encode(), headers={"Last-Modified": "Wed, 16 Sep 2026 06:04:00 GMT"})
    raise AssertionError(f"unexpected URL {url}")


# ── week ids and score validity ──────────────────────────────────────────────────────────────


def test_parse_index_sorts_dedupes_and_skips_bad_lines():
    text = "2026-11-30_2026-12-06\n2025-08-11_2025-08-17\nrubbish\n\n2026-11-30_2026-12-06\n"
    assert distriage.parse_index(text) == ["2025-08-11_2025-08-17", "2026-11-30_2026-12-06"]


def test_missing_weeks_lists_mondays_without_a_list():
    weeks = ["2025-10-06_2025-10-12", "2025-10-20_2025-10-26"]
    assert distriage.missing_weeks(weeks) == ["2025-10-13"]


def test_resolve_weeks():
    available = ["2025-08-11_2025-08-17", "2025-08-18_2025-08-24"]
    assert distriage.resolve_weeks("latest", available) == ["2025-08-18_2025-08-24"]
    assert distriage.resolve_weeks("all", available) == available
    assert distriage.resolve_weeks("2025-08-11_2025-08-17", available) == ["2025-08-11_2025-08-17"]
    with pytest.raises(ValueError):
        distriage.resolve_weeks("2020-01-06_2020-01-12", available)


def test_capped_scores_are_invalid_whatever_the_dates():
    v = distriage.week_validity("2026-08-17_2026-08-23", "2026-08-26T06:03:14+00:00", [0.3 + i * 0.008 for i in range(25)])
    assert not v["score_valid"] and "capped" in v["reasons"][0]


def test_uncapped_scores_written_inside_the_window_are_valid_with_a_note():
    # The real 2026-07-27_2026-08-02 file: written 22 Sep 2026, scores up to 0.998.
    scores = [0.2] * 20 + [0.998]
    v = distriage.week_validity("2026-07-27_2026-08-02", "2026-09-22T09:13:02+00:00", scores)
    assert v["score_valid"] and v["reasons"] == [] and "cannot produce" in v["notes"][0]


def test_overlapping_week_rescored_after_the_fix_is_valid_with_a_note():
    v = distriage.week_validity("2026-10-26_2026-11-01", "2026-11-07T07:50:34+00:00", [0.2] * 20 + [0.99])
    assert v["score_valid"] and "overlaps" in v["notes"][0]


def test_small_weeks_fall_back_to_dates():
    assert not distriage.week_validity("2026-07-27_2026-08-02", "2026-09-22T00:00:00+00:00", [0.9])["score_valid"]
    assert not distriage.week_validity("2026-09-07_2026-09-13", None, [0.9])["score_valid"]
    assert distriage.week_validity("2025-08-11_2025-08-17", None, [0.9])["score_valid"]


def test_constant_scores_are_invalid():
    assert not distriage.week_validity(WEEK, "2026-12-09T00:00:00+00:00", [0.73] * 30)["score_valid"]


# ── parsing and fetching ─────────────────────────────────────────────────────────────────────


def test_parse_week_ranks_by_score_and_keeps_one_entry_per_pmid():
    docs = distriage.parse_week(json.loads((FIXTURES / "distriage_week.json").read_text()))
    assert [d["pmid"] for d in docs] == ["90000001", "90000002", "90000003"]
    assert [d["rank"] for d in docs] == [1, 2, 3]
    first, second, third = docs
    assert first["score"] == 0.97 and first["pmcid"] == "PMC9000001" and first["year"] == 2026
    assert second["score"] == 0.81 and second["title"].startswith("Second invented")  # the duplicate at 0.5 lost
    assert third["score"] == 0.42 and third["abstract"] == "" and third["year"] == 2027  # string score, year from date
    assert not any(d["fulltext"] for d in docs)  # "False" is not true
    assert "annotations" not in first


def test_fetch_week_caches_and_refreshes_with_etag(data_dir):
    session = FakeSession(week_answer)
    week = distriage.fetch_week(WEEK, session)
    assert week.score_valid is True and len(week.docs) == 3
    assert week.last_modified == "2026-12-09T07:11:59+00:00" and week.raw_sha256
    assert (data_dir / "cache" / "distriage" / "weeks" / f"{WEEK}.json.gz").is_file()
    again = distriage.fetch_week(WEEK, session)
    assert len(session.calls) == 1 and again.docs == week.docs
    refreshed = distriage.fetch_week(WEEK, session, refresh=True)
    assert session.calls[-1]["headers"] == {"If-None-Match": '"etag-1"'} and refreshed.docs == week.docs
    with pytest.raises(FileNotFoundError):
        distriage.fetch_week("2026-11-23_2026-11-29", session, offline=True)


def test_list_weeks_reads_and_caches_the_index():
    session = FakeSession(week_answer)
    assert distriage.list_weeks(session) == [CAPPED_WEEK, WEEK]
    assert distriage.list_weeks(offline=True) == [CAPPED_WEEK, WEEK]


def test_http_session_refuses_unlisted_hosts():
    with pytest.raises(HostNotAllowed):
        PoliteSession().get("https://example.com/anything")
    with pytest.raises(HostNotAllowed):
        PoliteSession().get("http://www.ebi.ac.uk/europepmc/webservices/rest/search")  # not https


# ── the queue ────────────────────────────────────────────────────────────────────────────────


def test_import_weeks_into_the_queue(tmp_path):
    session = FakeSession(week_answer)
    path = tmp_path / "queue.sqlite"
    with q.opened(path) as conn:
        good = distriage.import_week(conn, distriage.fetch_week(WEEK, session))
        assert good == {"week": WEEK, "n": 3, "n_new": 3, "score_valid": True, "reasons": [], "notes": []}
        paper = q.get_paper(conn, "90000001")
        assert paper["stage"] == "new" and paper["source"] == "distriage"
        assert paper["distriage_score"] == 0.97 and paper["distriage_rank"] == 1 and paper["score_valid"] == 1
        assert paper["first_seen_week"] == WEEK
        assert paper["distriage_weeks"] == [{"week": WEEK, "score": 0.97, "rank": 1, "score_valid": True}]
        # Importing the same week again changes nothing and adds no duplicate listing.
        again = distriage.import_week(conn, distriage.fetch_week(WEEK, session))
        assert again["n_new"] == 0
        assert len(q.get_paper(conn, "90000001")["distriage_weeks"]) == 1
        assert conn.execute("SELECT COUNT(*) FROM imports").fetchone()[0] == 2

        capped = distriage.import_week(conn, distriage.fetch_week(CAPPED_WEEK, session), limit=5)
        assert capped["score_valid"] is False and capped["n"] == 5
        only_invalid = q.get_paper(conn, "91000024")  # the top of the capped week
        assert only_invalid["score_valid"] == 0 and only_invalid["distriage_score"] == pytest.approx(0.492)

    # The review app reads the file read-only.
    ro = q.connect_readonly(path)
    assert ro.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0] == str(q.SCHEMA_VERSION)
    with pytest.raises(sqlite3.OperationalError):
        ro.execute("DELETE FROM papers")


def test_best_score_prefers_valid_weeks(tmp_path):
    with q.opened(tmp_path / "queue.sqlite") as conn:
        q.upsert_metadata(conn, {"pmid": "123", "title": "T"}, source="distriage")
        q.record_distriage_week(conn, "123", "2026-09-07_2026-09-13", 0.49, 3, score_valid=False)
        assert q.get_paper(conn, "123")["score_valid"] == 0
        q.record_distriage_week(conn, "123", "2026-11-02_2026-11-08", 0.40, 700, score_valid=True)
        paper = q.get_paper(conn, "123")
        assert (paper["distriage_score"], paper["distriage_rank"], paper["score_valid"]) == (0.40, 700, 1)
        assert paper["first_seen_week"] == "2026-09-07_2026-09-13"
        assert [w["week"] for w in paper["distriage_weeks"]] == ["2026-09-07_2026-09-13", "2026-11-02_2026-11-08"]


def test_metadata_fills_gaps_but_never_overwrites(tmp_path):
    with q.opened(tmp_path / "queue.sqlite") as conn:
        assert q.upsert_metadata(conn, {"pmid": "PMID: 77", "title": "Original", "abstract": ""}, source="pmid_list")
        assert not q.upsert_metadata(conn, {"pmid": "77", "title": "Other", "abstract": "Now filled",
                                            "is_open_access": True, "year": "2025"}, source="distriage")
        paper = q.get_paper(conn, "77")
        assert (paper["title"], paper["abstract"], paper["is_open_access"], paper["year"]) == (
            "Original", "Now filled", 1, 2025)
        assert paper["source"] == "pmid_list"
        with pytest.raises(ValueError):
            q.upsert_metadata(conn, {"pmid": "abc"}, source="pmid_list")


def test_triage_moves_new_to_triaged_but_never_backwards(tmp_path):
    with q.opened(tmp_path / "queue.sqlite") as conn:
        for pmid in ("1", "2"):
            q.upsert_metadata(conn, {"pmid": pmid, "title": "T", "abstract": "A"}, source="pmid_list")
        conn.execute("UPDATE papers SET stage = 'drafted' WHERE pmid = '2'")
        event = {"classification": "curatable_experimental", "rationale": "NMR.", "model": "m", "prompt_version": "t1",
                 "criteria_sha256": "abc", "protein_hint": "Abc1", "timestamp": "2026-12-09T00:00:00+00:00"}
        q.set_triage(conn, {**event, "pmid": "1"})
        q.set_triage(conn, {**event, "pmid": "2"})
        assert q.get_paper(conn, "1")["stage"] == "triaged"
        assert q.get_paper(conn, "2")["stage"] == "drafted"
        assert q.get_paper(conn, "2")["llm_label"] == "curatable_experimental"
        assert q.stage_counts(conn) == {"triaged": 1, "drafted": 1}


def test_select_papers_orders_by_valid_score(tmp_path):
    with q.opened(tmp_path / "queue.sqlite") as conn:
        for pmid, score, valid in (("1", 0.49, False), ("2", 0.30, True), ("3", 0.90, True), ("4", None, None)):
            q.upsert_metadata(conn, {"pmid": pmid, "title": "T", "abstract": "" if pmid == "2" else "A"}, "distriage")
            if score is not None:
                q.record_distriage_week(conn, pmid, WEEK, score, 1, valid)
        assert [p["pmid"] for p in q.select_papers(conn)] == ["3", "2", "1", "4"]
        assert [p["pmid"] for p in q.select_papers(conn, require_abstract=True, limit=2)] == ["3", "1"]
        assert [p["pmid"] for p in q.select_papers(conn, pmids=["4", "x"])] == ["4"]
        assert q.select_papers(conn, pmids=[]) == []


# ── Europe PMC and PMID lists ────────────────────────────────────────────────────────────────


def epmc_answer(url, params, headers):
    assert url == epmc.SEARCH_URL
    assert params["resultType"] == "core" and "SRC:MED" in params["query"]
    assert '"' not in params["query"]  # unquoted EXT_ID: a quoted one-id batch silently finds nothing
    return FakeResponse((FIXTURES / "epmc_search.json").read_bytes())


def test_plain_text_decodes_escaped_html_and_keeps_comparisons():
    assert epmc.plain_text("E&lt;sub&gt;2&lt;/sub&gt; and <i>in vivo</i>") == "E2 and in vivo"
    assert epmc.plain_text("<h4>Aims</h4>p &lt; 0.05 and q &gt; 1") == "Aims p < 0.05 and q > 1"
    assert epmc.plain_text(None) == ""


def test_fetch_pmids_parses_batches_and_caches(data_dir):
    session = FakeSession(epmc_answer)
    records = epmc.fetch_pmids(["90000001", "PMID:90000004", "90000005", "90000001"], session=session)
    assert len(session.calls) == 1
    assert "EXT_ID:90000001 OR EXT_ID:90000004 OR EXT_ID:90000005" in session.calls[0]["params"]["query"]
    first = records["90000001"]
    assert first["title"] == "First invented paper: NMR of a disordered region in prostaglandin E2 carrier."
    assert first["abstract"].startswith("Background NMR and CD show")
    assert (first["journal"], first["year"], first["pmcid"], first["is_open_access"]) == (
        "Invented Journal", 2026, "PMC9000001", True)
    assert first["date_of_creation"] == "2026-12-02"
    assert records["90000004"]["is_open_access"] is False and records["90000004"]["publication_types"] == ["Journal Article"]
    assert records["90000005"] is None
    assert (data_dir / "cache" / "epmc" / "pmid" / "90000005.json").is_file()  # "not found" is cached too
    epmc.fetch_pmids(["90000001", "90000004", "90000005"], session=session)
    assert len(session.calls) == 1


def test_read_pmids_from_text_and_csv(tmp_path):
    text = tmp_path / "list.txt"
    text.write_text("# my list\nPMID: 123, 456\n789 # comment\n123\nnot-a-pmid\n")
    assert pmids.read_pmids(text) == ["123", "456", "789"]
    table = tmp_path / "list.csv"
    table.write_text("title,PMID\nA,111\nB,222.0\nC,\n")
    assert pmids.read_pmids(table) == ["111", "222"]
    with pytest.raises(ValueError):
        pmids.read_pmids(table, column="doi")


def test_pmid_import_cli_queues_found_and_unknown_pmids(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(epmc, "PoliteSession", lambda: FakeSession(epmc_answer))
    listing = tmp_path / "pmids.txt"
    listing.write_text("90000001\n90000004\n90000005\n")
    queue_path = tmp_path / "queue.sqlite"
    assert pmids.main([str(listing), "--queue", str(queue_path)]) == 0
    assert "Not in Europe PMC yet" in capsys.readouterr().out
    with q.opened(queue_path) as conn:
        assert q.get_paper(conn, "90000001")["is_open_access"] == 1
        assert q.get_paper(conn, "90000004")["abstract"].startswith("Crystal structure")
        unknown = q.get_paper(conn, "90000005")
        assert unknown["title"] is None and unknown["stage"] == "new" and unknown["source"] == "pmid_list"
        details = json.loads(conn.execute("SELECT details FROM imports").fetchone()[0])
        assert details["not_found_in_europe_pmc"] == ["90000005"]


def test_distriage_cli_imports_cached_weeks_offline(tmp_path, monkeypatch, capsys):
    session = FakeSession(week_answer)
    distriage.list_weeks(session)
    distriage.fetch_week(WEEK, session)
    distriage.fetch_week(CAPPED_WEEK, session)
    monkeypatch.setattr(distriage, "PoliteSession", lambda: FakeSession(lambda *a: pytest.fail("no network")))
    queue_path = tmp_path / "queue.sqlite"
    assert distriage.main(["--weeks", "all", "--offline", "--limit", "2", "--queue", str(queue_path)]) == 0
    out = capsys.readouterr().out
    assert "INVALID scores" in out and f"{WEEK}: 2 papers (2 new), valid" in out
    with q.opened(queue_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0] == 4


# ── cross-reference ──────────────────────────────────────────────────────────────────────────


def _week(week_id, pmids_scores, valid=True):
    docs = [{"pmid": p, "rank": i + 1, "score": s, "title": f"t{p}", "abstract": "a", "year": 2026}
            for i, (p, s) in enumerate(pmids_scores)]
    return distriage.Week(week=week_id, docs=docs, validity={"score_valid": valid, "reasons": [], "notes": []})


def test_weak_label_stats_counts_only_valid_weeks():
    weeks = [
        _week("2026-11-02_2026-11-08", [("1", 0.99), ("2", 0.9)] + [(str(100 + i), 0.5) for i in range(20)]),
        _week("2026-11-09_2026-11-15", [("3", 0.98)] + [(str(200 + i), 0.4) for i in range(30)] + [("4", 0.1)]),
        _week("2026-09-07_2026-09-13", [("5", 0.5)], valid=False),
    ]
    stats = xref.weak_label_stats(weeks, {"1", "4", "5"}, ks=(1, 10, 20))
    assert stats["n_valid_weeks"] == 2 and stats["weak_positives"] == 2
    assert stats["weak_positives_in_top_k"] == {1: 1, 10: 1, 20: 1}
    assert stats["mean_precision_at_k"][1] == pytest.approx(0.5)
    assert stats["mean_precision_at_k"][10] == pytest.approx(0.05)


def test_listing_index_and_score_summary():
    index = xref.listing_index([_week("2026-11-02_2026-11-08", [("1", 0.9), ("2", 0.4)])])
    assert index["2"]["rank"] == 2 and index["2"]["n_in_week"] == 2
    s = xref.score_summary([0.1, 0.5, 0.9, 1.0])
    assert s["n"] == 4 and s["max"] == 1.0 and s["share_ge_0_5"] == 0.75 and s["share_ge_0_9"] == 0.5


@pytest.mark.network
@network
def test_live_week_index_is_reachable():
    weeks = distriage.list_weeks(PoliteSession())
    assert weeks and all(distriage.week_dates(w) for w in weeks)

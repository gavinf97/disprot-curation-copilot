"""Hand-off: accepted drafts written as files in DisProt's external_submissions shape. Nothing is sent.

Runs on the synthetic snapshot and run in tests/fixtures/review/, in a temporary data folder.
"""

from __future__ import annotations

import csv
import hashlib
import json
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator

from disprot_curation import config
from disprot_curation.handoff import export as handoff
from disprot_curation.review.app import create_app
from disprot_curation.snapshot.build import build

FIX = Path(__file__).with_name("fixtures") / "review"
ME = {"name": "Test Curator", "orcid": "0000-0002-1825-0097", "curator_id": "test.curator"}
D1, D2, D3 = (f"testrun/99000001/{n}" for n in (1, 2, 3))
BLOCKING = "residue numbering not confirmed by code: a curator must check it"


@pytest.fixture
def app(tmp_path, monkeypatch):
    """The review app on a temporary data folder holding the synthetic snapshot and run."""
    root = tmp_path / "data"
    monkeypatch.setenv("DISPROT_CURATION_DATA", str(root))
    build("public", FIX / "snapshot", root / "snapshot" / "public.sqlite")
    shutil.copytree(FIX / "runs", root / "runs")
    with TestClient(create_app(), base_url="http://127.0.0.1:8765") as client:
        yield client


def call(client, url: str, **body) -> dict:
    r = client.post(url, json=body)
    assert r.status_code == 200, r.text
    return r.json()


def review(client) -> None:
    """Accept draft 1, edit draft 2 (the edit fixes its blocking check), reject draft 3."""
    assert client.put("/api/curator", json=ME).status_code == 200
    for draft_id in (D1, D2):
        call(client, "/api/draft/quote-opened", draft_id=draft_id, index=0)
    call(client, "/api/draft/accept", draft_id=D1)
    call(client, "/api/draft/edit", draft_id=D2, changes={"start": 3}, resolves=[BLOCKING])
    call(client, "/api/draft/reject", draft_id=D3, reason="Not supported by the paper.")


def records(summary: dict) -> list[dict]:
    path = Path(summary["folder"]) / "external_submissions.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def rewrite_draft(draft_id: str, change) -> None:
    """Changes one draft in the run's drafts.jsonl, as a new agent run would."""
    path = config.runs_dir() / "testrun" / "99000001" / "drafts.jsonl"
    drafts = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    for draft in drafts:
        if draft["draft_id"] == draft_id:
            change(draft)
    path.write_text("".join(json.dumps(d) + "\n" for d in drafts), encoding="utf-8")


def test_export_writes_valid_submissions(app):
    review(app)
    summary = handoff.export(run="testrun")
    folder = Path(summary["folder"])
    assert folder.parent == config.exports_dir()
    assert sorted(p.name for p in folder.iterdir()) == sorted(handoff.FILES)
    found = records(summary)
    validator = Draft202012Validator(handoff.load_schema(), format_checker=Draft202012Validator.FORMAT_CHECKER)
    for rec in found:
        assert not list(validator.iter_errors(rec))
    by_draft = {r["ai_provenance"]["draft_id"]: r for r in found}
    assert list(by_draft) == [D1, D2]  # the rejected draft is not exported
    one, two = by_draft[D1], by_draft[D2]
    assert one["ext_submit_id"] == hashlib.sha256(D1.encode()).hexdigest()[:24]
    assert one["acc"] == "X9REV1" and one["region"]["start"] == 41 and one["region"]["reference_id"] == "99000001"
    assert one["region"]["ec_go"] == "EXP" and one["region"]["reference_source"] == "pmid"
    assert one["region"]["reference_html"] == ("A synthetic paper for testing the review app <i> Doe J, Roe R </i> "
                                               "J Synth Biol, 2099")
    assert one["user"] == {"curator_id": "test.curator", "curator_name": "Test Curator",
                           "curator_orcid": "0000-0002-1825-0097"}
    assert one["ai_provenance"]["review_state"] == "accepted" and one["ai_provenance"]["quotes_verified"] is True
    assert two["region"]["start"] == 3 and two["ai_provenance"]["review_state"] == "edited"
    assert two["ai_provenance"]["edited_fields"] == ["start"]
    assert two["ai_provenance"]["coordinates_status"] == "edited_by_curator"
    assert "AI-assisted annotation" in two["comment"] and "edited and accepted by Test Curator" in two["comment"]

    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["counts"] == {"exported": 2, "accepted": 1, "edited": 1, "refused": 0, "papers": 1, "proteins": 1}
    for entry in manifest["files"]:
        assert entry["sha256"] == hashlib.sha256((folder / entry["name"]).read_bytes()).hexdigest()
    assert manifest["schema"]["sha256"] == hashlib.sha256(handoff.SCHEMA_PATH.read_bytes()).hexdigest()
    assert "Nothing was sent to DisProt" in manifest["note"]

    with open(folder / "annotations.tsv", encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh, delimiter="\t"))
    assert [r["draft_id"] for r in rows] == [D1, D2] and rows[1]["edited_fields"] == "start"
    assert list(rows[0]) == list(handoff.TSV_COLUMNS)


def test_export_needs_a_curator_and_an_accepted_draft(app):
    with pytest.raises(handoff.ExportError, match="Settings"):
        handoff.export()
    assert app.put("/api/curator", json=ME).status_code == 200
    with pytest.raises(handoff.ExportError, match="Nothing to export"):
        handoff.export()


def test_export_refuses_drafts_changed_after_review(app):
    review(app)
    rewrite_draft(D1, lambda d: d["region"].update(end=79))
    summary = handoff.export()
    assert [r["ai_provenance"]["draft_id"] for r in records(summary)] == [D2]
    (refused,) = summary["refused"]
    assert refused["draft_id"] == D1 and any("changed after it was reviewed" in r for r in refused["reasons"])


def test_export_refuses_unresolved_blocking_checks(app):
    review(app)
    rewrite_draft(D2, lambda d: d["checks"]["blocking"].append("a new check failed"))
    rewrite_draft(D1, lambda d: d["checks"]["blocking"].append("another new check failed"))
    with pytest.raises(handoff.ExportError) as error:
        handoff.export()
    reasons = {r["draft_id"]: r["reasons"] for r in error.value.refused}
    assert set(reasons) == {D1, D2}
    assert "Unresolved blocking check: a new check failed" in reasons[D2]
    assert not list(config.exports_dir().glob("*/manifest.json"))  # nothing was written


def test_submission_ids_stay_the_same(app):
    review(app)
    first, second = handoff.export(), handoff.export()
    assert first["folder"] != second["folder"]
    assert [r["ext_submit_id"] for r in records(first)] == [r["ext_submit_id"] for r in records(second)]


def test_schema_refuses_bad_records(app):
    review(app)
    (good, _) = records(handoff.export())
    assert handoff.validate([good]) == []

    def broken(change) -> list[str]:
        rec = json.loads(json.dumps(good))
        change(rec)
        return handoff.validate([rec])

    assert any("start is after end" in e for e in broken(lambda r: r["region"].update(start=500)))
    assert broken(lambda r: r["region"].update(term_id="IDPO:2"))
    assert broken(lambda r: r["region"].update(statement=[]))
    assert broken(lambda r: r.update(acc="not an accession"))
    assert broken(lambda r: r.update(sent_to="DisProt"))  # no fields beyond the schema
    assert broken(lambda r: r["ai_provenance"].update(review_state="proposed"))


def test_command_line(app, tmp_path, capsys):
    assert app.put("/api/curator", json=ME).status_code == 200
    assert handoff.main(["--run", "testrun"]) == 1  # nothing accepted yet
    assert "Export stopped" in capsys.readouterr().err
    review(app)
    assert handoff.main(["--run", "../testrun"]) == 1
    out = tmp_path / "handoff"
    assert handoff.main(["--run", "testrun", "--out", str(out)]) == 0
    assert "Nothing was sent to DisProt" in capsys.readouterr().out
    (folder,) = out.iterdir()
    assert sorted(p.name for p in folder.iterdir()) == sorted(handoff.FILES)

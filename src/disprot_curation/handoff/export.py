"""Hand-off to DisProt: accepted and edited drafts, written as files in the shape of DisProt's
external_submissions collection. Nothing is sent anywhere; the DisProt team imports the files.

    python -m disprot_curation.handoff.export [--run RUN] [--out DIR]

Writes data/exports/<UTC timestamp>/ (or DIR/<UTC timestamp>/ with --out):

    external_submissions.jsonl  one record per region, each validated against external_submission.schema.json
    annotations.tsv             the same regions, one readable row each
    manifest.json               counts, refused drafts with the reasons, sha256 of each file

The current state of each draft comes from the review log applied over the draft files. A draft is
refused while a blocking check is unresolved or when it changed after it was reviewed. Every
accepted or edited draft is written each time; `ext_submit_id` is a hash of the draft id, so the
same region keeps the same id from one export to the next.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import html
import io
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from jsonschema import Draft202012Validator

from disprot_curation import __version__, config
from disprot_curation.review import curator as curators
from disprot_curation.review import runs
from disprot_curation.review.paths import part
from disprot_curation.review.state import POSITIVE, draft_state, export_problems
from disprot_curation.review.store import Store
from disprot_curation.review.terms import Terms
from disprot_curation.review.text import OWN_WORDS, PaperText

TOOL = "disprot-curation-copilot"
SCHEMA_PATH = Path(__file__).with_name("external_submission.schema.json")
FILES = ("external_submissions.jsonl", "annotations.tsv", "manifest.json")
TSV_COLUMNS = ("ext_submit_id", "draft_id", "pmid", "acc", "protein", "start", "end", "term_id", "term_name",
               "ec_id", "ec_name", "review_state", "edited_fields", "reviewed_by", "reviewed_at",
               "quotes_verified", "coordinates_status", "novelty", "cross_refs", "statements")


class ExportError(RuntimeError):
    def __init__(self, message: str, refused: list[dict] | None = None) -> None:
        super().__init__(message)
        self.refused = refused or []


def submission_id(draft_id: str) -> str:
    """Deterministic: the same draft always gets the same id."""
    return hashlib.sha256(draft_id.encode("utf-8")).hexdigest()[:24]


def load_schema() -> dict:
    try:
        return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ExportError(f"{SCHEMA_PATH.name} is missing from this installation, so nothing can be checked or "
                          "written. Reinstall the package (pyproject.toml package-data must list handoff/*.json).") from None


def reference_html(paper: dict) -> str | None:
    """Title, <i>authors</i>, journal, year: the way DisProt shows a reference."""
    title = str(paper.get("title") or "").strip()
    if not title:
        return None
    authors = paper.get("authors")
    if isinstance(authors, list):
        authors = ", ".join(str(a) for a in authors if a)
    out = html.escape(title, quote=False)
    if authors:
        out += f" <i> {html.escape(str(authors), quote=False)} </i>"
    tail = ", ".join(str(x) for x in (paper.get("journal"), paper.get("year")) if x)
    return f"{out} {html.escape(tail, quote=False)}".strip()


def _blank(value) -> str | None:
    value = str(value or "").strip()
    return value or None


def _partners(given) -> list[dict]:
    out = []
    for p in given or []:
        if isinstance(p, dict) and p.get("db") and p.get("id"):
            out.append({"db": str(p["db"]), "id": str(p["id"]),
                        "partner_start": p.get("partner_start") if isinstance(p.get("partner_start"), int) else None,
                        "partner_end": p.get("partner_end") if isinstance(p.get("partner_end"), int) else None,
                        "operator": _blank(p.get("operator"))})
    return out


def collect(run: str | None = None, store: Store | None = None) -> tuple[list[dict], list[dict]]:
    """(exportable items, refused drafts) among the accepted and edited drafts."""
    store = store or Store()
    events = store.by_object("draft")
    items, refused = [], []
    for ref in runs.list_papers(run):
        drafts = runs.drafts(ref)
        if not any(d["draft_id"] in events for d in drafts):
            continue
        text = PaperText.read(ref.file(runs.TEXT)) if ref.has(runs.TEXT) else None
        meta = runs.paper_meta(ref)
        for draft in drafts:
            view = draft_state(draft, events.get(draft["draft_id"], []), text)
            if view["state"] not in POSITIVE:
                continue
            problems = export_problems(view)
            if problems:
                refused.append({"draft_id": draft["draft_id"], "state": view["state"], "reasons": problems})
            else:
                items.append({"ref": ref, "draft": draft, "view": view, "paper": meta, "has_text": text is not None})
    return items, refused


def record(item: dict, user: dict, created: str, terms: Terms) -> dict:
    """One external submission in DisProt's shape, with ai_provenance."""
    ref, draft, view, paper = item["ref"], item["draft"], item["view"], item["paper"]
    region = view["region"]
    provenance = draft.get("provenance") or {}
    checks = draft.get("checks") or {}
    term = terms.get(str(region.get("term_id") or "")) or {}
    ec = terms.get(str(region.get("ec_id") or "")) or {}
    details = terms.details(str(region.get("term_id") or ""), str(region.get("term_ontology") or ""))
    quotes = [s for s in view["statements"] if s["type"] not in OWN_WORDS]
    decision = view["decision"] or {}
    reviewer = (decision.get("curator") or {}).get("name") or user["name"]
    state = view["state"]
    coordinates = (checks.get("coordinates") or {}).get("status")
    if {"start", "end"} & set(view["edited_fields"]):
        coordinates = "edited_by_curator"
    model = provenance.get("model")
    day = str(decision.get("at") or created)[:10]
    comment = (f"AI-assisted annotation: drafted by {model or 'a model'} with {TOOL} {__version__} "
               f"(run {ref.run_id}) from PMID {ref.pmid}; "
               f"{'accepted' if state == 'accepted' else 'edited and accepted'} by {reviewer} on {day}.")
    return {
        "ext_submit_id": submission_id(draft["draft_id"]),
        "acc": str((draft.get("protein") or {}).get("acc") or ""),
        "region": {
            "start": region.get("start"),
            "end": region.get("end"),
            "term_id": region.get("term_id"),
            "term_name": region.get("term_name"),
            "term_namespace": region.get("term_namespace"),
            "term_ontology": region.get("term_ontology"),
            "disprot_namespace": region.get("disprot_namespace"),
            "ec_id": region.get("ec_id"),
            "ec_name": region.get("ec_name"),
            "ec_ontology": region.get("ec_ontology") or "ECO",
            "ec_go": _blank(region.get("ec_go") or ec.get("go_evidence_code")),
            "reference_id": str(region.get("reference_id") or ref.pmid),
            "reference_source": "pmid",
            "reference_html": reference_html(paper),
            "statement": [{"type": s["type"], "text": s["text"]} for s in view["statements"]],
            "cross_refs": [{"db": str(x.get("db")), "id": str(x.get("id"))} for x in region.get("cross_refs") or []
                           if isinstance(x, dict) and x.get("db") and x.get("id")],
            "interaction_partner": _partners(region.get("interaction_partner")),
            "sequence_construct": _blank(region.get("sequence_construct")),
            "term_def": details.get("definition"),
            "term_comment": None,
            "term_is_obsolete": details.get("obsolete", False if term else None),
            "term_not_annotate": None,
        },
        "comment": comment,
        "creation_date": created,
        "user": {"curator_id": _blank(user.get("curator_id")), "curator_name": user["name"],
                 "curator_orcid": _blank(user.get("orcid"))},
        "ai_provenance": {
            "tool": TOOL,
            "tool_version": __version__,
            "model": model,
            "run_id": ref.run_id,
            "draft_id": draft["draft_id"],
            "skill_version": provenance.get("skill_version"),
            "quotes_verified": item["has_text"] and bool(quotes) and all(s["found"] is True for s in quotes),
            "coordinates_status": coordinates,
            "reviewed_by": reviewer,
            "reviewed_at": decision.get("at") or created,
            "review_state": state,
            "edited_fields": view["edited_fields"],
            "overridden_checks": [{"problem": b["problem"], "note": b["note"]} for b in view["blocking"]
                                  if b.get("how") == "override" and b.get("note")],
            "novelty": (draft.get("novelty") or {}).get("class"),
        },
    }


def _tsv(records: list[dict], items: list[dict]) -> str:
    def flat(value) -> str:
        return " ".join(str(value).split()) if value is not None else ""

    out = io.StringIO()
    writer = csv.writer(out, delimiter="\t", lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
    writer.writerow(TSV_COLUMNS)
    for rec, item in zip(records, items):
        reg, prov = rec["region"], rec["ai_provenance"]
        protein = (item["draft"].get("protein") or {}).get("name")
        writer.writerow([flat(v) for v in (
            rec["ext_submit_id"], prov["draft_id"], reg["reference_id"], rec["acc"], protein, reg["start"], reg["end"],
            reg["term_id"], reg["term_name"], reg["ec_id"], reg["ec_name"], prov["review_state"],
            ",".join(prov["edited_fields"]), prov["reviewed_by"], prov["reviewed_at"], prov["quotes_verified"],
            prov["coordinates_status"], prov["novelty"], ";".join(f"{x['db']}:{x['id']}" for x in reg["cross_refs"]),
            " | ".join(f"[{s['type']}] {s['text']}" for s in reg["statement"]))])
    return out.getvalue()


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def validate(records: list[dict]) -> list[str]:
    """Schema errors, plus start <= end, which a schema cannot say."""
    validator = Draft202012Validator(load_schema(), format_checker=Draft202012Validator.FORMAT_CHECKER)
    errors = []
    for rec in records:
        draft_id = (rec.get("ai_provenance") or {}).get("draft_id", "?")
        for error in validator.iter_errors(rec):
            where = "/".join(str(p) for p in error.absolute_path) or "record"
            errors.append(f"{draft_id}: {where}: {error.message}")
        region = rec.get("region") or {}
        if isinstance(region.get("start"), int) and isinstance(region.get("end"), int) and region["start"] > region["end"]:
            errors.append(f"{draft_id}: region start is after end")
    return errors


def export(run: str | None = None, out_base: Path | None = None, terms: Terms | None = None,
           store: Store | None = None) -> dict:
    """Writes the three files into a new folder and returns a summary. Raises ExportError."""
    user = curators.load()
    if not user:
        raise ExportError("Add your name in Settings (data/review/curator.json) first: it goes in each record.")
    if terms is None:
        from disprot_curation.snapshot.reader import Snapshot
        try:
            terms = Terms(Snapshot.open("best"))
        except FileNotFoundError:
            terms = Terms(None)
    items, refused = collect(run, store)
    if not items:
        message = "Nothing to export: no accepted or edited draft is ready."
        if refused:
            message += f" {len(refused)} accepted draft(s) were refused; see the reasons."
        raise ExportError(message, refused)
    created = datetime.now(timezone.utc).isoformat(timespec="seconds")
    records = [record(item, user, created, terms) for item in items]
    errors = validate(records)
    if errors:
        raise ExportError("Some records do not match the schema, so nothing was written: " + "; ".join(errors[:5]))

    jsonl = "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in records).encode("utf-8")
    tsv = _tsv(records, items).encode("utf-8")
    states = [r["ai_provenance"]["review_state"] for r in records]
    manifest = {
        "tool": TOOL,
        "tool_version": __version__,
        "created_at": created,
        "run": run,
        "schema": {"file": SCHEMA_PATH.name, "sha256": _sha256(SCHEMA_PATH.read_bytes())},
        "counts": {"exported": len(records), "accepted": states.count("accepted"), "edited": states.count("edited"),
                   "refused": len(refused), "papers": len({r["region"]["reference_id"] for r in records}),
                   "proteins": len({r["acc"] for r in records})},
        "refused": refused,
        "files": [
            {"name": FILES[0], "sha256": _sha256(jsonl), "bytes": len(jsonl), "records": len(records)},
            {"name": FILES[1], "sha256": _sha256(tsv), "bytes": len(tsv), "records": len(records)},
        ],
        "note": "Nothing was sent to DisProt. These files are for the DisProt team to check and import.",
    }
    base = Path(out_base or config.exports_dir())
    base.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    final, n = base / stamp, 1
    while final.exists():
        n += 1
        final = base / f"{stamp}-{n}"
    tmp = Path(tempfile.mkdtemp(prefix=".export-", dir=base))
    (tmp / FILES[0]).write_bytes(jsonl)
    (tmp / FILES[1]).write_bytes(tsv)
    (tmp / FILES[2]).write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, final)
    return {"folder": str(final), "stamp": final.name, "files": list(FILES), **{k: manifest[k] for k in ("counts", "refused")}}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--run", help="Only this run (a folder name under data/runs/)")
    parser.add_argument("--out", type=Path, help="Write into a new timestamped folder here (default: data/exports/)")
    args = parser.parse_args(argv)
    try:
        if args.run:
            part(args.run)
        summary = export(run=args.run, out_base=args.out)
    except (ExportError, ValueError) as error:
        print(f"Export stopped: {error}", file=sys.stderr)
        for item in getattr(error, "refused", []):
            print(f"  refused {item['draft_id']}: {'; '.join(item['reasons'])}", file=sys.stderr)
        return 1
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    print("Nothing was sent to DisProt. Give the folder above to the DisProt team.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

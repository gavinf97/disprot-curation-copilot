"""The frozen gold standard: DisTriage's own held-out test split, with public labels only.

Source: github.com/bitem-heg-geneve/DisTriage-api (MIT, per its README), pinned to one commit.
  experiment/data/pmid/DisProt Training Datasets.xlsx   sheets 'Positive pmid' (DisProt PMIDs),
                                                         'Negative pmid' (curated negatives, with a
                                                         LitSuggest score and a 'borderline' comment)
                                                         and 'Far-negative pmid' (a random pool)
  experiment/model/split_assignments.csv                 split, PMID, group (pos|neg|far_neg), source
  experiment/model/test_predictions.csv                  PMID, text, group, prob_pos, pred_label, ...
  experiment/model/summary.json                          config, counts and the reported metrics
The test split has 1,163 PMIDs: 662 positives, 70 curated hard negatives, 431 far-negatives drawn
at random from MEDLINE. Far-negatives are trivially unlike DisProt papers, so results are always
reported separately for positives vs hard negatives and positives vs far-negatives.

Written to benchmarks/splits/ (committed): PMIDs, labels, DisTriage's score and the publication
year from Europe PMC. No titles or abstracts: those stay in data/cache/.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from datetime import date
from pathlib import Path
from urllib.parse import quote

from disprot_curation import config
from disprot_curation.intake.http import PoliteSession, cache_dir, write_atomic

REPO = "bitem-heg-geneve/DisTriage-api"
# Checked 2026-12-09: the latest commit, "fix: /status projection must carry predictions ..." (2026-11-10).
DEFAULT_REF = "8ccdd69969242aa532d2bf957c65448a98b283af"

FILES = {
    "training_xlsx": "experiment/data/pmid/DisProt Training Datasets.xlsx",
    "split_assignments": "experiment/model/split_assignments.csv",
    "test_predictions": "experiment/model/test_predictions.csv",
    "summary": "experiment/model/summary.json",
}
LABELS = {"pos": "positive", "neg": "negative", "far_neg": "far_negative"}
SPLIT_COLUMNS = ("pmid", "label", "split", "distriage_score", "distriage_text_source", "negative_comment", "pub_year")
SPLIT_NAME = "triage_distriage_test"


def splits_dir() -> Path:
    return config.REPO_ROOT / "benchmarks" / "splits"


def split_path() -> Path:
    return splits_dir() / f"{SPLIT_NAME}.csv"


def manifest_path() -> Path:
    return splits_dir() / f"{SPLIT_NAME}.manifest.json"


# ── fetching ──────────────────────────────────────────────────────────────────────────────────


def resolve_commit(session: PoliteSession, ref: str) -> dict:
    """{sha, date, message} of a branch, tag or sha, from the public GitHub API (read-only GET).

    GitHub throttles API requests without its JSON media type, so it is always sent. With a full
    sha the files can be fetched even if the API is unavailable; date and message are then None.
    """
    url = f"https://api.github.com/repos/{REPO}/commits/{quote(ref, safe='')}"
    try:
        data = session.get(url, headers={"Accept": "application/vnd.github+json"}).json()
    except Exception:
        if re.fullmatch(r"[0-9a-f]{40}", ref):
            return {"sha": ref, "date": None, "message": None}
        raise
    return {"sha": data["sha"], "date": data["commit"]["committer"]["date"],
            "message": data["commit"]["message"].splitlines()[0]}


def fetch_file(session: PoliteSession, sha: str, path: str) -> bytes:
    """One repository file at a commit, cached under data/cache/distriage/github/<sha>/."""
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("Pass a full commit sha, so the cache is immutable.")
    local = cache_dir("distriage") / "github" / sha / path
    if local.is_file():
        return local.read_bytes()
    url = f"https://raw.githubusercontent.com/{REPO}/{sha}/{quote(path)}"
    data = session.get(url).content
    write_atomic(local, data)
    return data


def fetch_sources(session: PoliteSession | None = None, ref: str = DEFAULT_REF) -> dict:
    """All four files at the commit, with their sha256, plus the commit's date and message."""
    session = session or PoliteSession()
    commit = resolve_commit(session, ref)
    files = {}
    for key, path in FILES.items():
        data = fetch_file(session, commit["sha"], path)
        files[key] = {"path": path, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), "data": data}
    return {"commit": commit, "files": files}


# ── parsing ───────────────────────────────────────────────────────────────────────────────────


def _csv_rows(data: bytes) -> list[dict]:
    csv.field_size_limit(1 << 30)  # test_predictions.csv holds whole texts in one column
    return list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))


def _pmid(value) -> str | None:
    text = str(value or "").strip()
    if text.endswith(".0"):
        text = text[:-2]
    return text if text.isdigit() else None


def read_training_sheets(data: bytes) -> dict:
    """{'positive': set, 'negative': {pmid: comment}, 'far_negative_pool': set} from the xlsx."""
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    sheets = {ws.title.strip().lower(): list(ws.iter_rows(values_only=True)) for ws in wb.worksheets}
    wb.close()

    def first_column(name: str) -> list[tuple]:
        rows = sheets.get(name) or []
        return [r for r in rows[1:] if r and _pmid(r[0])]

    return {
        "positive": {_pmid(r[0]) for r in first_column("positive pmid")},
        "negative": {_pmid(r[0]): (str(r[2]).strip() if len(r) > 2 and r[2] else "")
                     for r in first_column("negative pmid")},
        "far_negative_pool": {_pmid(r[0]) for r in first_column("far-negative pmid")},
    }


def build_split_rows(sources: dict, pub_years: dict[str, int | None]) -> tuple[list[dict], dict]:
    """The frozen rows and the cross-checks behind them. Raises if the sources disagree."""
    files = sources["files"]
    predictions = _csv_rows(files["test_predictions"]["data"])
    assignments = {_pmid(r["PMID"]): r for r in _csv_rows(files["split_assignments"]["data"])}
    sheets = read_training_sheets(files["training_xlsx"]["data"])

    rows, problems = [], []
    for p in predictions:
        pmid = _pmid(p["PMID"])
        group = p["group"].strip()
        if pmid is None or group not in LABELS:
            problems.append(f"bad row: PMID={p.get('PMID')!r} group={group!r}")
            continue
        assigned = assignments.get(pmid)
        if assigned is None or assigned["split"].strip() != "test" or assigned["group"].strip() != group:
            problems.append(f"{pmid}: split_assignments says {assigned and (assigned['split'], assigned['group'])}")
        if group == "pos" and pmid not in sheets["positive"]:
            problems.append(f"{pmid}: positive but not in the 'Positive pmid' sheet")
        if group == "neg" and pmid not in sheets["negative"]:
            problems.append(f"{pmid}: negative but not in the 'Negative pmid' sheet")
        rows.append({
            "pmid": pmid,
            "label": LABELS[group],
            "split": "test",
            "distriage_score": p["prob_pos"].strip(),
            "distriage_text_source": p["source"].strip(),
            "negative_comment": sheets["negative"].get(pmid, "") if group == "neg" else "",
            "pub_year": pub_years.get(pmid) or "",
        })
    if len({r["pmid"] for r in rows}) != len(rows):
        problems.append("duplicate PMIDs in test_predictions.csv")
    n_test_assigned = sum(1 for r in assignments.values() if r["split"].strip() == "test")
    if n_test_assigned != len(rows):
        problems.append(f"split_assignments has {n_test_assigned} test PMIDs, test_predictions {len(rows)}")
    if problems:
        raise ValueError("DisTriage sources disagree:\n" + "\n".join(problems[:20]))
    rows.sort(key=lambda r: (r["label"], int(r["pmid"])))
    checks = {
        "test_predictions_rows": len(predictions),
        "split_assignments_test_rows": n_test_assigned,
        "every_label_matches_split_assignments": True,
        "positives_found_in_positive_sheet": sum(1 for r in rows if r["label"] == "positive"),
        "negatives_found_in_negative_sheet": sum(1 for r in rows if r["label"] == "negative"),
        "far_negatives_in_far_negative_sheet": sum(1 for r in rows if r["label"] == "far_negative"
                                                   and r["pmid"] in sheets["far_negative_pool"]),
        "far_negative_note": "The test far-negatives are not in the xlsx 'Far-negative pmid' sheet: per the "
                             "experiment README they were drawn at random from MEDLINE by sample_and_fetch.py.",
    }
    return rows, checks


def write_split(rows: list[dict], sources: dict, checks: dict, epmc: dict, out_dir: Path | None = None) -> dict:
    """Writes the CSV and its manifest; returns the manifest."""
    out_dir = Path(out_dir or splits_dir())
    out_dir.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=SPLIT_COLUMNS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    data = buf.getvalue().encode("utf-8")
    csv_path = out_dir / f"{SPLIT_NAME}.csv"
    write_atomic(csv_path, data)

    summary = json.loads(sources["files"]["summary"]["data"])
    counts = {label: sum(1 for r in rows if r["label"] == label) for label in LABELS.values()}
    years = [int(r["pub_year"]) for r in rows if str(r["pub_year"]).isdigit()]
    manifest = {
        "name": SPLIT_NAME,
        "created": date.today().isoformat(),
        "description": "DisTriage's held-out test split (PubMedBERT fine-tuned for DisProt triage), frozen for "
                       "comparing LLM triage with DisTriage on the same items. PMIDs and public labels only.",
        "csv": f"benchmarks/splits/{SPLIT_NAME}.csv",
        "csv_sha256": hashlib.sha256(data).hexdigest(),
        "source": {"repository": f"https://github.com/{REPO}", "commit": sources["commit"]["sha"],
                   "commit_date": sources["commit"]["date"], "commit_message": sources["commit"]["message"],
                   "license": "MIT (stated in the repository README)"},
        "source_files": {k: {"path": v["path"], "bytes": v["bytes"], "sha256": v["sha256"]}
                         for k, v in sources["files"].items()},
        "columns": {
            "pmid": "PubMed id",
            "label": "positive (a DisProt PMID) | negative (curated non-DisProt paper, hard) | far_negative "
                     "(random MEDLINE record, easy)",
            "split": "always 'test' (DisTriage's group-aware 15% hold-out)",
            "distriage_score": "prob_pos from test_predictions.csv; DisTriage's own decision is score >= 0.5",
            "distriage_text_source": "what DisTriage read: MEDLINE (title + abstract) or PMC (title + first 6,000 "
                                     "characters of full text). The LLM reads title + abstract only.",
            "negative_comment": "the 'Comment' column of the 'Negative pmid' sheet ('borderline' or empty)",
            "pub_year": "pubYear from Europe PMC, fetched on the manifest date; empty if not found",
        },
        "label_mapping": {"pos": "positive", "neg": "negative", "far_neg": "far_negative"},
        "counts": {
            "total": len(rows), **counts,
            "by_text_source": {s: sum(1 for r in rows if r["distriage_text_source"] == s)
                               for s in sorted({r["distriage_text_source"] for r in rows})},
            "negative_borderline": sum(1 for r in rows if r["negative_comment"] == "borderline"),
            "pub_year_ge_2025": sum(1 for y in years if y >= 2025),
            "pub_year_missing": len(rows) - len(years),
            "pub_year_range": [min(years), max(years)] if years else None,
        },
        "checks": checks,
        "europe_pmc": epmc,
        "distriage_reported_test_metrics": summary.get("metrics", {}).get("test_context"),
        "distriage_training_config": summary.get("config"),
    }
    write_atomic(out_dir / f"{SPLIT_NAME}.manifest.json",
                 (json.dumps(manifest, indent=2, sort_keys=False) + "\n").encode("utf-8"))
    return manifest


def build(ref: str = DEFAULT_REF, session: PoliteSession | None = None, out_dir: Path | None = None) -> dict:
    """Fetches the sources and Europe PMC years, then writes the frozen split. Free (public GETs)."""
    from disprot_curation.intake.epmc import fetch_pmids

    session = session or PoliteSession()
    sources = fetch_sources(session, ref)
    predictions = _csv_rows(sources["files"]["test_predictions"]["data"])
    pmids = [p for p in (_pmid(r["PMID"]) for r in predictions) if p]
    records = fetch_pmids(pmids, session=session)
    pub_years = {p: (r or {}).get("year") for p, r in records.items()}
    not_found = sorted((p for p, r in records.items() if r is None), key=int)
    rows, checks = build_split_rows(sources, pub_years)
    epmc = {"fetched_on": date.today().isoformat(), "asked": len(pmids), "found": len(pmids) - len(not_found),
            "not_found": not_found,
            "with_abstract": sum(1 for r in records.values() if r and r.get("abstract"))}
    return write_split(rows, sources, checks, epmc, out_dir)


def load_split(path: Path | None = None) -> list[dict]:
    """The frozen split with typed fields (score float, pub_year int or None)."""
    with Path(path or split_path()).open(newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    for r in rows:
        r["distriage_score"] = float(r["distriage_score"])
        r["pub_year"] = int(r["pub_year"]) if str(r.get("pub_year") or "").isdigit() else None
    return rows

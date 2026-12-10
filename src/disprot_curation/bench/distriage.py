"""DisTriage's curated negative PMIDs, the source of the curation benchmark's negative papers.

The DisTriage team (SIBiLS, BiTeM group, HES-SO Geneva) published the PMID lists they trained on
in their public repository bitem-heg-geneve/DisTriage-api, file
experiment/data/pmid/DisProt Training Datasets.xlsx. Its sheets:

* 'Positive pmid': PMIDs curated in DisProt;
* 'Negative pmid': PMID, LitSuggest score, comment. Papers a literature-recommendation model
  ranked as candidates but DisProt curators did not curate: hard negatives. Rows commented
  'borderline' are doubtful and are dropped here;
* 'Far-negative pmid': random PubMed papers. Not used here: the curation benchmark's negatives
  should look curatable at first sight. (They are not trivially easy for triage: at its threshold
  DisTriage passes about 5% of them, much as for the hard negatives; docs/reports/triage-benchmark.md.)

The file is downloaded once (GET, raw.githubusercontent.com) into data/cache/distriage/ and its
sha256 goes into the split manifest.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from pathlib import Path

from disprot_curation import config

REPO = "bitem-heg-geneve/DisTriage-api"
FILE_PATH = "experiment/data/pmid/DisProt Training Datasets.xlsx"
URL = f"https://raw.githubusercontent.com/{REPO}/main/experiment/data/pmid/DisProt%20Training%20Datasets.xlsx"
NEGATIVE_SHEET = "Negative pmid"


def cache_path() -> Path:
    return config.data_dir() / "cache" / "distriage" / "DisProt Training Datasets.xlsx"


def download(refresh: bool = False) -> Path:
    """The workbook, from the cache or the public repository."""
    path = cache_path()
    if path.is_file() and not refresh:
        return path
    from disprot_curation.intake.http import PoliteSession  # GET only, allowlisted hosts

    session = PoliteSession()
    try:
        data = session.get(URL).content
    finally:
        session.close()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    tmp.write_bytes(data)
    tmp.replace(path)
    return path


def negatives(path: Path | None = None) -> list[dict]:
    """Rows of the 'Negative pmid' sheet: {pmid, litsuggest_score, borderline}."""
    import openpyxl

    wb = openpyxl.load_workbook(path or cache_path(), read_only=True, data_only=True)
    try:
        ws = wb[NEGATIVE_SHEET]
        out = []
        for i, row in enumerate(ws.iter_rows(values_only=True)):
            if i == 0 or not row or row[0] is None:
                continue
            pmid = str(row[0]).strip().split(".")[0]
            if not pmid.isdigit():
                continue
            score = None
            try:
                score = round(float(row[1]), 4) if len(row) > 1 and row[1] not in (None, "") else None
            except (TypeError, ValueError):
                pass
            comment = str(row[2]).strip().lower() if len(row) > 2 and row[2] else ""
            out.append({"pmid": pmid, "litsuggest_score": score, "borderline": comment == "borderline"})
        return out
    finally:
        wb.close()


def provenance(path: Path | None = None) -> dict:
    """Where the negatives came from, for the manifest."""
    path = path or cache_path()
    stat = path.stat()
    return {
        "repository": f"https://github.com/{REPO}",
        "file": FILE_PATH,
        "url": URL,
        "sheet": NEGATIVE_SHEET,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "downloaded_at": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(timespec="seconds"),
    }

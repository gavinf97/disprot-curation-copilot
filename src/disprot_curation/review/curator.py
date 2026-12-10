"""Who is reviewing: data/review/curator.json (name, ORCID, DisProt curator id). Stays on this computer."""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path

from disprot_curation import config

ORCID = re.compile(r"^\d{4}-\d{4}-\d{4}-\d{3}[\dX]$")
CURATOR_ID = re.compile(r"^[A-Za-z0-9._@-]{1,64}$")


class BadCurator(ValueError):
    pass


def path() -> Path:
    return config.review_db_path().parent / "curator.json"


def orcid_ok(orcid: str) -> bool:
    """Format and ISO 7064 11,2 check digit, as ORCID defines them."""
    if not ORCID.match(orcid):
        return False
    digits = orcid.replace("-", "")
    total = 0
    for d in digits[:-1]:
        total = (total + int(d)) * 2
    check = (12 - total % 11) % 11
    return digits[-1] == ("X" if check == 10 else str(check))


def load() -> dict | None:
    """The saved identity, or None when nobody has set one yet."""
    try:
        data = json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not str(data.get("name") or "").strip():
        return None
    return {k: str(data.get(k) or "").strip() for k in ("name", "orcid", "curator_id")}


def clean(data: dict) -> dict:
    if not isinstance(data, dict):
        raise BadCurator("Send name, orcid and curator_id.")
    name = str(data.get("name") or "").strip()
    orcid = str(data.get("orcid") or "").strip().upper()
    curator_id = str(data.get("curator_id") or "").strip()
    if orcid.startswith("HTTPS://ORCID.ORG/"):
        orcid = orcid[len("HTTPS://ORCID.ORG/"):]
    if not name or len(name) > 200:
        raise BadCurator("Add your name (up to 200 characters).")
    if orcid and not orcid_ok(orcid):
        raise BadCurator("The ORCID should look like 0000-0002-1825-0097, with a valid last digit.")
    if curator_id and not CURATOR_ID.match(curator_id):
        raise BadCurator("The DisProt curator id is letters, digits, dots, dashes or underscores.")
    return {"name": name, "orcid": orcid, "curator_id": curator_id}


def save(data: dict) -> dict:
    """Writes curator.json atomically and returns what was saved."""
    clean_data = clean(data)
    target = path()
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="curator.", suffix=".tmp", dir=target.parent)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(clean_data, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, target)
    return clean_data

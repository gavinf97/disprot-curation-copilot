"""Downloads a public DisProt release and its term lists from disprot.org/api (GET only).

Anyone can build the public snapshot this way, without the lab VPN. Benchmarks use only public
data, so that every published number can be reproduced from this download.

Usage::

    python -m disprot_curation.snapshot.public_api                    # current release
    python -m disprot_curation.snapshot.public_api --release 2025_12  # an earlier one
    python -m disprot_curation.snapshot.build public --raw data/snapshot/raw/public-<release>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

from disprot_curation import config

API = "https://disprot.org/api"


def _get(url: str, params: dict | None = None, timeout: int = 300) -> requests.Response:
    for attempt in range(4):
        try:
            r = requests.get(url, params=params, timeout=timeout, headers={"User-Agent": config.USER_AGENT})
            if r.status_code == 200:
                return r
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(5 * (attempt + 1))
                continue
            r.raise_for_status()
        except requests.RequestException:
            if attempt == 3:
                raise
            time.sleep(5 * (attempt + 1))
    raise RuntimeError(f"GET {url} failed")


def download_entries(release: str, out: Path) -> dict:
    """All entries of a release, obsolete and ambiguous regions included (flags are kept)."""
    params = {"release": release, "show_ambiguous": "true", "show_obsolete": "true",
              "format": "json", "page": 0, "page_size": 5000}
    entries: list[dict] = []
    expected = None
    while True:
        data = _get(f"{API}/search", params).json()
        batch = data.get("data") or []
        expected = data.get("size", expected)
        entries.extend(batch)
        if not batch or (expected is not None and len(entries) >= expected):
            break
        params["page"] += 1
    with open(out, "w", encoding="utf-8") as fh:
        for entry in entries:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return {"entries": len(entries), "reported_size": expected}


def download_terms(ontology: str, out: Path) -> int:
    """The term list DisProt offers curators (api/v2/ontologies/terms), all pages."""
    terms: list[dict] = []
    page = 1
    while True:
        data = _get(f"{API}/v2/ontologies/terms", {"termOntology": ontology, "page": page, "limit": 100}, 60).json()
        items = data.get("data") if isinstance(data, dict) else data
        items = items or []
        terms.extend(items)
        total = data.get("total") if isinstance(data, dict) else None
        if not items or (total is not None and len(terms) >= total) or len(items) < 100:
            break
        page += 1
        time.sleep(0.3)
    with open(out, "w", encoding="utf-8") as fh:
        for t in terms:
            fh.write(json.dumps(t, ensure_ascii=False) + "\n")
    return len(terms)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(release: str, out_dir: Path) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    report: dict = {"release": release, "source": API, "downloaded_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    report["entries"] = download_entries(release, out_dir / "entries.json")
    report["entries_sha256"] = sha256(out_dir / "entries.json")
    for ontology in ("IDPO", "ECO"):
        try:
            report[f"terms_{ontology}"] = download_terms(ontology, out_dir / f"terms_{ontology}.json")
        except Exception as exc:  # noqa: BLE001 - term lists are optional; the build adds used terms
            report[f"terms_{ontology}_error"] = str(exc)[:300]
    (out_dir / "manifest.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Download a public DisProt release from disprot.org/api.")
    parser.add_argument("--release", default="current", help="current, or a release such as 2026_06")
    parser.add_argument("--out", type=Path, help="Default: data/snapshot/raw/public-<release>")
    args = parser.parse_args(argv)
    out = args.out or config.snapshot_dir() / "raw" / f"public-{args.release}"
    print(json.dumps(run(args.release, out), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

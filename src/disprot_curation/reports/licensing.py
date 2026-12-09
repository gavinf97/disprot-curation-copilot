"""How the papers behind DisProt can be read and mined: open access, free to read, or subscription.

For every PMID cited by a non-obsolete region in the public DisProt release, Europe PMC says
whether the paper is in its open-access subset (full-text XML that may be text-mined), free to
read in Europe PMC or PubMed Central without an open licence, free at another site, or only
behind a subscription. The result is grouped by journal, publisher (from the DOI prefix) and
year, and weighted by the number of DisProt annotations each paper supports.

    python -m disprot_curation.reports.licensing            # writes docs/reports/literature-access.json
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import requests

from disprot_curation import config
from disprot_curation.snapshot.reader import Snapshot

EPMC_POST = "https://www.ebi.ac.uk/europepmc/webservices/rest/searchPOST"
OUT = config.REPO_ROOT / "docs" / "reports" / "literature-access.json"
TIERS = {
    "oa_fulltext": "Open access, full text in Europe PMC (may be text-mined)",
    "free_in_pmc": "Free to read in Europe PMC or PMC, no open licence",
    "free_elsewhere": "Free to read at the publisher or another site",
    "subscription": "Subscription only",
    "not_found": "Not found in Europe PMC",
}
# DOI prefix -> publisher, for the prefixes that matter most for text-mining agreements.
PUBLISHERS = {
    "10.1016": "Elsevier", "10.1006": "Elsevier", "10.1053": "Elsevier", "10.1074": "Elsevier (ASBMB journals)",
    "10.1007": "Springer Nature", "10.1038": "Springer Nature", "10.1186": "Springer Nature (BMC)",
    "10.1002": "Wiley", "10.1111": "Wiley", "10.1110": "Wiley (FEBS)", "10.15252": "EMBO Press",
    "10.1021": "American Chemical Society", "10.1093": "Oxford University Press", "10.1371": "PLOS",
    "10.1073": "PNAS", "10.1126": "Science (AAAS)", "10.1080": "Taylor & Francis", "10.3390": "MDPI",
    "10.7554": "eLife", "10.1101": "Cold Spring Harbor (incl. bioRxiv)", "10.1042": "Portland Press",
    "10.1107": "IUCr", "10.1039": "Royal Society of Chemistry", "10.1083": "Rockefeller University Press",
    "10.1128": "American Society for Microbiology", "10.1529": "Biophysical Society (Cell Press)",
    "10.1146": "Annual Reviews", "10.3389": "Frontiers", "10.1091": "American Society for Cell Biology",
    "10.1261": "RNA Society (CSHL Press)", "10.1155": "Hindawi (Wiley)", "10.1099": "Microbiology Society",
    "10.1158": "AACR", "10.4049": "American Association of Immunologists", "10.1182": "American Society of Hematology",
    "10.1210": "Endocrine Society", "10.1242": "Company of Biologists", "10.1134": "Pleiades (Springer)",
    "10.1515": "De Gruyter", "10.1089": "Mary Ann Liebert", "10.1104": "American Society of Plant Biologists",
    "10.1105": "American Society of Plant Biologists", "10.1093/nar": "Oxford University Press",
}


def publisher(doi: str | None) -> str:
    if not doi:
        return "unknown (no DOI)"
    prefix = doi.split("/")[0].lower()
    return PUBLISHERS.get(prefix, "other")


def tier(record: dict | None) -> str:
    if not record:
        return "not_found"
    if record.get("isOpenAccess") == "Y" and record.get("inEPMC") == "Y":
        return "oa_fulltext"
    if record.get("inEPMC") == "Y" or record.get("inPMC") == "Y":
        return "free_in_pmc"
    urls = (record.get("fullTextUrlList") or {}).get("fullTextUrl") or []
    if any(u.get("availabilityCode") in ("OA", "F") for u in urls):
        return "free_elsewhere"
    return "subscription"


def year_band(year: int | None) -> str:
    if not year:
        return "unknown"
    if year < 2000:
        return "before 2000"
    if year < 2010:
        return "2000-2009"
    if year < 2015:
        return "2010-2014"
    if year < 2020:
        return "2015-2019"
    return "2020 on"


def fetch_records(pmids: list[str], batch: int = 100) -> dict[str, dict]:
    """Europe PMC core records for PMIDs, cached in data/cache/epmc_licensing/."""
    cache_dir = config.data_dir() / "cache" / "epmc_licensing"
    cache_dir.mkdir(parents=True, exist_ok=True)
    out: dict[str, dict] = {}
    todo = []
    for p in pmids:
        f = cache_dir / f"{p}.json"
        if f.exists():
            out[p] = json.loads(f.read_text())
        else:
            todo.append(p)
    for i in range(0, len(todo), batch):
        chunk = todo[i:i + batch]
        query = "(" + " OR ".join(f"EXT_ID:{p}" for p in chunk) + ") AND SRC:MED"
        for attempt in range(4):
            try:
                r = requests.post(EPMC_POST, data={"query": query, "resultType": "core", "format": "json",
                                                   "pageSize": 1000}, headers={"User-Agent": config.USER_AGENT}, timeout=120)
                r.raise_for_status()
                break
            except requests.RequestException:
                if attempt == 3:
                    raise
                time.sleep(5 * (attempt + 1))
        found = {x.get("pmid"): x for x in r.json().get("resultList", {}).get("result", [])}
        for p in chunk:
            record = found.get(p, {})
            keep = {k: record.get(k) for k in ("pmid", "pmcid", "doi", "pubYear", "isOpenAccess", "inEPMC", "inPMC",
                                               "hasPDF", "license", "journalInfo", "fullTextUrlList", "pubTypeList")}
            (cache_dir / f"{p}.json").write_text(json.dumps(keep if record else {}))
            out[p] = keep if record else {}
        time.sleep(0.3)
    return out


def analyse(snapshot: Snapshot) -> dict:
    rows = snapshot.conn.execute(
        "SELECT reference_id, count(*) FROM regions WHERE obsolete = 0 AND reference_source = 'pmid' "
        "AND reference_id GLOB '[0-9]*' GROUP BY reference_id").fetchall()
    weights = {str(r[0]): r[1] for r in rows}
    records = fetch_records(sorted(weights))
    by_tier, by_tier_regions = Counter(), Counter()
    by_year = defaultdict(Counter)
    by_journal = defaultdict(Counter)
    by_publisher = defaultdict(Counter)
    licences = Counter()
    reviews = Counter()
    for pmid, n in weights.items():
        rec = records.get(pmid) or {}
        t = tier(rec)
        by_tier[t] += 1
        by_tier_regions[t] += n
        year = int(rec["pubYear"]) if str(rec.get("pubYear", "")).isdigit() else None
        by_year[year_band(year)][t] += 1
        journal = ((rec.get("journalInfo") or {}).get("journal") or {}).get("title") or "unknown"
        by_journal[journal][t] += 1
        by_publisher[publisher(rec.get("doi"))][t] += 1
        if t == "oa_fulltext":
            licences[(rec.get("license") or "not stated").lower()] += 1
        types = [x.lower() for x in ((rec.get("pubTypeList") or {}).get("pubType") or [])]
        if any("review" in x for x in types):
            reviews[t] += 1
    meta = snapshot.meta()
    papers, regions = len(weights), sum(weights.values())
    return {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "source": {"snapshot": meta.get("kind"), "release": (meta.get("download_manifest") or {}).get("release"),
                   "downloaded_at": (meta.get("download_manifest") or {}).get("downloaded_at"),
                   "europepmc": "REST searchPOST, resultType=core"},
        "tiers": TIERS,
        "papers": papers,
        "regions": regions,
        "by_tier": {t: {"papers": by_tier[t], "share_papers": round(by_tier[t] / papers, 4),
                        "regions": by_tier_regions[t], "share_regions": round(by_tier_regions[t] / regions, 4)}
                    for t in TIERS},
        "by_year": {band: dict(c) for band, c in sorted(by_year.items())},
        "by_publisher": {p: dict(c) for p, c in sorted(by_publisher.items(), key=lambda kv: -sum(kv[1].values()))},
        "top_journals": {j: dict(c) for j, c in sorted(by_journal.items(), key=lambda kv: -sum(kv[1].values()))[:30]},
        "oa_licences": dict(licences.most_common()),
        "reviews_by_tier": dict(reviews),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args(argv)
    result = analyse(Snapshot.open("public"))
    args.out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    print(json.dumps({"papers": result["papers"], "by_tier": result["by_tier"]}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Cross-reference DisTriage's weekly lists with the public DisProt release. Public data only.

    python -m disprot_curation.intake.xref [--offline] [--out docs/reports/distriage-crossref.md]

Reads every published week (cached under data/cache/distriage/), the public DisProt snapshot
(data/snapshot/public.sqlite) and, for DisProt PMIDs that may fall in the covered period, Europe
PMC's dateOfCreation (close to PubMed's entry date, which is how DisTriage assigns weeks).
Writes a plain-English markdown report with the numbers.
"""

from __future__ import annotations

import argparse
import statistics
import sys
from collections import Counter
from datetime import date
from pathlib import Path

from disprot_curation import config
from disprot_curation.intake.distriage import Week, fetch_week, list_weeks, missing_weeks, week_dates
from disprot_curation.intake.http import PoliteSession

RANK_BUCKETS = (10, 50, 100, 250, 500, 1000)
KS = (10, 20, 50, 100)
# PMIDs are issued in order. The smallest PMID in any list is about 40.8 million, so a DisProt PMID
# below this bound entered PubMed before the first list and is not looked up.
CANDIDATE_MIN_PMID = 40_000_000


def default_report_path() -> Path:
    return config.REPO_ROOT / "docs" / "reports" / "distriage-crossref.md"


# ── numbers ───────────────────────────────────────────────────────────────────────────────────


def score_summary(scores: list[float]) -> dict:
    s = sorted(x for x in scores if x is not None)
    if not s:
        return {"n": 0}
    qs = statistics.quantiles(s, n=20, method="inclusive") if len(s) > 1 else [s[0]] * 19
    return {"n": len(s), "p10": qs[1], "p25": qs[4], "median": statistics.median(s), "p75": qs[14],
            "p90": qs[17], "max": s[-1], "share_ge_0_5": sum(x >= 0.5 for x in s) / len(s),
            "share_ge_0_9": sum(x >= 0.9 for x in s) / len(s)}


def listing_index(weeks: list[Week]) -> dict[str, dict]:
    """{pmid: its listing}. DisTriage lists each PMID once (checked), but keep the best if not."""
    out: dict[str, dict] = {}
    for week in weeks:
        for doc in week.docs:
            entry = {"week": week.week, "rank": doc["rank"], "score": doc["score"], "score_valid": week.score_valid,
                     "year": doc.get("year"), "title": doc.get("title") or "", "n_in_week": len(week.docs),
                     "has_abstract": bool(doc.get("abstract"))}
            held = out.get(doc["pmid"])
            if held is None or (entry["score_valid"], -entry["rank"]) > (held["score_valid"], -held["rank"]):
                out[doc["pmid"]] = entry
    return out


def bucket(rank: int) -> str:
    for k in RANK_BUCKETS:
        if rank <= k:
            return f"top {k}"
    return f"below {RANK_BUCKETS[-1]}"


def weak_label_stats(weeks: list[Week], disprot_pmids: set[str], ks=KS) -> dict:
    """DisTriage's ranking against a weak label (DisProt already cites the paper), valid weeks only.

    Weak: a paper DisProt does not cite may still be curatable (DisProt is incomplete and its
    public release lags), so these are lower bounds on precision and say nothing about recall.
    """
    valid = [w for w in weeks if w.score_valid]
    per_week = []
    for w in valid:
        hits = [d["rank"] for d in w.docs if d["pmid"] in disprot_pmids]
        per_week.append({"week": w.week, "n": len(w.docs), "weak_positives": len(hits), "ranks": sorted(hits)})
    hits_at = {k: sum(sum(1 for r in pw["ranks"] if r <= k) for pw in per_week) for k in ks}
    n_hits = sum(pw["weak_positives"] for pw in per_week)
    weeks_with_hits = [pw for pw in per_week if pw["weak_positives"]]
    return {
        "n_valid_weeks": len(valid),
        "n_listings": sum(pw["n"] for pw in per_week),
        "weak_positives": n_hits,
        "weeks_with_weak_positives": len(weeks_with_hits),
        "weak_positives_in_top_k": hits_at,
        "share_of_weak_positives_in_top_k": {k: (hits_at[k] / n_hits if n_hits else None) for k in ks},
        "mean_precision_at_k": {k: (statistics.mean(sum(1 for r in pw["ranks"] if r <= k) / k for pw in per_week)
                                    if per_week else None) for k in ks},
        "per_week": per_week,
    }


def never_listed(disprot_pmids: set[str], index: dict[str, dict], published: list[str], period: tuple[date, date],
                 session: PoliteSession | None, offline: bool) -> dict:
    """DisProt PMIDs that entered PubMed inside the covered period but are in no list (approximate)."""
    from disprot_curation.intake.epmc import fetch_pmids

    candidates = sorted((p for p in disprot_pmids if int(p) >= CANDIDATE_MIN_PMID), key=int)
    if offline:
        from disprot_curation.intake.epmc import _read_cache

        records = {p: (c[1] if c else None) for p, c in ((p, _read_cache(p)) for p in candidates)}
    else:
        records = fetch_pmids(candidates, session=session)
    starts = {week_dates(w)[0]: w for w in published}
    rows, outside, not_found = [], [], []
    for pmid in candidates:
        rec = records.get(pmid)
        if rec is None:
            not_found.append(pmid)
            continue
        created = rec.get("date_of_creation")
        day = date.fromisoformat(created[:10]) if created else None
        if day is None or not (period[0] <= day <= period[1]):
            outside.append(pmid)
            continue
        monday = date.fromordinal(day.toordinal() - day.weekday())
        row = {"pmid": pmid, "entered": day.isoformat(), "first_published": rec.get("first_publication_date"),
               "year": rec.get("year"), "title": rec.get("title") or "", "listed": pmid in index,
               "week_has_list": monday in starts, "week": starts.get(monday) or f"{monday.isoformat()} (no list)"}
        if pmid in index:
            row.update({"rank": index[pmid]["rank"], "score": index[pmid]["score"],
                        "score_valid": index[pmid]["score_valid"]})
        rows.append(row)
    return {"n_candidates": len(candidates), "in_period": rows, "outside_period": outside, "not_found": not_found}


# ── report ────────────────────────────────────────────────────────────────────────────────────


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{100 * x:.1f}%"


def _f(x: float | None, nd: int = 3) -> str:
    return "n/a" if x is None else f"{x:.{nd}f}"


def build(offline: bool = False) -> tuple[str, dict]:
    """Computes every number and renders the report. Returns (markdown, numbers)."""
    from disprot_curation.snapshot.reader import Snapshot

    session = None if offline else PoliteSession()
    published = list_weeks(session, offline=offline)
    weeks = [fetch_week(w, session, offline=offline) for w in published]
    gaps = missing_weeks(published)
    period = (week_dates(published[0])[0], week_dates(published[-1])[1])
    index = listing_index(weeks)
    n_listings = sum(len(w.docs) for w in weeks)
    relisted = n_listings - len(index)

    snap = Snapshot.open("public")
    meta = snap.meta()
    disprot = snap.pmids()
    disprot_any = snap.pmids(include_obsolete=True)
    latest_release = snap.conn.execute("SELECT MAX(released) FROM regions").fetchone()[0]

    valid = [w for w in weeks if w.score_valid]
    invalid = [w for w in weeks if not w.score_valid]
    noted = [w for w in weeks if w.validity.get("notes")]
    valid_scores = score_summary([d["score"] for w in valid for d in w.docs])
    invalid_scores = score_summary([d["score"] for w in invalid for d in w.docs])
    no_abstract = sum(1 for w in weeks for d in w.docs if not d.get("abstract"))
    no_abstract_top100 = sum(1 for w in valid for d in w.docs if d["rank"] <= 100 and not d.get("abstract"))

    in_disprot = sorted(({"pmid": p, **index[p]} for p in index if p in disprot),
                        key=lambda r: (r["week"], r["rank"]))
    obsolete_only = sorted(p for p in index if p in disprot_any and p not in disprot)
    buckets = Counter(bucket(r["rank"]) for r in in_disprot if r["score_valid"])
    weak = weak_label_stats(weeks, disprot)
    missed = never_listed(disprot, index, published, period, session, offline)
    in_period = missed["in_period"]
    not_listed = [r for r in in_period if not r["listed"]]

    numbers = {
        "generated": date.today().isoformat(), "weeks_published": len(published), "first_week": published[0],
        "last_week": published[-1], "missing_weeks": gaps, "listings": n_listings, "distinct_pmids": len(index),
        "relisted": relisted, "valid_weeks": len(valid), "invalid_weeks": [w.week for w in invalid],
        "valid_scores": valid_scores, "invalid_scores": invalid_scores, "no_abstract": no_abstract,
        "disprot_release": latest_release, "disprot_pmids": len(disprot), "in_disprot": len(in_disprot),
        "in_disprot_valid": sum(1 for r in in_disprot if r["score_valid"]), "rank_buckets": dict(buckets),
        "weak": weak, "never_listed": missed,
    }

    lines = []
    add = lines.append
    add("# DisTriage weekly lists and the public DisProt release")
    add("")
    add(f"Generated {numbers['generated']} by `python -m disprot_curation.intake.xref` from public data only: the "
        "DisTriage weekly lists at https://triage.sibils.org/distriage_results/week/, the public DisProt "
        f"release (snapshot of disprot.org/api built {str(meta.get('built_at', ''))[:10]}, latest region release "
        f"`{latest_release}`) and Europe PMC. For the DisProt curation team and the DisTriage group (SIBiLS).")
    add("")
    add("## In short")
    add("")
    add(f"- DisTriage has published **{len(published)} weekly lists**, from {published[0]} to {published[-1]}. "
        f"Each holds the top ~1,000 new MEDLINE records of a week, ranked by score. {len(gaps)} weeks in that "
        f"span have no list (weeks starting {', '.join(gaps) or 'none'}).")
    add(f"- The lists hold **{n_listings:,} listings of {len(index):,} distinct PMIDs**: no PMID appears in two "
        f"weeks{'' if relisted == 0 else f' (except {relisted})'}. Every listing's PubMed entry date falls inside "
        "its week, so a week means \"entered PubMed that week\".")
    add(f"- **{len(invalid)} weeks have unusable scores**: {', '.join(w.week for w in invalid)}. No score in them "
        "is above 0.5, the symptom the DisTriage README describes for 3 Aug to 26 Oct 2026, when a generic "
        "sentiment model ran instead of DisTriage. Their order is not DisTriage's either.")
    if noted:
        add(f"- {len(noted)} weeks are marked valid although their dates touch that period, because their scores "
            "go up to 0.998: " + "; ".join(f"{w.week} ({w.validity['notes'][0]})" for w in noted) + ".")
    add(f"- About half of every list has no abstract ({no_abstract:,} of {n_listings:,} listings, "
        f"{_pct(no_abstract / n_listings)}), mostly near the bottom of the ranking; only {no_abstract_top100} of the "
        f"top-100 listings of valid weeks lack one.")
    add(f"- **{len(in_disprot)} listed PMIDs are already cited by the public DisProt release** "
        f"({numbers['in_disprot_valid']} of them in weeks with valid scores). The public release is `{latest_release}`, "
        "so papers that entered PubMed in the last months cannot be in it yet: this is a floor, not a recall "
        "estimate.")
    add(f"- Of the {missed['n_candidates']} public DisProt PMIDs above {CANDIDATE_MIN_PMID:,}, **{len(in_period)} "
        f"entered PubMed inside the covered period** (by Europe PMC's dateOfCreation, approximate) and "
        f"**{len(not_listed)} of those never {'appears' if len(not_listed) == 1 else 'appear'} in a list**.")
    add("")

    add("## Scores")
    add("")
    add("| Weeks | Listings | p10 | p25 | median | p75 | p90 | max | share >= 0.5 | share >= 0.9 |")
    add("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for name, s in (("valid", valid_scores), ("invalid (capped)", invalid_scores)):
        if s.get("n"):
            add(f"| {name} ({len(valid) if name == 'valid' else len(invalid)}) | {s['n']:,} | {_f(s['p10'])} | "
                f"{_f(s['p25'])} | {_f(s['median'])} | {_f(s['p75'])} | {_f(s['p90'])} | {_f(s['max'])} | "
                f"{_pct(s['share_ge_0_5'])} | {_pct(s['share_ge_0_9'])} |")
    add("")
    late = [w for w in valid if week_dates(w.week)[0] >= date(2026, 11, 9)]
    early = [w for w in valid if week_dates(w.week)[0] < date(2026, 8, 3)]
    if late and early:
        med_late = statistics.median(statistics.median(d["score"] for d in w.docs) for w in late)
        med_early = statistics.median(statistics.median(d["score"] for d in w.docs) for w in early)
        add(f"The typical weekly median score was {med_early:.2f} before August 2026 and {med_late:.2f} in the "
            f"{len(late)} weeks from 2026-11-09, so scores are not comparable across that change; ranks within a "
            "week are. A single value, 0.4232, recurs in most valid weeks and is given almost only to records "
            "without an abstract.")
        add("")

    add("## Listed papers that DisProt already cites")
    add("")
    add("Rank 1 is the top of its week. Weeks with invalid scores are marked; their ranks are not DisTriage's.")
    add("")
    if in_disprot:
        add("| PMID | Week | Rank | Score | Valid | Year | Title |")
        add("|---|---|---:|---:|---|---:|---|")
        for r in in_disprot:
            add(f"| {r['pmid']} | {r['week']} | {r['rank']} of {r['n_in_week']} | {_f(r['score'])} | "
                f"{'yes' if r['score_valid'] else 'no'} | {r['year'] or ''} | {r['title'][:90]} |")
        add("")
        within = [f"{sum(1 for r in in_disprot if r['score_valid'] and r['rank'] <= k)} within the top {k}"
                  for k in RANK_BUCKETS]
        add(f"Of the {numbers['in_disprot_valid']} in valid weeks: " + ", ".join(within) + ".")
    else:
        add("None.")
    if obsolete_only:
        add("")
        add(f"Cited only by obsolete DisProt regions: {', '.join(obsolete_only)}.")
    add("")

    add("## DisProt papers from the covered period that are in no list (approximate)")
    add("")
    add(f"Public DisProt PMIDs from {CANDIDATE_MIN_PMID:,} up were looked up in Europe PMC; lower PMIDs entered "
        f"PubMed before the first list. A paper counts as in the period when its Europe PMC dateOfCreation is "
        f"between {period[0]} and {period[1]}. That date usually equals PubMed's entry date but can differ by a "
        "day or more, so the week shown is an estimate.")
    add("")
    if in_period:
        add("| PMID | Entered (EPMC) | Week | Listed | First published | Title |")
        add("|---|---|---|---|---|---|")
        for r in in_period:
            listed = (f"yes, rank {r['rank']}" + ("" if r.get("score_valid") else " (invalid week)")) if r["listed"] \
                else ("no" if r["week_has_list"] else "no (week has no list)")
            add(f"| {r['pmid']} | {r['entered']} | {r['week']} | {listed} | {r['first_published'] or ''} | "
                f"{r['title'][:80]} |")
        add("")
    add("A DisProt paper can be missing from the lists because it ranked below the week's top ~1,000, because "
        "DisTriage did not score it (no text), or because its week has no list; public data cannot tell the first "
        "two apart. " + (f"Not found in Europe PMC: {', '.join(missed['not_found'])}"
                         + (" (45864841 is above the highest PMID issued so far, about 43.1 million, so it may be a "
                            "typo in DisProt)." if "45864841" in missed["not_found"] else ".")
                         if missed["not_found"] else ""))
    add("")

    add("## Weak-label view of the ranking (valid weeks)")
    add("")
    add("Treating \"DisProt already cites it\" as a positive label is weak evidence: DisProt is incomplete and its "
        "public release lags, so a paper it does not cite may still be curatable. The numbers below are floors on "
        "precision and say nothing about recall.")
    add("")
    add(f"- {weak['n_valid_weeks']} valid weeks, {weak['n_listings']:,} listings, {weak['weak_positives']} weak "
        f"positives in {weak['weeks_with_weak_positives']} weeks.")
    add("- Weak positives within the top k of their week: " + ", ".join(
        f"top {k}: {weak['weak_positives_in_top_k'][k]} ({_pct(weak['share_of_weak_positives_in_top_k'][k])})"
        for k in KS) + ".")
    add("- Mean precision@k over valid weeks (weak): " + ", ".join(
        f"P@{k} = {_f(weak['mean_precision_at_k'][k], 4)}" for k in KS) + ".")
    add("")
    add("## How this was made")
    add("")
    add("- Week files are cached under `data/cache/distriage/weeks/` (slimmed: annotations dropped). Score validity "
        "is decided in `src/disprot_curation/intake/distriage.py` (`week_validity`), from the scores themselves; "
        "the file's Last-Modified date is kept as a note.")
    add("- DisProt membership uses the public snapshot only (non-obsolete regions with a PMID reference).")
    add("- Regenerate: `python -m disprot_curation.intake.xref` (add `--offline` to use only cached files).")
    add("")
    return "\n".join(lines), numbers


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Cross-reference DisTriage weekly lists with public DisProt.")
    parser.add_argument("--offline", action="store_true", help="use only cached files")
    parser.add_argument("--out", type=Path, default=None, help="report path (default docs/reports/distriage-crossref.md)")
    args = parser.parse_args(argv)
    text, numbers = build(offline=args.offline)
    out = args.out or default_report_path()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(f"Wrote {out}: {numbers['weeks_published']} weeks, {numbers['distinct_pmids']:,} PMIDs, "
          f"{numbers['in_disprot']} already in DisProt, {len(numbers['never_listed']['in_period'])} DisProt PMIDs in "
          "the period.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""The review-existing benchmark, from public data: corrections DisProt curators really made.

    python -m disprot_curation.audit.history build                    # both sets + manifest
    python -m disprot_curation.audit.history pmids --set obsoleted    # the papers to run the agent on
    python -m disprot_curation.audit.history score --run RUN [--set corrections|obsoleted]

Two sets, both written to benchmarks/splits/ from public releases only:

1. audit_corrections.csv: the difference between an older public release (default
   data/snapshot/public-2025_12.sqlite) and the current one. Regions are followed inside each
   DisProt entry: by region_id (ids are reused in places, so among regions sharing an id, the same
   reference and the best overlap win), then, for regions still unpaired, by the same reference
   and DisProt group with the best Jaccard overlap. For each region public in the old release:

   | kind | change | detail | targetable |
   |---|---|---|---|
   | boundary | start or end | sequence_changed if the entry's UniProt sequence changed | not if sequence_changed (a remapping) |
   | term | term (legacy ids normalised first) | | yes |
   | evidence | ECO code | family_changed or same_family | only family_changed |
   | statement | statement texts | added, removed or edited | only added |
   | reference | cited reference | | no |
   | obsolete | made obsolete, or gone | the reason category (below), automatic, entry_obsolete, entry_removed, removed | curator reasons except duplicate, and removed |
   | added | a new region citing a PMID that already had public regions | | yes |

2. audit_obsoleted.csv: every region the current public release keeps as obsolete with a
   curator's reason (automatic obsoletions, e.g. "Region too short", are left out). These are
   earlier corrections; the release diff alone is small (one release apart). The reason text is
   sorted into a category by keywords (REASON_RULES): boundary, evidence, term, protein,
   duplicate, unsupported.

"Targetable" marks changes review-existing mode is meant to anticipate. `score` runs (or reads)
suggestions made from the state BEFORE the correction (set 1: the old release's regions; set 2:
the current regions with the curator-obsoleted ones restored) for the benchmark papers (targetable
events, open-access full text) and reports, per kind of correction:

* recall_expected_kind: the share that got a suggestion of the expected kind (expected_kinds);
* recall_questioned: the share whose region the agent questioned at all (a QUESTIONING kind, or
  the expected kind);
* confirmed_by_agent: corrected regions the agent called correct.

and over the papers' regions that curators did not change:

* noise_rate: the share of QUESTIONING suggestions that fall on such regions (an upper bound:
  some may be real errors nobody has corrected yet);
* unchanged_flag_rate: the share of such regions that got at least one.

COMPLETENESS kinds (missing statement, cross-reference or region) say something is absent rather
than wrong; they are counted apart and are not noise.
"""

from __future__ import annotations

import argparse
import copy
import csv
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from disprot_curation import config
from disprot_curation.audit import compare
from disprot_curation.bench import europepmc, terms
from disprot_curation.bench.match import Region, jaccard, overlap, span_jaccard

COLUMNS = ["pmid", "acc", "disprot_id", "region_id", "old_region_sha256", "kind", "detail", "targetable",
           "start", "end", "before", "after", "open_access", "pmcid"]
SETS = {"corrections": "audit_corrections.csv", "obsoleted": "audit_obsoleted.csv"}
MANIFEST_FILE = "audit_manifest.json"
ADDED_JACCARD = 0.5
TEXT_LIMIT = 300

# Curator obsoletion reasons: regular expressions on the lower-cased text, first match wins.
# "[auto]" reasons are sequence-update obsoletions filed under a curator's name: not corrections.
REASON_RULES = (
    ("automatic", (r"^\[auto\]",)),
    ("duplicate", (r"duplicat", r"redundant")),
    ("protein", (r"uniprot", r"strain", r"isoform", r"species", r"(another|different) protein", r"ortholog")),
    ("boundary", (r"boundar", r"exceed", r"too long", r"shorter", r"longer")),
    ("evidence", (r"method", r"evidence code", r"\beco\b")),
    ("term", (r"(?<![-\w])term\b",)),  # not "C-term"
)
CURATOR_CATEGORIES = ("boundary", "evidence", "term", "protein", "duplicate", "unsupported")
QUESTIONING = ("boundary", "term", "evidence", "possible_error")   # the region may be wrong
COMPLETENESS = ("missing_statement", "missing_xref", "missing_region")  # something is absent


def splits_dir() -> Path:
    return config.REPO_ROOT / "benchmarks" / "splits"


def reason_category(text: str) -> str:
    """Category of a curator's obsoletion reason (REASON_RULES), 'unsupported' if none matches."""
    t = " ".join((text or "").lower().split())
    for category, patterns in REASON_RULES:
        if any(re.search(p, t) for p in patterns):
            return category
    return "unsupported"


def expected_kinds(kind: str, detail: str) -> set[str]:
    """Suggestion kinds that anticipate a change of this kind and detail."""
    if kind == "obsolete":
        return {"boundary": {"boundary"}, "evidence": {"evidence"}, "term": {"term", "possible_error"}}.get(
            detail, {"possible_error"})
    return {"boundary": {"boundary"}, "term": {"term", "possible_error"}, "evidence": {"evidence"},
            "statement": {"missing_statement"}, "added": {"missing_region"}}.get(kind, set())


def is_targetable(kind: str, detail: str) -> bool:
    if kind == "boundary":
        return detail != "sequence_changed"
    if kind == "evidence":
        return detail == "family_changed"
    if kind == "statement":
        return detail == "added"
    if kind == "obsolete":
        return (detail in CURATOR_CATEGORIES and detail != "duplicate") or detail == "removed"
    return kind in ("term", "added")


# ── reading a release ─────────────────────────────────────────────────────────────────────────

def _region_dict(row) -> dict:
    out = dict(row)
    for key in ("statement_json", "cross_refs_json", "confidence_json"):
        out[key.removesuffix("_json")] = json.loads(out.pop(key) or "[]")
    out["raw"] = json.loads(out.pop("raw_json") or "{}")
    return out


def load_release(snap) -> dict[str, dict]:
    """disprot_id -> {acc, obsolete, sequence, regions: [region dicts, obsolete ones included]}."""
    entries = {}
    for p in snap.conn.execute("SELECT disprot_id, acc, obsolete, sequence FROM proteins"):
        entries[p["disprot_id"]] = {"acc": p["acc"], "obsolete": bool(p["obsolete"]), "sequence": p["sequence"],
                                    "regions": []}
    for row in snap.conn.execute("SELECT * FROM regions ORDER BY disprot_id, region_key"):
        if row["disprot_id"] in entries:
            entries[row["disprot_id"]]["regions"].append(_region_dict(row))
    return entries


def _ref(r: dict) -> tuple:
    return (r.get("reference_source") or "", str(r.get("reference_id") or ""))


def _geom(r: dict) -> Region:
    return compare.human_region(r)


def obsolete_reason(r: dict) -> tuple[str, str]:
    """(category, reason text) of an obsolete region: a REASON_RULES category or 'automatic'."""
    o = (r.get("raw") or {}).get("obsolete")
    if isinstance(o, dict):
        text = _cut(o.get("text") or "", 120)
        if (o.get("type") or "").lower() == "automatic":
            return "automatic", text
        return reason_category(text), text
    return "unsupported", ""


# ── pairing two releases ──────────────────────────────────────────────────────────────────────

def pair_regions(old: list[dict], new: list[dict]) -> tuple[list[tuple[dict, dict]], list[dict], list[dict]]:
    """Pairs one entry's regions across releases: (pairs, unpaired old, unpaired new)."""
    pairs: list[tuple[int, int]] = []
    used_old: set[int] = set()
    used_new: set[int] = set()

    def greedy(candidates):
        for _, i, j in sorted(candidates):
            if i not in used_old and j not in used_new:
                used_old.add(i)
                used_new.add(j)
                pairs.append((i, j))

    by_id = defaultdict(list)
    for j, n in enumerate(new):
        by_id[n.get("region_id")].append(j)
    greedy([((_ref(o) != _ref(new[j]), -jaccard(_geom(o), _geom(new[j]))), i, j)
            for i, o in enumerate(old) for j in by_id.get(o.get("region_id"), [])])
    cands = []
    for i, o in enumerate(old):
        if i in used_old:
            continue
        go = _geom(o)
        for j, n in enumerate(new):
            gn = _geom(n)
            if j in used_new or _ref(o) != _ref(n) or go.group != gn.group or go.acc != gn.acc:
                continue
            jac = jaccard(go, gn)
            if jac > 0:
                cands.append(((-jac,), i, j))
    greedy(cands)
    return ([(old[i], new[j]) for i, j in pairs], [o for i, o in enumerate(old) if i not in used_old],
            [n for j, n in enumerate(new) if j not in used_new])


# ── describing changes ────────────────────────────────────────────────────────────────────────

def _cut(text: str, limit: int = TEXT_LIMIT) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _statements(r: dict) -> list[str]:
    return sorted(" ".join((s.get("text") or "").split()) for s in r.get("statement") or []
                  if isinstance(s, dict) and (s.get("text") or "").strip())


def _describe(r: dict) -> str:
    return f"{r['start']}-{r['end']} {r.get('term_id') or ''} {r.get('ec_id') or ''}".strip()


def region_changes(old: dict, new: dict, sequence_changed: bool, vocab: terms.Vocab) -> list[dict]:
    """Changes between two versions of a region that was public in the old release."""
    if new.get("obsolete"):
        category, reason = obsolete_reason(new)
        return [{"kind": "obsolete", "detail": category, "before": _describe(old), "after": reason or "obsolete"}]
    out = []
    if (old["start"], old["end"]) != (new["start"], new["end"]):
        out.append({"kind": "boundary", "detail": "sequence_changed" if sequence_changed else "",
                    "before": f"{old['start']}-{old['end']}", "after": f"{new['start']}-{new['end']}"})
    if terms.normalise_term(old.get("term_id")) != terms.normalise_term(new.get("term_id")):
        out.append({"kind": "term", "detail": "", "before": f"{old.get('term_id')} {old.get('term_name') or ''}".strip(),
                    "after": f"{new.get('term_id')} {new.get('term_name') or ''}".strip()})
    if terms.normalise_eco(old.get("ec_id")) != terms.normalise_eco(new.get("ec_id")):
        same = vocab.same_family(old.get("ec_id"), new.get("ec_id"))
        out.append({"kind": "evidence", "detail": "same_family" if same else "family_changed",
                    "before": f"{old.get('ec_id')} {old.get('ec_name') or ''}".strip(),
                    "after": f"{new.get('ec_id')} {new.get('ec_name') or ''}".strip()})
    before, after = _statements(old), _statements(new)
    if before != after:
        detail = "added" if not before else "removed" if not after else "edited"
        out.append({"kind": "statement", "detail": detail, "before": _cut(" | ".join(before)),
                    "after": _cut(" | ".join(after))})
    if _ref(old) != _ref(new):
        out.append({"kind": "reference", "detail": "", "before": ":".join(_ref(old)), "after": ":".join(_ref(new))})
    return out


def _row(r: dict, kind: str, detail: str, before: str, after: str, new_region: bool = False) -> dict:
    ref = str(r.get("reference_id") or "").strip()
    return {
        "pmid": ref if r.get("reference_source") == "pmid" and ref.isdigit() else "",
        "acc": r.get("acc"), "disprot_id": r.get("disprot_id"), "region_id": r.get("region_id"),
        "old_region_sha256": "" if new_region else compare.region_sha256(r.get("raw") or {}),
        "kind": kind, "detail": detail, "targetable": int(is_targetable(kind, detail)),
        "start": r.get("start"), "end": r.get("end"), "before": before, "after": after,
    }


def corrections(old_entries: dict[str, dict], new_entries: dict[str, dict], vocab: terms.Vocab) -> list[dict]:
    """Set 1: every change to a region public in the old release, plus regions added to its papers."""
    rows = []
    old_pmids = {str(r.get("reference_id")) for e in old_entries.values() if not e["obsolete"]
                 for r in e["regions"] if not r.get("obsolete") and r.get("reference_source") == "pmid"}
    for dp, old in sorted(old_entries.items()):
        if old["obsolete"]:
            continue
        public_old = [r for r in old["regions"] if not r.get("obsolete")]
        new = new_entries.get(dp)
        if new is None or new["obsolete"]:
            detail = "entry_removed" if new is None else "entry_obsolete"
            rows += [_row(r, "obsolete", detail, _describe(r), detail.replace("_", " ")) for r in public_old]
            continue
        seq_changed = bool(old["sequence"] and new["sequence"] and old["sequence"] != new["sequence"])
        pairs, gone, fresh = pair_regions(public_old, new["regions"])
        for o, n in pairs:
            rows += [_row(o, **change) for change in region_changes(o, n, seq_changed, vocab)]
        rows += [_row(o, "obsolete", "removed", _describe(o), "removed from the release") for o in gone]
        for n in fresh:
            if not n.get("obsolete") and n.get("reference_source") == "pmid" and str(n.get("reference_id")) in old_pmids:
                rows.append(_row(n, "added", "", "", _describe(n), new_region=True))
    return [r for r in rows if r["pmid"]]


def obsoleted(entries: dict[str, dict]) -> list[dict]:
    """Set 2: regions kept as obsolete with a curator's reason, in entries that are not obsolete."""
    rows = []
    for dp, entry in sorted(entries.items()):
        if entry["obsolete"]:
            continue
        for r in entry["regions"]:
            if not r.get("obsolete") or r.get("reference_source") != "pmid":
                continue
            category, reason = obsolete_reason(r)
            if category != "automatic":
                rows.append(_row(r, "obsolete", category, _describe(r), reason))
    return [r for r in rows if r["pmid"]]


def restored_regions(snap, pmid: str, live: set[str] | None = None) -> list[dict]:
    """Set 2's 'before' state of a paper: current regions plus curator-obsoleted ones made active
    again, in entries that are not obsolete."""
    out = []
    for r in compare.paper_regions(snap, pmid, live, include_obsolete=True):
        if r.get("obsolete"):
            if obsolete_reason(r)[0] == "automatic":
                continue
            r = copy.deepcopy(r) | {"obsolete": 0}
        out.append(r)
    return out


# ── building ──────────────────────────────────────────────────────────────────────────────────

def _snapshot_info(snap) -> dict:
    meta = snap.meta()
    download = meta.get("download_manifest") or {}
    return {"release": download.get("release"),
            "latest_region_release": snap.conn.execute("SELECT MAX(released) FROM regions").fetchone()[0],
            "downloaded_at": download.get("downloaded_at"), "entries_sha256": download.get("entries_sha256"),
            "built_at": meta.get("built_at")}


def _finish(rows: list[dict], metas: dict) -> list[dict]:
    for r in rows:
        meta = metas.get(r["pmid"])
        r["open_access"] = int(europepmc.is_open_full_text(meta))
        r["pmcid"] = (meta or {}).get("pmcid") or ""
    return sorted(rows, key=lambda r: (int(r["pmid"]), r["acc"] or "", r["region_id"] or "", r["kind"], r["detail"]))


def _write(path: Path, rows: list[dict]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def _set_summary(path: Path, rows: list[dict]) -> dict:
    population = benchmark_pmids([{k: str(v) for k, v in r.items()} for r in rows])
    return {
        "file": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "events": len(rows), "papers_with_events": len({r["pmid"] for r in rows}),
        "by_kind_detail": dict(sorted(Counter(f"{r['kind']}/{r['detail'] or '-'}" for r in rows).items())),
        "targetable_by_kind": dict(Counter(r["kind"] for r in rows if r["targetable"])),
        "benchmark_papers": len(population),
        "benchmark_events_by_kind_detail": dict(sorted(Counter(
            f"{r['kind']}/{r['detail'] or '-'}" for r in rows if r["targetable"] and r["open_access"] == 1).items())),
    }


def build(old_path: Path, new_path: Path | None = None, out_dir: Path | None = None, force: bool = False,
          vocab: terms.Vocab | None = None) -> dict:
    """Writes both sets and the manifest from two public snapshots."""
    from disprot_curation.snapshot.reader import Snapshot

    out_dir = Path(out_dir or splits_dir())
    if (out_dir / MANIFEST_FILE).is_file() and not force:
        raise SystemExit(f"{out_dir / MANIFEST_FILE} exists: the audit benchmark is frozen. Use --force to rebuild.")
    vocab = vocab or terms.Vocab()
    old_snap = Snapshot.open("public", path=old_path)
    new_snap = Snapshot.open("public", path=new_path) if new_path else Snapshot.open("public")
    if old_snap.kind != "public" or new_snap.kind != "public":
        raise SystemExit("The audit benchmark is built from public releases only.")
    new_entries = load_release(new_snap)
    sets = {"corrections": corrections(load_release(old_snap), new_entries, vocab), "obsoleted": obsoleted(new_entries)}
    metas = europepmc.lookup({r["pmid"] for rows in sets.values() for r in rows}, progress=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "benchmark": "disprot-curation/review-existing",
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "old_snapshot": _snapshot_info(old_snap),
        "new_snapshot": _snapshot_info(new_snap),
        "benchmark_papers_rule": ("PMIDs with at least one targetable event and open-access full text in Europe PMC, "
                                  "except the development papers (bench.splits.DEVELOPMENT_PMIDS)"),
        "europepmc": {"rule": europepmc.OPEN_FULL_TEXT_RULE, "queried": europepmc.query_dates(metas.values())},
        "reason_rules": {c: list(w) for c, w in REASON_RULES} | {"unsupported": "anything else"},
        "sets": {},
    }
    for name, rows in sets.items():
        rows = _finish(rows, metas)
        _write(out_dir / SETS[name], rows)
        manifest["sets"][name] = _set_summary(out_dir / SETS[name], rows)
    (out_dir / MANIFEST_FILE).write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return manifest


# ── scoring ───────────────────────────────────────────────────────────────────────────────────

def read_events(name: str = "corrections", path: Path | None = None) -> list[dict]:
    with open(path or splits_dir() / SETS[name], newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def benchmark_pmids(rows: list[dict]) -> list[str]:
    """Papers to run and score: a targetable event, open-access text, and not a paper the skill was
    developed on (bench.splits.DEVELOPMENT_PMIDS)."""
    from disprot_curation.bench.splits import DEVELOPMENT_PMIDS

    return sorted({r["pmid"] for r in rows if str(r["targetable"]) == "1" and str(r["open_access"]) == "1"
                   and r["pmid"] not in DEVELOPMENT_PMIDS}, key=int)


def score(rows: list[dict], suggestions: list[dict], before_regions: dict[str, list[dict]],
          pmids: list[str] | None = None) -> dict:
    """Share of targetable corrections anticipated, and noise on regions that were not corrected.

    rows: events (CSV rows); suggestions: made from the state before the corrections;
    before_regions: that state's human regions per PMID (to know which regions did not change).
    See the module docstring for each number.
    """
    pmids = set(benchmark_pmids(rows) if pmids is None else pmids)
    events = [r for r in rows if r["pmid"] in pmids]
    by_pmid = defaultdict(list)
    for s in suggestions:
        if str(s.get("pmid")) in pmids:
            by_pmid[str(s["pmid"])].append(s)

    def on_region(e: dict) -> list[dict]:
        out = []
        for s in by_pmid.get(e["pmid"], []):
            t = s.get("target") or {}
            if t.get("region_id") != e["region_id"]:
                continue
            if t.get("region_sha256") and e["old_region_sha256"] and t["region_sha256"] != e["old_region_sha256"]:
                continue
            out.append(s)
        return out

    per: dict[str, Counter] = defaultdict(Counter)
    for e in events:
        if str(e["targetable"]) != "1":
            continue
        label = f"{e['kind']}/{e['detail']}" if e["kind"] == "obsolete" else e["kind"]
        c = per[label]
        c["events"] += 1
        if e["kind"] == "added":
            spans = [(s["proposed"].get("start"), s["proposed"].get("end")) for s in by_pmid.get(e["pmid"], [])
                     if s["kind"] == "missing_region" and (s.get("target") or {}).get("acc") == e["acc"] and s.get("proposed")]
            a, b = int(e["start"]), int(e["end"])
            c["expected_kind"] += any(span_jaccard(a, b, int(x), int(y)) >= ADDED_JACCARD for x, y in spans if x and y)
            c["questioned"] += any(overlap(a, b, int(x), int(y)) > 0 for x, y in spans if x and y)
            continue
        kinds = {s["kind"] for s in on_region(e)}
        expected = expected_kinds(e["kind"], e["detail"])
        c["expected_kind"] += bool(kinds & expected)
        c["questioned"] += bool(kinds & (set(QUESTIONING) | expected))
        c["confirmed"] += "confirm" in kinds

    changed = {(e["pmid"], e["region_id"], e["old_region_sha256"]) for e in events if e["kind"] != "added"}
    regions_unchanged = {(p, r.get("region_id"), compare.region_sha256(r.get("raw") or {}))
                         for p in pmids for r in before_regions.get(p, [])} - changed
    noise, noise_severity, flagged, completeness = Counter(), Counter(), set(), Counter()
    region_flags = 0
    for p in pmids:
        for s in by_pmid.get(p, []):
            t = s.get("target") or {}
            if s["kind"] in COMPLETENESS:
                completeness[s["kind"]] += 1
            if s["kind"] not in QUESTIONING or not t.get("region_id"):
                continue
            region_flags += 1
            key = (p, t["region_id"], t.get("region_sha256"))
            if key in regions_unchanged:
                noise[s["kind"]] += 1
                noise_severity[s["severity"]] += 1
                flagged.add(key)

    def rate(a, b):
        return round(a / b, 4) if b else None

    total = sum(c["events"] for c in per.values())
    return {
        "papers": len(pmids),
        "targetable_events": total,
        "recall_expected_kind": rate(sum(c["expected_kind"] for c in per.values()), total),
        "recall_questioned": rate(sum(c["questioned"] for c in per.values()), total),
        "by_kind": {k: {"events": c["events"], "expected_kind": c["expected_kind"], "questioned": c["questioned"],
                        "recall_expected_kind": rate(c["expected_kind"], c["events"]),
                        "recall_questioned": rate(c["questioned"], c["events"]),
                        "confirmed_by_agent": c["confirmed"]} for k, c in sorted(per.items())},
        "region_flags": region_flags,
        "noise_suggestions": sum(noise.values()),
        "noise_rate": rate(sum(noise.values()), region_flags),
        "noise_by_kind": dict(noise),
        "noise_by_severity": dict(noise_severity),
        "unchanged_regions": len(regions_unchanged),
        "unchanged_regions_flagged": len(flagged),
        "unchanged_flag_rate": rate(len(flagged), len(regions_unchanged)),
        "completeness_suggestions": dict(sorted(completeness.items())),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Review-existing benchmark from corrections in public DisProt releases.")
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build", help="Write benchmarks/splits/audit_*.csv and audit_manifest.json.")
    b.add_argument("--old", type=Path, default=config.snapshot_dir() / "public-2025_12.sqlite")
    b.add_argument("--new", type=Path, default=None, help="Default: the current public snapshot")
    b.add_argument("--force", action="store_true")
    b.add_argument("--out", type=Path, default=None)
    p = sub.add_parser("pmids", help="Print the set's benchmark PMIDs (targetable, open access), one per line.")
    p.add_argument("--set", choices=list(SETS), default="corrections")
    s = sub.add_parser("score", help="Score review-existing suggestions against one set.")
    s.add_argument("--run", required=True)
    s.add_argument("--set", choices=list(SETS), default="corrections")
    s.add_argument("--old", type=Path, default=config.snapshot_dir() / "public-2025_12.sqlite",
                   help="The older release (set 'corrections')")
    s.add_argument("--suggestions", type=Path, help="Suggestions already made from the 'before' state")
    s.add_argument("--out", type=Path, help="Default: benchmarks/results/audit_<set>_<run>.json")
    args = parser.parse_args(argv)
    if args.command == "build":
        manifest = build(args.old, args.new, args.out, force=args.force)
        print(json.dumps(manifest["sets"], indent=2))
        return 0
    if args.command == "pmids":
        print("\n".join(benchmark_pmids(read_events(args.set))))
        return 0

    from disprot_curation.bench import runs
    from disprot_curation.snapshot.reader import Snapshot

    rows = read_events(args.set)
    pmids = benchmark_pmids(rows)
    if args.set == "corrections":
        before = Snapshot.open("public", path=args.old)
        live = compare.live_entries(before)
        human_for = lambda p: compare.paper_regions(before, p, live)  # noqa: E731
    else:
        current = Snapshot.open("public")
        live = compare.live_entries(current)
        human_for = lambda p: restored_regions(current, p, live)  # noqa: E731
    in_run = set(runs.list_papers(args.run))
    missing = [p for p in pmids if p not in in_run]
    if args.suggestions:
        suggestions = [json.loads(x) for x in args.suggestions.read_text(encoding="utf-8").splitlines() if x.strip()]
    else:
        suggestions = compare.compare_run(args.run, pmids=[p for p in pmids if p in in_run], human_for=human_for)
    result = score(rows, suggestions, {p: human_for(p) for p in pmids}, pmids) | {
        "set": args.set, "run_id": args.run, "missing_papers": missing,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    out = args.out or config.REPO_ROOT / "benchmarks" / "results" / f"audit_{args.set}_{args.run}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=1))
    print(f"Wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

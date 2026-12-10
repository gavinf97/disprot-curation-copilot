"""Benchmark LLM triage against DisTriage on DisTriage's own held-out test split.

    python -m disprot_curation.triage.benchmark build-split      # free: GitHub + Europe PMC
    python -m disprot_curation.triage.benchmark baseline         # free: DisTriage-only numbers
    python -m disprot_curation.triage.benchmark run --model deepseek-v4-flash --estimate
    python -m disprot_curation.triage.benchmark run --model deepseek-v4-flash --max-usd 3 --confirm
    python -m disprot_curation.triage.benchmark report           # re-render the markdown

What is compared, on exactly the same items:
- DisTriage at its own threshold (score >= 0.5) and as a ranking (average precision, P@k);
- the LLM's label mapped to binary: lenient positive = curatable_experimental or
  structure_only_missing_residues; strict positive = curatable_experimental only. Undeterminable
  counts as negative; parse errors are left out and counted;
- McNemar's paired test of each LLM mapping against DisTriage at 0.5;
- the LLM as a second layer: keep DisTriage's order, drop what the LLM calls not_relevant or
  prediction_only (strict: also structure_only_missing_residues), and see what precision@k gains
  and what recall is given up.
Every number is given for all items, positives vs curated hard negatives, positives vs random
far-negatives, and the post-2025 subset (pubYear >= 2025, which models are less likely to have read).
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path

from disprot_curation import config
from disprot_curation.triage import metrics as m
from disprot_curation.triage.gold import load_split, manifest_path, split_path
from disprot_curation.triage.prompts import CLASSES, POSITIVE, POSITIVE_STRICT, PROMPT_VERSION, load_criteria

KS = (10, 20, 50, 100)
THRESHOLD = 0.5
CONTEXTS = {
    "all": ("All test items", lambda r: True),
    "hard": ("Positives vs curated hard negatives", lambda r: r["label"] in ("positive", "negative")),
    "far": ("Positives vs random far-negatives", lambda r: r["label"] in ("positive", "far_negative")),
    "post2025": ("Published 2025 or later", lambda r: (r.get("pub_year") or 0) >= 2025),
}
DROP = {
    "lenient": ("not_relevant", "prediction_only"),
    "strict": ("not_relevant", "prediction_only", "structure_only_missing_residues"),
}
MISSING = "missing"


def results_dir() -> Path:
    return config.REPO_ROOT / "benchmarks" / "results"


def report_path() -> Path:
    return config.REPO_ROOT / "docs" / "reports" / "triage-benchmark.md"


def default_events_path() -> Path:
    return config.data_dir() / "triage" / "benchmark_events.jsonl"


def _is_pos(row: dict) -> bool:
    return row["label"] == "positive"


def _clean(value):
    """NaN to None, so the results are valid JSON."""
    if isinstance(value, float) and math.isnan(value):
        return None
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    return value


# ── inputs ────────────────────────────────────────────────────────────────────────────────────


def split_records(rows: list[dict], offline: bool = False) -> list[dict]:
    """The text the LLM reads for each split PMID: title, journal, year, abstract (Europe PMC, cached).

    Only these four fields and the PMID (used as the record key, never sent) are returned.
    """
    from disprot_curation.intake.epmc import _read_cache, fetch_pmids

    pmids = [r["pmid"] for r in rows]
    if offline:
        records = {p: (c[1] if c else None) for p, c in ((p, _read_cache(p)) for p in pmids)}
    else:
        records = fetch_pmids(pmids)
    out = []
    for pmid in pmids:
        rec = records.get(pmid) or {}
        out.append({"pmid": pmid, "title": rec.get("title") or "", "journal": rec.get("journal") or "",
                    "year": rec.get("year"), "abstract": rec.get("abstract") or ""})
    return out


def sample_rows(rows: list[dict], n: int | None, seed: int = m.DEFAULT_SEED) -> list[dict]:
    """A fixed random subset for a cheap trial run (all rows when n is None)."""
    if not n or n >= len(rows):
        return rows
    return random.Random(seed).sample(rows, n)


# ── evaluation ────────────────────────────────────────────────────────────────────────────────


def distriage_block(items: list[dict]) -> dict:
    truth = [_is_pos(r) for r in items]
    ranked = sorted(items, key=lambda r: (-r["distriage_score"], int(r["pmid"])))
    return {
        "threshold": THRESHOLD,
        "at_threshold": m.binary_metrics_with_ci(truth, [r["distriage_score"] >= THRESHOLD for r in items]),
        "average_precision": m.average_precision([r["distriage_score"] for r in items], truth),
        "prevalence": (sum(truth) / len(truth)) if truth else None,
        "precision_at_k": {str(k): m.precision_at_k([_is_pos(r) for r in ranked], k) for k in KS},
    }


def second_layer(items: list[dict], labels: dict[str, str]) -> dict:
    """DisTriage's ranking with the LLM's negatives removed. Items without an answer are kept."""
    ranked = sorted(items, key=lambda r: (-r["distriage_score"], int(r["pmid"])))
    n_pos = sum(1 for r in items if _is_pos(r))
    above = [r for r in ranked if r["distriage_score"] >= THRESHOLD]
    out = {"distriage_alone": {
        "precision_at_k": {str(k): m.precision_at_k([_is_pos(r) for r in ranked], k) for k in KS},
        "at_threshold": _selection(above, n_pos),
    }}
    for variant, drop in DROP.items():
        kept = [r for r in ranked if labels.get(r["pmid"]) not in drop]
        kept_above = [r for r in above if labels.get(r["pmid"]) not in drop]
        alone = _selection(above, n_pos)
        both = _selection(kept_above, n_pos)
        out[variant] = {
            "dropped_labels": list(drop),
            "precision_at_k": {str(k): m.precision_at_k([_is_pos(r) for r in kept], k) for k in KS},
            "at_threshold": both,
            "recall_given_up": (alone["recall"] - both["recall"]) if n_pos else None,
            "removed_above_threshold": {"positives": alone["positives"] - both["positives"],
                                        "negatives": alone["negatives"] - both["negatives"]},
            "positives_removed_anywhere": sum(1 for r in ranked if _is_pos(r) and labels.get(r["pmid"]) in drop),
        }
    return out


def _selection(selected: list[dict], n_pos: int) -> dict:
    pos = sum(1 for r in selected if _is_pos(r))
    return {"n": len(selected), "positives": pos, "negatives": len(selected) - pos,
            "precision": (pos / len(selected)) if selected else None, "recall": (pos / n_pos) if n_pos else None}


def llm_block(items: list[dict], labels: dict[str, str]) -> dict:
    answered = [r for r in items if labels.get(r["pmid"]) in CLASSES]
    truth = [_is_pos(r) for r in answered]
    lenient = [labels[r["pmid"]] in POSITIVE for r in answered]
    strict = [labels[r["pmid"]] in POSITIVE_STRICT for r in answered]
    dis_ok = [(r["distriage_score"] >= THRESHOLD) == _is_pos(r) for r in answered]
    columns = list(CLASSES) + ["parse_error", MISSING]
    confusion = m.confusion_matrix([r["label"] for r in items], [labels.get(r["pmid"], MISSING) for r in items],
                                   ["positive", "negative", "far_negative"], columns)
    return {
        "n_items": len(items),
        "n_answered": len(answered),
        "n_unanswered": len(items) - len(answered),
        "label_counts": dict(Counter(labels.get(r["pmid"], MISSING) for r in items)),
        "confusion": {t: row for t, row in confusion.items() if sum(row.values())},
        "lenient": m.binary_metrics_with_ci(truth, lenient),
        "strict": m.binary_metrics_with_ci(truth, strict),
        "distriage_on_same_items": m.binary_metrics(truth, [r["distriage_score"] >= THRESHOLD for r in answered]),
        "mcnemar_lenient_vs_distriage": m.mcnemar([p == t for p, t in zip(lenient, truth)], dis_ok),
        "mcnemar_strict_vs_distriage": m.mcnemar([p == t for p, t in zip(strict, truth)], dis_ok),
        "second_layer": second_layer(items, labels),
    }


def evaluate(rows: list[dict], labels: dict[str, str] | None = None) -> dict:
    """Every context's DisTriage numbers, and the LLM's when labels ({pmid: class}) are given."""
    out = {}
    for name, (title, keep) in CONTEXTS.items():
        items = [r for r in rows if keep(r)]
        block = {"title": title, "n": len(items), "label_counts": dict(Counter(r["label"] for r in items)),
                 "distriage": distriage_block(items) if items else None}
        if labels is not None and items:
            block["llm"] = llm_block(items, labels)
        out[name] = block
    return out


def weekly_block(model: str | None = None, criteria_sha: str | None = None) -> dict | None:
    """Real-world weak-label check on the cached DisTriage weeks (see intake/xref.py)."""
    from disprot_curation.intake.distriage import fetch_week, list_weeks
    from disprot_curation.intake.xref import weak_label_stats
    from disprot_curation.snapshot.reader import Snapshot

    try:
        weeks = [fetch_week(w, offline=True) for w in list_weeks(offline=True)]
        disprot = Snapshot.open("public").pmids()
    except FileNotFoundError:
        return None
    out = weak_label_stats(weeks, disprot)
    out.pop("per_week", None)
    if model and criteria_sha:
        from disprot_curation.triage.runner import default_events_path as queue_events, latest_results, load_events

        labels = {p: e["classification"] for p, e in latest_results(load_events(queue_events()), model,
                                                                   criteria_sha).items()}
        weak = [d["pmid"] for w in weeks if w.score_valid for d in w.docs if d["pmid"] in disprot]
        out["llm"] = {"weak_positives_triaged": sum(1 for p in weak if p in labels),
                      "weak_positives_dropped": {v: sum(1 for p in weak if labels.get(p) in drop)
                                                 for v, drop in DROP.items()},
                      "listings_triaged": sum(1 for w in weeks for d in w.docs if d["pmid"] in labels)}
    return out


# ── results files ─────────────────────────────────────────────────────────────────────────────


def split_info() -> dict:
    manifest = json.loads(manifest_path().read_text(encoding="utf-8"))
    return {"name": manifest["name"], "csv_sha256": manifest["csv_sha256"],
            "source_commit": manifest["source"]["commit"], "counts": manifest["counts"],
            "distriage_reported_test_metrics": manifest.get("distriage_reported_test_metrics")}


def write_results(result: dict, system: str, day: str | None = None) -> Path:
    """benchmarks/results/triage_<system>_<date>.json; a trial run gets its own name."""
    day = day or date.today().isoformat()
    name = f"triage_{system}_trial_{day}.json" if result.get("trial_subset") else f"triage_{system}_{day}.json"
    path = results_dir() / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(_clean(result), indent=1) + "\n", encoding="utf-8")
    return path


def year_profile(rows: list[dict]) -> dict:
    """Publication years per label: the hard negatives are recent, most positives are not."""
    out = {}
    for label in ("positive", "negative", "far_negative"):
        years = sorted(r["pub_year"] for r in rows if r["label"] == label and r.get("pub_year"))
        if years:
            out[label] = {"min": years[0], "median": years[len(years) // 2], "max": years[-1],
                          "share_2023_or_later": sum(y >= 2023 for y in years) / len(years)}
    return out


def baseline_result(rows: list[dict]) -> dict:
    return {"system": "distriage", "created": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            "split": split_info(), "bootstrap": {"resamples": m.DEFAULT_RESAMPLES, "seed": m.DEFAULT_SEED},
            "years": year_profile(rows), "contexts": evaluate(rows), "weekly_weak_labels": weekly_block()}


def llm_result(rows: list[dict], model: str, events: list[dict], criteria_sha: str, events_file: Path) -> dict:
    from disprot_curation.triage.runner import latest_results

    done = latest_results(events, model, criteria_sha)
    split_pmids = {r["pmid"] for r in rows}
    labels = {p: e["classification"] for p, e in done.items() if p in split_pmids}
    # The latest parse error stays visible as such rather than as missing.
    for e in events:
        if (e.get("model"), e.get("criteria_sha256"), e.get("prompt_version")) == (model, criteria_sha, PROMPT_VERSION) \
                and e.get("classification") == "parse_error" and str(e["pmid"]) in split_pmids \
                and str(e["pmid"]) not in labels:
            labels[str(e["pmid"])] = "parse_error"
    used = [done[p] for p in labels if p in done]
    tokens = {k: sum(int(e.get(k) or 0) for e in used)
              for k in ("prompt_tokens", "completion_tokens", "cache_hit_tokens", "reasoning_tokens")}
    return {
        "system": model, "created": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "split": split_info(), "model": model, "prompt_version": PROMPT_VERSION, "criteria_sha256": criteria_sha,
        "served_models": dict(Counter(e.get("served_model") for e in used)),
        "settings": used[0].get("settings") if used else None,
        # Never an absolute local path: this file is committed.
        "events_file": (str(events_file.resolve().relative_to(config.REPO_ROOT))
                        if events_file.resolve().is_relative_to(config.REPO_ROOT) else events_file.name),
        "n_events_used": len(used), "list_price_usd": round(sum(float(e.get("cost_usd") or 0) for e in used), 6),
        "tokens": tokens, "complete": len([p for p in labels if labels[p] in CLASSES]) == len(rows),
        "bootstrap": {"resamples": m.DEFAULT_RESAMPLES, "seed": m.DEFAULT_SEED},
        "contexts": evaluate(rows, labels),
        "weekly_weak_labels": weekly_block(model, criteria_sha),
        "items": [{"pmid": r["pmid"], "label": r["label"], "distriage_score": r["distriage_score"],
                   "llm_label": labels.get(r["pmid"], MISSING)} for r in rows],
    }


def latest_structure_weekly() -> dict | None:
    """The newest benchmarks/results/structure_weekly_<date>.json (triage/structure.py weekly)."""
    files = sorted(results_dir().glob("structure_weekly_*.json"))
    if not files:
        return None
    return {**json.loads(files[-1].read_text(encoding="utf-8")), "_file": files[-1].name}


def latest_results_files() -> dict[str, dict]:
    """{system: newest results JSON} from benchmarks/results/; a full run always beats a trial."""
    out: dict[str, tuple[tuple, dict]] = {}
    for path in sorted(results_dir().glob("triage_*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        system = data.get("system")
        rank = (not data.get("trial_subset"), data.get("created", ""))
        if system and (system not in out or rank >= out[system][0]):
            out[system] = (rank, {**data, "_file": path.name})
    return {k: v[1] for k, v in out.items()}


# ── markdown ──────────────────────────────────────────────────────────────────────────────────


def _n(x, nd: int = 3) -> str:
    return "n/a" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{x:.{nd}f}"


def _ci(block: dict, name: str) -> str:
    lo, hi = block.get(f"{name}_ci") or (None, None)
    return f"{_n(block.get(name))} ({_n(lo, 2)}-{_n(hi, 2)})"


def _p(x) -> str:
    if x is None:
        return "n/a"
    return "<0.001" if x < 0.001 else f"{x:.3f}"


def _derived(r: dict) -> bool:
    """Systems made in code from saved labels and the structure signal (triage/structure.py).
    Their only positive class is the lenient one, so they get one column."""
    return "structure_signal" in r


def _variants(r: dict) -> tuple[str, ...]:
    return ("lenient",) if _derived(r) else ("lenient", "strict")


def _col(r: dict, v: str) -> str:
    return r["system"] if _derived(r) else f"{r['system']} {v}"


MISSING_RESIDUE_ECO = frozenset({"ECO:0006220", "ECO:0006224", "ECO:0006187", "ECO:0006189", "00130"})
EVIDENCE_KINDS = ("missing residues only", "missing residues and other evidence", "other evidence only",
                  "not in the public release")


def disprot_evidence_kinds(pmids) -> dict[str, str] | None:
    """For each PMID, the kind of evidence the public DisProt release cites it for: only missing
    residues in an X-ray or cryo-EM structure (ECO:0006220, ECO:0006224, their predecessors
    ECO:0006187, ECO:0006189 and the legacy code 00130), those and other methods, or other methods
    only. None without a public snapshot."""
    import sqlite3

    from disprot_curation.snapshot.reader import Snapshot

    try:
        snap = Snapshot.open("public")
        rows = snap.conn.execute("SELECT reference_id, ec_id FROM regions WHERE reference_source = 'pmid' "
                                 "AND obsolete = 0").fetchall()
    except (FileNotFoundError, sqlite3.Error):
        return None
    evidence: dict[str, set] = {}
    for pmid, ec in rows:
        evidence.setdefault(str(pmid), set()).add(ec)
    out = {}
    for pmid in pmids:
        ecs = evidence.get(str(pmid))
        out[pmid] = (EVIDENCE_KINDS[3] if not ecs else EVIDENCE_KINDS[0] if ecs <= MISSING_RESIDUE_ECO
                     else EVIDENCE_KINDS[1] if ecs & MISSING_RESIDUE_ECO else EVIDENCE_KINDS[2])
    return out


def evidence_section(llms: list[dict]) -> list[str]:
    """Which DisProt papers each system keeps (lenient), by the evidence DisProt cites them for."""
    if not llms:
        return []
    positives = [i["pmid"] for i in llms[0]["items"] if i["label"] == "positive"]
    kinds = disprot_evidence_kinds(positives)
    if kinds is None:
        return []
    lines = ["## Which DisProt papers are missed", "",
             "Every positive of the split, grouped by the evidence the public DisProt release cites it for. Each cell "
             "is the number the system keeps (lenient), with the share kept. A paper curated only from residues "
             "missing in a crystal or cryo-EM structure rarely mentions disorder in its abstract, so an "
             "abstract-only reader cannot find it; the structure signal looks for the deposited structure "
             "instead.", ""]
    lines.append("| DisProt evidence for the paper | papers | " + " | ".join(r["system"] for r in llms) + " |")
    lines.append("|---|---:|" + "---:|" * len(llms))
    for kind in EVIDENCE_KINDS:
        members = [p for p in positives if kinds[p] == kind]
        if not members:
            continue
        cells = []
        for r in llms:
            labels = {i["pmid"]: i["llm_label"] for i in r["items"]}
            kept = sum(1 for p in members if labels.get(p) in POSITIVE)
            cells.append(f"{kept} ({kept / len(members):.2f})")
        lines.append(f"| {kind} | {len(members)} | " + " | ".join(cells) + " |")
    lines.append("")
    return lines


def render_report(baseline: dict, llms: list[dict]) -> str:
    split = baseline["split"]
    counts = split["counts"]
    reported = split.get("distriage_reported_test_metrics") or {}
    lines: list[str] = []
    add = lines.append
    add("# Triage benchmark: LLM triage vs DisTriage")
    add("")
    def describe(r: dict) -> str:
        if _derived(r):
            base = f", from the labels of {r['base_results']}" if r.get("base_results") else ""
            return f"`{r['system']}` ({r['_file']}, computed in code{base})"
        return (f"`{r['system']}` ({r['_file']}, {r['n_events_used']} answers, ${r['list_price_usd']:.2f} at list "
                "price" + (f", TRIAL on {r['trial_subset']['n']} random items only" if r.get("trial_subset") else "")
                + ")")

    status = ("LLM columns are **pending**: they are filled by the paid run below." if not llms else
              "Results: " + ", ".join(describe(r) for r in llms) + ".")
    add(f"Generated by `python -m disprot_curation.triage.benchmark report` from `benchmarks/results/`. "
        f"DisTriage baseline: {baseline['_file']}. {status}")
    add("")
    if llms and baseline["contexts"]["all"]["distriage"]:
        add("## Headline (all test items)")
        add("")
        add("| System | precision | recall | F1 | as a second layer after DisTriage: false positives removed | "
            "true positives lost |")
        add("|---|---:|---:|---:|---:|---:|")
        d = baseline["contexts"]["all"]["distriage"]["at_threshold"]
        add(f"| DisTriage (score >= 0.5) | {_n(d['precision'])} | {_n(d['recall'])} | {_n(d['f1'])} | - | - |")
        for r in llms:
            lb = r["contexts"]["all"].get("llm")
            if not lb:
                continue
            for v in _variants(r):
                sl = lb["second_layer"][v]["removed_above_threshold"]
                add(f"| {_col(r, v)} | {_n(lb[v]['precision'])} | {_n(lb[v]['recall'])} | {_n(lb[v]['f1'])} | "
                    f"{sl['negatives']} of {d['fp']} | {sl['positives']} of {d['tp']} |")
        add("")
    add("## What is measured")
    add("")
    add(f"- **Items**: DisTriage's own held-out test split, frozen in `benchmarks/splits/triage_distriage_test.csv` "
        f"(source commit `{split['source_commit'][:12]}`): {counts['total']:,} PMIDs, {counts['positive']} positives "
        f"(DisProt PMIDs), {counts['negative']} curated hard negatives and {counts['far_negative']} far-negatives "
        "drawn at random from MEDLINE.")
    add("- **DisTriage**: PubMedBERT fine-tuned on the training split; positive when score >= 0.5. It read the title "
        f"plus the abstract, or for {counts['by_text_source'].get('PMC', 0)} PMC papers the first 6,000 characters of "
        "full text.")
    add("- **LLM**: reads title, journal, year and abstract only (Europe PMC), with `criteria/TRIAGE_CRITERIA.md`. "
        "Lenient positive = `curatable_experimental` or `structure_only_missing_residues`; strict = "
        "`curatable_experimental`. `undeterminable` counts as negative; parse errors are left out and counted.")
    derived = [r for r in llms if _derived(r)]
    if derived:
        sig = derived[0]["structure_signal"]
        add("- **Structure signal** (computed in code, no model; `triage/structure.py`): does the paper deposit "
            "its own PDB structure (PDBe: entries whose primary citation is the PMID) with a stretch of at least "
            f"{sig['min_length']} residues of a UniProt protein that has no coordinates (SIFTS; tags and linkers "
            "excluded)? The 10-residue minimum is DisProt's rule for structural-state regions; nothing is fitted "
            f"to these labels. {sig['n_with_pdb']} split papers deposit a structure, {sig['n_positive']} have such "
            f"a stretch ({sig['n_errors']} could not be checked). `structure-signal` keeps only those papers; "
            "`<model>+structure` keeps the LLM's label, except that a paper it rejected but which has the signal "
            "becomes `structure_only_missing_residues` (no new model calls). It was added after reading the "
            "errors of the first LLM run on this split, so a fresh split should confirm it.")
        if sig.get("negatives_with_pdb") == 0:
            add("  **Caveat**: none of the split's negatives deposits a structure, so the split cannot show how "
                "often the signal fires on structure papers DisProt would not curate; see the weekly check at "
                "the end.")
    add("- **Uncertainty**: 95% bootstrap intervals (1,000 resamples, fixed seed) in brackets; McNemar's exact "
        "paired test against DisTriage on the same items.")
    add("")
    add("Caveats, read before the numbers:")
    add("")
    add("- The labels mean *in DisProt* (positive) or *not in DisProt*, not *curatable under our criteria*. Random "
        "MEDLINE far-negatives include protein biochemistry papers, some of which may be curatable; an LLM that "
        "calls them `structure_only_missing_residues` is counted wrong here. Disagreements need a curator's look "
        "(per-item labels are in the results JSON).")
    hard_share = counts["positive"] / (counts["positive"] + counts["negative"])
    add(f"- Positives are {counts['positive'] / counts['total']:.0%} of all items and {hard_share:.0%} of the "
        "hard-negative context, against well under 1% of a real weekly list, so precision here says little about "
        "precision in use. The weekly weak-label check below is the real-world complement.")
    years = baseline.get("years") or {}
    if "negative" in years and "positive" in years:
        add(f"- The hard negatives were published {years['negative']['min']}-{years['negative']['max']}, while the "
            f"positives' median year is {years['positive']['median']} ("
            f"{years['positive']['share_2023_or_later']:.0%} from 2023 or later), so recency alone partly separates "
            "them; the LLM is shown the year.")
    add("- Leakage: positives are DisProt papers that LLMs may have read in training. The post-2025 subset is the "
        f"least exposed but has only {counts.get('pub_year_ge_2025', 0)} items.")
    add("")
    hard, far = baseline["contexts"]["hard"]["distriage"], baseline["contexts"]["far"]["distriage"]
    if hard and far:
        h, f = hard["at_threshold"], far["at_threshold"]
        saturated = all(v == 1.0 for d in (hard, far) for v in d["precision_at_k"].values() if v is not None)
        add("What the DisTriage baseline shows: at its threshold it rejects "
            f"{h['tn']} of {h['tn'] + h['fp']} hard negatives (specificity {_ci(h, 'specificity')}) and "
            f"{f['tn']} of {f['tn'] + f['fp']} far-negatives ({_ci(f, 'specificity')}), so the random far-negatives "
            "are not markedly easier at the threshold: several are protein biochemistry papers. Its average "
            f"precision is high in both contexts ({_n(hard['average_precision'], 4)} and "
            f"{_n(far['average_precision'], 4)}) mainly because positives dominate the split"
            + ("; P@k up to 100 is 1.00 in both, so it cannot separate systems here" if saturated else "")
            + f". Only {h['tn'] + h['fp']} hard negatives exist, so specificity intervals are wide.")
        add("")

    for name, ctx in baseline["contexts"].items():
        d = ctx["distriage"]
        if not d:
            continue
        lab = ctx["label_counts"]
        add(f"## {ctx['title']}")
        add("")
        add(f"{ctx['n']} items: " + ", ".join(f"{lab.get(k, 0)} {k.replace('_', '-')}" for k in
                                                ("positive", "negative", "far_negative") if lab.get(k)) + ".")
        add("")
        header = "| Metric | DisTriage (score >= 0.5) |"
        sep = "|---|---|"
        for r in llms:
            header += "".join(f" {_col(r, v)} |" for v in _variants(r))
            sep += "---|" * len(_variants(r))
        if not llms:
            header += " LLM lenient | LLM strict |"
            sep += "---|---|"
        add(header)
        add(sep)
        a = d["at_threshold"]
        for metric in ("precision", "recall", "specificity", "f1", "mcc", "kappa"):
            row = f"| {metric} | {_ci(a, metric)} |"
            for r in llms:
                lb = r["contexts"][name].get("llm")
                row += "".join(f" {_ci(lb[v], metric) if lb else 'n/a'} |" for v in _variants(r))
            if not llms:
                row += " pending | pending |"
            add(row)
        row = f"| TP / FP / FN / TN | {a['tp']} / {a['fp']} / {a['fn']} / {a['tn']} |"
        for r in llms:
            lb = r["contexts"][name].get("llm")
            row += "".join(f" {lb[v]['tp']} / {lb[v]['fp']} / {lb[v]['fn']} / {lb[v]['tn']} |" if lb else " n/a |"
                           for v in _variants(r))
        if not llms:
            row += " pending | pending |"
        add(row)
        add("")
        add(f"DisTriage as a ranking: average precision {_n(d['average_precision'], 4)} (prevalence "
            f"{_n(d['prevalence'], 3)}, the value of a random ranking); " +
            ", ".join(f"P@{k} {_n(v, 2)}" for k, v in d["precision_at_k"].items()) + ".")
        for r in llms:
            lb = r["contexts"][name].get("llm")
            if not lb:
                continue
            ml, ms = lb["mcnemar_lenient_vs_distriage"], lb["mcnemar_strict_vs_distriage"]
            same = lb["distriage_on_same_items"]
            add("")
            add(f"`{r['system']}`: {lb['n_answered']} of {lb['n_items']} answered (DisTriage on those same items: "
                f"F1 {_n(same['f1'])}, recall {_n(same['recall'])}, specificity {_n(same['specificity'])}). "
                f"McNemar vs DisTriage{'' if _derived(r) else ', lenient'}: {ml['only_a_correct']} items only "
                f"{'this system' if _derived(r) else 'the LLM'} got right, {ml['only_b_correct']} only DisTriage, "
                f"p = {_p(ml['p_exact'])}" + ("." if _derived(r) else
                                              f"; strict: {ms['only_a_correct']} vs {ms['only_b_correct']}, "
                                              f"p = {_p(ms['p_exact'])}."))
            add("")
            add("| True label | " + " | ".join(c.replace("_", " ") for c in list(CLASSES) + ["parse_error", MISSING]) + " |")
            add("|---|" + "---:|" * (len(CLASSES) + 2))
            for t, row in lb["confusion"].items():
                add(f"| {t} | " + " | ".join(str(row.get(c, 0)) for c in list(CLASSES) + ["parse_error", MISSING]) + " |")
            sl = lb["second_layer"]
            add("")
            add("Second layer (DisTriage order, LLM negatives removed; unanswered items kept):")
            add("")
            add("| | " + " | ".join(f"P@{k}" for k in KS) + " | precision at 0.5 | recall at 0.5 | recall given up | "
                "removed at 0.5 (pos / neg) |")
            add("|---|" + "---:|" * (len(KS) + 4))
            alone = sl["distriage_alone"]
            add("| DisTriage alone | " + " | ".join(_n(alone["precision_at_k"][str(k)], 2) for k in KS) +
                f" | {_n(alone['at_threshold']['precision'])} | {_n(alone['at_threshold']['recall'])} | - | - |")
            for v in _variants(r):
                s = sl[v]
                add(f"| + {r['system'] if _derived(r) else 'LLM ' + v} | " +
                    " | ".join(_n(s["precision_at_k"][str(k)], 2) for k in KS) +
                    f" | {_n(s['at_threshold']['precision'])} | {_n(s['at_threshold']['recall'])} | "
                    f"{_n(s['recall_given_up'])} | {s['removed_above_threshold']['positives']} / "
                    f"{s['removed_above_threshold']['negatives']} |")
        add("")

    lines.extend(evidence_section(llms))
    add("## DisTriage's reported test metrics, reproduced")
    add("")
    add("From `experiment/model/summary.json` in the DisTriage repository; recomputed here on the frozen split.")
    add("")
    add("| Context | Reported AP | Recomputed AP | Reported F1 | Recomputed F1 |")
    add("|---|---:|---:|---:|---:|")
    for ours, theirs in (("all", "overall"), ("hard", "neg_context"), ("far", "far_neg_context")):
        rep = reported.get(theirs) or {}
        d = baseline["contexts"][ours]["distriage"]
        add(f"| {ours} | {_n(rep.get('AP'), 4)} | {_n(d['average_precision'], 4)} | {_n(rep.get('F1'), 4)} | "
            f"{_n(d['at_threshold']['f1'], 4)} |")
    add("")

    weekly = baseline.get("weekly_weak_labels")
    add("## Real-world check on recent weekly lists (weak labels)")
    add("")
    if weekly:
        add("Weak evidence only: a weekly-list paper counts as positive if the public DisProt release already cites "
            "it. DisProt is incomplete and its public release lags, so these are floors on precision, not recall "
            "(details in `docs/reports/distriage-crossref.md`).")
        add("")
        add(f"- {weekly['n_valid_weeks']} weeks with valid scores, {weekly['n_listings']:,} listings, "
            f"{weekly['weak_positives']} weak positives.")
        add("- Weak positives within the top k of their week: " + ", ".join(
            f"top {k}: {v}" for k, v in weekly["weak_positives_in_top_k"].items()) + ".")
        for r in llms:
            wl = (r.get("weekly_weak_labels") or {}).get("llm")
            if wl:
                add(f"- `{r['system']}` on the queue: {wl['listings_triaged']} weekly listings triaged; of "
                    f"{wl['weak_positives_triaged']} weak positives triaged, dropped by the lenient filter: "
                    f"{wl['weak_positives_dropped']['lenient']}, by the strict filter: "
                    f"{wl['weak_positives_dropped']['strict']}.")
        sw = latest_structure_weekly()
        if sw:
            k10, ktop = sw["by_top_k"].get("10"), sw["by_top_k"].get(str(sw["top"]))
            sp, wp = sw["signal_among_weak_positives"], sw["weak_positives_among_signal"]
            add(f"- Structure signal on the top {sw['top']} of each valid week ({sw['weeks']} weeks, "
                f"{sw['listings']:,} listings; {sw['_file']}): {ktop['with_structure']['share']:.0%} of the "
                f"listings deposit a PDB structure and {ktop['with_signal']['share']:.0%} have a stretch of at "
                f"least 10 unobserved residues" + (f" (top 10: {k10['with_structure']['share']:.0%} and "
                                                   f"{k10['with_signal']['share']:.0%})" if k10 else "") +
                f". Of the {sp['n']} weak positives in these top lists, {sp['k']} have the signal; of the "
                f"{wp['n']} papers with the signal, {wp['k']} are already in DisProt. The rest are papers a "
                "curator should judge: under DisProt's rules a long unobserved stretch is curatable, but "
                "the team may not want structure-only papers first.")
        if not any((r.get("weekly_weak_labels") or {}).get("llm") for r in llms):
            add("- LLM part: pending. Triage the weekly papers in the queue (`python -m disprot_curation.triage.runner`), "
                "then re-run `benchmark report`.")
    else:
        add("No cached weekly lists. Run `python -m disprot_curation.intake.distriage --weeks all` first.")
    add("")
    add("## Reproduce")
    add("")
    add("```")
    add("python -m disprot_curation.triage.benchmark build-split   # free; refuses to replace the frozen split without --force")
    add("python -m disprot_curation.triage.benchmark baseline      # free")
    add("python -m disprot_curation.triage.benchmark run --model deepseek-v4-flash --estimate")
    add("python -m disprot_curation.triage.benchmark run --model deepseek-v4-flash --max-usd 3 --confirm")
    add("python -m disprot_curation.triage.benchmark run --model glm-5.3-flash --max-usd 3 --confirm")
    add("python -m disprot_curation.triage.structure bench           # free; adds the structure-signal columns")
    add("python -m disprot_curation.triage.benchmark report")
    add("```")
    add("")
    return "\n".join(lines)


def write_report() -> Path:
    files = latest_results_files()
    baseline = files.get("distriage")
    if baseline is None:
        raise FileNotFoundError("No DisTriage baseline in benchmarks/results/; run `benchmark baseline` first.")
    llms = [v for k, v in sorted(files.items()) if k != "distriage"]
    path = report_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_report(baseline, llms), encoding="utf-8")
    return path


# ── CLI ───────────────────────────────────────────────────────────────────────────────────────


def main(argv: list[str] | None = None) -> int:
    from disprot_curation.triage import gold
    from disprot_curation.triage.runner import add_paid_run_arguments, execute_paid_run, load_events

    parser = argparse.ArgumentParser(description="LLM triage vs DisTriage on DisTriage's held-out test split.")
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build-split", help="fetch DisTriage's files and freeze the test split (free)")
    b.add_argument("--ref", default=gold.DEFAULT_REF, help="DisTriage-api commit, branch or tag")
    b.add_argument("--force", action="store_true", help="replace an existing frozen split")
    sub.add_parser("baseline", help="DisTriage-only metrics on the frozen split (free)")
    r = sub.add_parser("run", help="triage the split with an LLM (paid), then evaluate")
    add_paid_run_arguments(r)
    r.add_argument("--limit", type=int, default=None, help="a fixed random subset of N items, for a trial")
    r.add_argument("--events", type=Path, default=None, help="events file (default data/triage/benchmark_events.jsonl)")
    r.add_argument("--offline", action="store_true", help="use only cached Europe PMC records")
    sub.add_parser("report", help="re-render docs/reports/triage-benchmark.md from benchmarks/results/")
    args = parser.parse_args(argv)

    if args.command == "build-split":
        if split_path().exists() and not args.force:
            print(f"{split_path()} exists and is frozen; pass --force to rebuild it (results then change meaning).",
                  file=sys.stderr)
            return 2
        manifest = gold.build(ref=args.ref)
        print(json.dumps(manifest["counts"], indent=1))
        print(f"Wrote {split_path()} (sha256 {manifest['csv_sha256'][:12]}...) and its manifest.")
        return 0
    rows = load_split()
    if args.command == "baseline":
        path = write_results(baseline_result(rows), "distriage")
        print(f"Wrote {path} and {write_report()}")
        return 0
    if args.command == "report":
        print(f"Wrote {write_report()}")
        return 0

    events_path = args.events or default_events_path()
    chosen = sample_rows(rows, args.limit)
    records = split_records(chosen, offline=args.offline)
    # With neither title nor abstract there is nothing to read; such items stay unanswered, so an
    # empty prompt cannot add a free true negative to the LLM's column.
    empty = [r["pmid"] for r in records if not r["title"] and not r["abstract"]]
    records = [r for r in records if r["title"] or r["abstract"]]
    n_no_abstract = sum(1 for r in records if not r["abstract"])
    print(f"{len(records)} split items to classify ({n_no_abstract} with a title but no abstract in Europe PMC; "
          "they are sent with '(no abstract available)', as DisTriage also scored every item).")
    if empty:
        print(f"{len(empty)} not sent, no title or abstract in Europe PMC (reported as unanswered): {', '.join(empty)}")
    code = execute_paid_run(args, records, events_path, purpose="benchmark")
    if args.estimate or code not in (0, 3):
        return code
    _, criteria_sha = load_criteria(args.criteria)
    result = llm_result(chosen, args.model, load_events(events_path), criteria_sha, events_path)
    if args.limit:
        result["trial_subset"] = {"n": len(chosen), "seed": m.DEFAULT_SEED}
    path = write_results(result, args.model)
    print(f"Wrote {path} and {write_report()}")
    return code


if __name__ == "__main__":
    sys.exit(main())

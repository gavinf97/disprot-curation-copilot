"""Scores one run against the gold set: paper by paper, then over a split, with bootstrap intervals.

Per paper (score_paper):

* verdict: on a positive paper, correct if the run left at least one draft; on a negative paper,
  correct if it left none. Every line of drafts.jsonl is a prediction, blocked drafts included
  (curators see them in the review app); integrity counts the blocked ones.
* protein: predicted versus gold UniProt accessions, isoform suffix removed.
* residues: per (paper, protein), residues covered by disorder-type structural-state drafts
  (disorder, molten globule, pre-molten globule, random coil) versus the same in gold.
* regions: one-to-one greedy matching at Jaccard >= 0.5 inside the same protein and DisProt
  group (match.py). On matched pairs: boundary errors, term relation (exact, ancestor = the
  prediction is more general, descendant, sibling, unrelated) and evidence agreement (same ECO
  code, same method family, different).
* function: (protein, term) pairs of Disorder function and GO annotations; a pair is found when
  the other side has the same pair with at least one residue in common. "Ancestor credit" also
  accepts a predicted term that is an is_a ancestor of the gold term (not a root term).
* integrity: drafts whose quotes were all found in the paper, drafts with blocking problems,
  coordinate status ok/mapped versus ambiguous/failed.
* novelty: unmatched drafts, by kind: novel_protein, novel_region (gold protein, no gold region
  of the same group overlapping), overlapping (overlaps gold without matching), invalid.
* cost: total_cost_usd, duration_ms and num_turns from run.json.

Over papers: micro averages (sums of counts over papers) unless the name says "macro"; the
residue macro averages are over (paper, protein) units. Every headline metric is a ratio of sums
of per-paper numbers, so the bootstrap only re-sums per-paper vectors.

Intervals: percentile bootstrap over papers (papers resampled with replacement, fixed seed).
Comparisons: paired bootstrap, the same resampled papers for both runs.
"""

from __future__ import annotations

import math
import random
from collections import Counter

from disprot_curation.bench import terms
from disprot_curation.bench.match import Region, comparable, is_disorder_region, match_regions, overlap, residue_sets

SEED = 20261209
N_BOOT = 2000
LEVEL = 0.95
WITHIN = (0, 3, 5)
DECISIONS = ("valid", "invalid", "unsure")
COORD_GOOD = ("ok", "mapped")
COORD_BAD = ("ambiguous", "failed")

# Per-paper numbers that every headline metric is built from.
FIELDS = ("papers", "verdict_ok", "prot_tp", "prot_fp", "prot_fn", "res_tp", "res_fp", "res_fn",
          "unit_f1_sum", "unit_f1_n", "unit_p_sum", "unit_p_n", "unit_r_sum", "unit_r_n",
          "reg_tp", "reg_pred", "reg_gold", "reg_valid",
          "fn_tp_pred", "fn_pred", "fn_tp_gold", "fn_gold", "fna_tp_pred", "fna_tp_gold",
          "cost_sum", "cost_n")

HEADLINE = ("verdict_accuracy", "protein_precision", "protein_recall", "protein_f1",
            "residue_precision", "residue_recall", "residue_f1",
            "residue_precision_macro", "residue_recall_macro", "residue_f1_macro",
            "region_precision", "region_recall", "region_f1", "region_precision_adjudicated",
            "function_precision", "function_recall", "function_f1",
            "function_precision_ancestor", "function_recall_ancestor", "function_f1_ancestor",
            "cost_per_paper_usd")


# ── small helpers ─────────────────────────────────────────────────────────────────────────────

def ratio(num: float, den: float) -> float | None:
    return num / den if den else None


def f1_from_counts(tp: float, fp: float, fn: float) -> float | None:
    return ratio(2 * tp, 2 * tp + fp + fn)


def harmonic(p: float | None, r: float | None) -> float | None:
    """F1 from precision and recall. With nothing predicted (p undefined) recall is 0, and with no
    gold (r undefined) precision is 0, so F1 is 0 then, as 2TP / (2TP + FP + FN) gives; it is
    undefined only when both are."""
    if p is None and r is None:
        return None
    if p is None or r is None:
        return 0.0
    return 0.0 if p + r == 0 else 2 * p * r / (p + r)


def percentile(values, q: float) -> float | None:
    """q-th percentile (0-100) with linear interpolation between order statistics (numpy's default)."""
    v = sorted(values)
    if not v:
        return None
    h = (len(v) - 1) * q / 100
    lo = math.floor(h)
    hi = min(lo + 1, len(v) - 1)
    return v[lo] + (h - lo) * (v[hi] - v[lo])


def normalise_decision(value) -> str | None:
    v = str(value or "").strip().lower()
    return v if v in DECISIONS else None


def _number(value) -> float | None:
    try:
        return None if value is None or value == "" else float(value)
    except (TypeError, ValueError):
        return None


def _ontology_of(term_id: str) -> str:
    prefix = term_id.split(":", 1)[0] if ":" in term_id else ""
    return prefix if prefix in ("IDPO", "GO") else "other"


# ── one paper ─────────────────────────────────────────────────────────────────────────────────

def score_paper(pmid: str, gold: list[Region], preds: list[Region], vocab: terms.Vocab, *,
                negative: bool = False, status: str = "ok", run: dict | None = None,
                decisions: dict[str, str] | None = None) -> dict:
    """Everything measured on one paper, as plain JSON-ready numbers and lists."""
    run = run or {}
    decisions = decisions or {}
    gold = [g for g in gold if g.group is not None and g.valid]

    pred_accs = {p.acc for p in preds if p.acc}
    gold_accs = {g.acc for g in gold}
    protein = {"tp": len(pred_accs & gold_accs), "fp": len(pred_accs - gold_accs), "fn": len(gold_accs - pred_accs)}

    gold_sets, pred_sets = residue_sets(gold, is_disorder_region), residue_sets(preds, is_disorder_region)
    units = []
    for acc in sorted(set(gold_sets) | set(pred_sets)):
        g, p = gold_sets.get(acc, set()), pred_sets.get(acc, set())
        if g or p:
            units.append({"acc": acc, "tp": len(g & p), "fp": len(p - g), "fn": len(g - p)})

    pairs = match_regions(preds, gold, same_family=vocab.same_family)
    matched = {pair.pred_index for pair in pairs}
    pair_rows = [{
        "pred": pair.pred.key, "gold": pair.gold.key, "jaccard": round(pair.jaccard, 4),
        "d_start": pair.pred.start - pair.gold.start, "d_end": pair.pred.end - pair.gold.end,
        "ontology": _ontology_of(pair.gold.term),
        "term": vocab.relation(pair.gold.term_id, pair.pred.term_id),
        "evidence": vocab.evidence_agreement(pair.gold.ec_id, pair.pred.ec_id),
    } for pair in pairs]
    unmatched = []
    for i, p in enumerate(preds):
        if i in matched:
            continue
        if not p.valid or p.group is None:
            novelty = "invalid"
        elif p.acc not in gold_accs:
            novelty = "novel_protein"
        elif any(comparable(p, g) and overlap(p.start, p.end, g.start, g.end) for g in gold):
            novelty = "overlapping"
        else:
            novelty = "novel_region"
        unmatched.append({"key": p.key, "novelty": novelty, "decision": normalise_decision(decisions.get(p.key))})
    matched_gold = {pair.gold_index for pair in pairs}

    return {
        "pmid": str(pmid),
        "negative": bool(negative),
        "status": status,
        "n_drafts": len(preds),
        "agent_verdict": run.get("verdict"),
        "verdict_correct": (len(preds) == 0) if negative else (len(preds) >= 1),
        "protein": protein,
        "residue_units": units,
        "region": {"n_pred": len(preds), "n_gold": len(gold), "tp": len(pairs), "pairs": pair_rows,
                   "unmatched": unmatched, "missed": [g.key for j, g in enumerate(gold) if j not in matched_gold]},
        "function": _function_scores(preds, gold, vocab),
        "integrity": {
            "drafts": len(preds),
            "quotes_verified": sum(1 for p in preds if p.quotes_verified),
            "blocking": sum(1 for p in preds if p.blocking),
            "coord_good": sum(1 for p in preds if p.coord_status in COORD_GOOD),
            "coord_bad": sum(1 for p in preds if p.coord_status in COORD_BAD),
            "coord_unknown": sum(1 for p in preds if p.coord_status not in COORD_GOOD + COORD_BAD),
        },
        "cost": {"usd": _number(run.get("total_cost_usd")), "duration_ms": _number(run.get("duration_ms")),
                 "num_turns": _number(run.get("num_turns"))},
    }


def _function_units(regions: list[Region]) -> dict[tuple[str, str], set[int]]:
    out: dict[tuple[str, str], set[int]] = {}
    for r in regions:
        if r.group == terms.FUNCTION_GROUP and r.valid and r.acc and r.term:
            out.setdefault((r.acc, r.term), set()).update(r.residues())
    return out


def _function_scores(preds: list[Region], gold: list[Region], vocab: terms.Vocab) -> dict:
    pred_units, gold_units = _function_units(preds), _function_units(gold)

    def found(unit, residues, others, general_side: str) -> bool:
        acc, term = unit
        for (o_acc, o_term), o_res in others.items():
            if o_acc != acc or not residues & o_res:
                continue
            general, specific = (term, o_term) if general_side == "self" else (o_term, term)
            if vocab.is_same_or_ancestor(general, specific):
                return True
        return False

    return {
        "n_pred": len(pred_units), "n_gold": len(gold_units),
        "tp_pred": sum(1 for u, res in pred_units.items() if u in gold_units and res & gold_units[u]),
        "tp_gold": sum(1 for u, res in gold_units.items() if u in pred_units and res & pred_units[u]),
        # ancestor credit: the predicted term may be the gold term or one of its ancestors
        "anc_tp_pred": sum(1 for u, res in pred_units.items() if found(u, res, gold_units, "self")),
        "anc_tp_gold": sum(1 for u, res in gold_units.items() if found(u, res, pred_units, "other")),
    }


# ── over papers ───────────────────────────────────────────────────────────────────────────────

def paper_vector(paper: dict) -> tuple:
    """The FIELDS numbers of one scored paper."""
    units = paper["residue_units"]
    unit_p = [u["tp"] / (u["tp"] + u["fp"]) for u in units if u["tp"] + u["fp"]]
    unit_r = [u["tp"] / (u["tp"] + u["fn"]) for u in units if u["tp"] + u["fn"]]
    unit_f1 = [2 * u["tp"] / (2 * u["tp"] + u["fp"] + u["fn"]) for u in units]
    reg, fn, prot = paper["region"], paper["function"], paper["protein"]
    cost = paper["cost"]["usd"]
    values = {
        "papers": 1, "verdict_ok": int(paper["verdict_correct"]),
        "prot_tp": prot["tp"], "prot_fp": prot["fp"], "prot_fn": prot["fn"],
        "res_tp": sum(u["tp"] for u in units), "res_fp": sum(u["fp"] for u in units),
        "res_fn": sum(u["fn"] for u in units),
        "unit_f1_sum": sum(unit_f1), "unit_f1_n": len(unit_f1), "unit_p_sum": sum(unit_p), "unit_p_n": len(unit_p),
        "unit_r_sum": sum(unit_r), "unit_r_n": len(unit_r),
        "reg_tp": reg["tp"], "reg_pred": reg["n_pred"], "reg_gold": reg["n_gold"],
        "reg_valid": sum(1 for u in reg["unmatched"] if u["decision"] == "valid"),
        "fn_tp_pred": fn["tp_pred"], "fn_pred": fn["n_pred"], "fn_tp_gold": fn["tp_gold"], "fn_gold": fn["n_gold"],
        "fna_tp_pred": fn["anc_tp_pred"], "fna_tp_gold": fn["anc_tp_gold"],
        "cost_sum": cost or 0.0, "cost_n": int(cost is not None),
    }
    return tuple(values[f] for f in FIELDS)


def totals(vectors) -> dict[str, float]:
    if not vectors:
        return {f: 0 for f in FIELDS}
    return dict(zip(FIELDS, (sum(col) for col in zip(*vectors))))


def headline_from_totals(t: dict[str, float]) -> dict[str, float | None]:
    fp, fr = ratio(t["fn_tp_pred"], t["fn_pred"]), ratio(t["fn_tp_gold"], t["fn_gold"])
    fap, far = ratio(t["fna_tp_pred"], t["fn_pred"]), ratio(t["fna_tp_gold"], t["fn_gold"])
    return {
        "verdict_accuracy": ratio(t["verdict_ok"], t["papers"]),
        "protein_precision": ratio(t["prot_tp"], t["prot_tp"] + t["prot_fp"]),
        "protein_recall": ratio(t["prot_tp"], t["prot_tp"] + t["prot_fn"]),
        "protein_f1": f1_from_counts(t["prot_tp"], t["prot_fp"], t["prot_fn"]),
        "residue_precision": ratio(t["res_tp"], t["res_tp"] + t["res_fp"]),
        "residue_recall": ratio(t["res_tp"], t["res_tp"] + t["res_fn"]),
        "residue_f1": f1_from_counts(t["res_tp"], t["res_fp"], t["res_fn"]),
        "residue_precision_macro": ratio(t["unit_p_sum"], t["unit_p_n"]),
        "residue_recall_macro": ratio(t["unit_r_sum"], t["unit_r_n"]),
        "residue_f1_macro": ratio(t["unit_f1_sum"], t["unit_f1_n"]),
        "region_precision": ratio(t["reg_tp"], t["reg_pred"]),
        "region_recall": ratio(t["reg_tp"], t["reg_gold"]),
        "region_f1": ratio(2 * t["reg_tp"], t["reg_pred"] + t["reg_gold"]),
        "region_precision_adjudicated": ratio(t["reg_tp"] + t["reg_valid"], t["reg_pred"]),
        "function_precision": fp, "function_recall": fr, "function_f1": harmonic(fp, fr),
        "function_precision_ancestor": fap, "function_recall_ancestor": far,
        "function_f1_ancestor": harmonic(fap, far),
        "cost_per_paper_usd": ratio(t["cost_sum"], t["cost_n"]),
    }


def headline(papers: list[dict]) -> dict[str, float | None]:
    return headline_from_totals(totals([paper_vector(p) for p in papers]))


def bootstrap(papers: list[dict], n_boot: int = N_BOOT, seed: int = SEED, level: float = LEVEL) -> dict:
    """Percentile bootstrap interval of every headline metric, resampling papers."""
    vectors = [paper_vector(p) for p in papers]
    if not vectors:
        return {m: None for m in HEADLINE}
    rng = random.Random(seed)
    n = len(vectors)
    draws: dict[str, list[float]] = {m: [] for m in HEADLINE}
    for _ in range(n_boot):
        sample = [vectors[rng.randrange(n)] for _ in range(n)]
        for m, v in headline_from_totals(totals(sample)).items():
            if v is not None:
                draws[m].append(v)
    lo, hi = (1 - level) / 2 * 100, (1 + level) / 2 * 100
    return {m: ([percentile(d, lo), percentile(d, hi)] if d else None) for m, d in draws.items()}


def paired_bootstrap(papers_a: list[dict], papers_b: list[dict], n_boot: int = N_BOOT, seed: int = SEED,
                     level: float = LEVEL) -> dict:
    """Difference A - B of each headline metric on the same papers, with a paired bootstrap.

    Each resample draws papers with replacement and scores both runs on the same draw. Reports
    the observed difference, its percentile interval, the share of resamples where A is better,
    and an approximate two-sided p-value: 2 x (1 + resampled differences on the smaller side of
    zero) / (resamples + 1). The +1 keeps it from reading 0: with B resamples it cannot resolve
    anything below 2 / (B + 1).
    """
    if [p["pmid"] for p in papers_a] != [p["pmid"] for p in papers_b]:
        raise ValueError("A paired comparison needs the same papers in the same order for both runs.")
    va, vb = [paper_vector(p) for p in papers_a], [paper_vector(p) for p in papers_b]
    observed_a, observed_b = headline_from_totals(totals(va)), headline_from_totals(totals(vb))
    rng = random.Random(seed)
    n = len(va)
    diffs: dict[str, list[float]] = {m: [] for m in HEADLINE}
    for _ in range(n_boot if n else 0):
        idx = [rng.randrange(n) for _ in range(n)]
        ha = headline_from_totals(totals([va[i] for i in idx]))
        hb = headline_from_totals(totals([vb[i] for i in idx]))
        for m in HEADLINE:
            if ha[m] is not None and hb[m] is not None:
                diffs[m].append(ha[m] - hb[m])
    lo, hi = (1 - level) / 2 * 100, (1 + level) / 2 * 100
    out = {}
    for m in HEADLINE:
        d = diffs[m]
        observed = None if observed_a[m] is None or observed_b[m] is None else observed_a[m] - observed_b[m]
        if not d:
            out[m] = {"diff": observed, "ci": None, "a_better_share": None, "p_value": None}
            continue
        below = sum(1 for x in d if x <= 0)
        above = sum(1 for x in d if x >= 0)
        out[m] = {"diff": observed, "ci": [percentile(d, lo), percentile(d, hi)],
                  "a_better_share": sum(1 for x in d if x > 0) / len(d),
                  "p_value": min(1.0, 2 * (1 + min(below, above)) / (len(d) + 1))}
    return out


# ── detailed summary ──────────────────────────────────────────────────────────────────────────

def _share(n: int, d: int) -> float | None:
    return round(n / d, 4) if d else None


def boundary_stats(pairs: list[dict]) -> dict:
    """|Δstart| and |Δend| over matched pairs: median, quartiles, share within 0/3/5 residues."""
    if not pairs:
        return {"pairs": 0}

    def describe(values: list[int]) -> dict:
        q1, med, q3 = percentile(values, 25), percentile(values, 50), percentile(values, 75)
        return {"median": med, "q1": q1, "q3": q3, "iqr": q3 - q1,
                "within": {str(k): _share(sum(1 for v in values if v <= k), len(values)) for k in WITHIN}}

    starts = [abs(p["d_start"]) for p in pairs]
    ends = [abs(p["d_end"]) for p in pairs]
    worst = [max(s, e) for s, e in zip(starts, ends)]
    return {
        "pairs": len(pairs), "start": describe(starts), "end": describe(ends),
        "both_within": {str(k): _share(sum(1 for v in worst if v <= k), len(worst)) for k in WITHIN},
        "mean_signed": {"start": round(sum(p["d_start"] for p in pairs) / len(pairs), 3),
                        "end": round(sum(p["d_end"] for p in pairs) / len(pairs), 3)},
    }


def _distribution(values: list[str], labels: tuple[str, ...]) -> dict:
    c = Counter(values)
    return {"n": len(values), "counts": {k: c.get(k, 0) for k in labels},
            "shares": {k: _share(c.get(k, 0), len(values)) for k in labels}}


def summarize(papers: list[dict]) -> dict:
    """Headline metrics and every breakdown, for one run on a set of papers (no intervals)."""
    t = totals([paper_vector(p) for p in papers])
    pairs = [x for p in papers for x in p["region"]["pairs"]]
    unmatched = [u for p in papers for u in p["region"]["unmatched"]]
    integ = Counter()
    for p in papers:
        integ.update(p["integrity"])
    drafts = integ["drafts"]
    costs = [p["cost"]["usd"] for p in papers if p["cost"]["usd"] is not None]
    durations = [p["cost"]["duration_ms"] for p in papers if p["cost"]["duration_ms"] is not None]
    turns = [p["cost"]["num_turns"] for p in papers if p["cost"]["num_turns"] is not None]
    decisions = Counter(u["decision"] or "undecided" for u in unmatched)
    reg_tp, reg_pred = int(t["reg_tp"]), int(t["reg_pred"])
    return {
        "papers": len(papers),
        "status": dict(Counter(p["status"] for p in papers)),
        "headline": headline_from_totals(t),
        "counts": {k: (round(v, 6) if isinstance(v, float) else v) for k, v in t.items()},
        "agent_verdicts": dict(Counter(str(p["agent_verdict"]) for p in papers)),
        "boundary": boundary_stats(pairs),
        "term_relation": {
            "all": _distribution([x["term"] for x in pairs], terms.RELATIONS),
            "IDPO": _distribution([x["term"] for x in pairs if x["ontology"] == "IDPO"], terms.RELATIONS),
            "GO": _distribution([x["term"] for x in pairs if x["ontology"] == "GO"], terms.RELATIONS),
        },
        "evidence": _distribution([x["evidence"] for x in pairs], ("exact", "family", "different", "missing")),
        "novelty": {"unmatched_share": _share(len(unmatched), reg_pred),
                    **_distribution([u["novelty"] for u in unmatched],
                                    ("novel_protein", "novel_region", "overlapping", "invalid"))},
        "integrity": {"drafts": drafts,
                      "quotes_all_verified": _share(integ["quotes_verified"], drafts),
                      "with_blocking_problems": _share(integ["blocking"], drafts),
                      "coordinates_ok_or_mapped": _share(integ["coord_good"], drafts),
                      "coordinates_ambiguous_or_failed": _share(integ["coord_bad"], drafts),
                      "coordinates_unknown": _share(integ["coord_unknown"], drafts)},
        "cost": {"papers_with_cost": len(costs),
                 "total_usd": round(sum(costs), 4),
                 "mean_usd_per_paper": round(sum(costs) / len(costs), 4) if costs else None,
                 "median_usd_per_paper": percentile(costs, 50),
                 "usd_per_correct_region": round(sum(costs) / reg_tp, 4) if reg_tp and costs else None,
                 "mean_duration_s": round(sum(durations) / len(durations) / 1000, 1) if durations else None,
                 "median_duration_s": round(percentile(durations, 50) / 1000, 1) if durations else None,
                 "mean_turns": round(sum(turns) / len(turns), 1) if turns else None},
        "adjudication": {
            "unmatched": len(unmatched), "valid": decisions["valid"], "invalid": decisions["invalid"],
            "unsure": decisions["unsure"], "undecided": decisions["undecided"],
            "coverage": _share(len(unmatched) - decisions["undecided"], len(unmatched)),
            "precision_raw": ratio(reg_tp, reg_pred),
            "precision_adjudicated": ratio(reg_tp + decisions["valid"], reg_pred),
            "precision_upper_bound": ratio(reg_tp + decisions["valid"] + decisions["unsure"] + decisions["undecided"],
                                           reg_pred),
        },
    }

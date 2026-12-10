"""Classification and ranking metrics for the triage benchmark, in plain Python.

Confusion matrix; precision, recall, F1, MCC, Cohen's kappa; precision@k; average precision
(same definition as scikit-learn, ties included); percentile bootstrap confidence intervals with
a fixed seed; McNemar's paired test (exact binomial, with the continuity-corrected chi-square
alongside). Undefined values (a zero denominator) are NaN, never a silent 0 or 1.
"""

from __future__ import annotations

import math
import random
from collections import Counter
from dataclasses import asdict, dataclass
from typing import Callable, Sequence

NAN = float("nan")
DEFAULT_SEED = 20261209
DEFAULT_RESAMPLES = 1000


def _div(a: float, b: float) -> float:
    return a / b if b else NAN


@dataclass(frozen=True)
class Counts:
    tp: int
    fp: int
    fn: int
    tn: int

    @property
    def n(self) -> int:
        return self.tp + self.fp + self.fn + self.tn


def binary_counts(truth: Sequence[bool], pred: Sequence[bool]) -> Counts:
    if len(truth) != len(pred):
        raise ValueError("truth and pred differ in length")
    tp = sum(1 for t, p in zip(truth, pred) if t and p)
    fp = sum(1 for t, p in zip(truth, pred) if not t and p)
    fn = sum(1 for t, p in zip(truth, pred) if t and not p)
    return Counts(tp, fp, fn, len(truth) - tp - fp - fn)


def precision(c: Counts) -> float:
    return _div(c.tp, c.tp + c.fp)


def recall(c: Counts) -> float:
    return _div(c.tp, c.tp + c.fn)


def specificity(c: Counts) -> float:
    return _div(c.tn, c.tn + c.fp)


def f1(c: Counts) -> float:
    return _div(2 * c.tp, 2 * c.tp + c.fp + c.fn)


def accuracy(c: Counts) -> float:
    return _div(c.tp + c.tn, c.n)


def mcc(c: Counts) -> float:
    denom = math.sqrt((c.tp + c.fp) * (c.tp + c.fn) * (c.tn + c.fp) * (c.tn + c.fn))
    return _div(c.tp * c.tn - c.fp * c.fn, denom)


def cohen_kappa(a: Sequence, b: Sequence) -> float:
    """Agreement beyond chance between two labelings of the same items (any label set)."""
    if len(a) != len(b):
        raise ValueError("a and b differ in length")
    n = len(a)
    if n == 0:
        return NAN
    observed = sum(1 for x, y in zip(a, b) if x == y) / n
    ca, cb = Counter(a), Counter(b)
    expected = sum(ca[k] * cb[k] for k in set(ca) | set(cb)) / (n * n)
    return _div(observed - expected, 1 - expected)


def kappa_from_counts(c: Counts) -> float:
    """Cohen's kappa of a 2x2 table (same value as cohen_kappa on the two binary labelings)."""
    if c.n == 0:
        return NAN
    observed = (c.tp + c.tn) / c.n
    expected = ((c.tp + c.fp) * (c.tp + c.fn) + (c.fn + c.tn) * (c.fp + c.tn)) / (c.n * c.n)
    return _div(observed - expected, 1 - expected)


def metrics_from_counts(c: Counts) -> dict:
    return {
        **asdict(c), "n": c.n, "precision": precision(c), "recall": recall(c), "specificity": specificity(c),
        "f1": f1(c), "mcc": mcc(c), "kappa": kappa_from_counts(c), "accuracy": accuracy(c),
    }


def binary_metrics(truth: Sequence[bool], pred: Sequence[bool]) -> dict:
    return metrics_from_counts(binary_counts(truth, pred))


def confusion_matrix(truth: Sequence[str], pred: Sequence[str], truth_labels: Sequence[str] | None = None,
                     pred_labels: Sequence[str] | None = None) -> dict[str, dict[str, int]]:
    """{true label: {predicted label: count}}; rows and columns in the given order."""
    truth_labels = list(truth_labels or sorted(set(truth)))
    pred_labels = list(pred_labels or sorted(set(pred)))
    table = {t: {p: 0 for p in pred_labels} for t in truth_labels}
    for t, p in zip(truth, pred):
        table.setdefault(t, {q: 0 for q in pred_labels}).setdefault(p, 0)
        table[t][p] += 1
    return table


def precision_at_k(ranked_truth: Sequence[bool], k: int) -> float:
    """Share of true items among the first k; NaN when fewer than k items are ranked."""
    if k <= 0 or len(ranked_truth) < k:
        return NAN
    return sum(1 for t in ranked_truth[:k] if t) / k


def average_precision(scores: Sequence[float], truth: Sequence[bool]) -> float:
    """Sum over score thresholds of (recall gain) x precision, as scikit-learn computes it."""
    n_pos = sum(1 for t in truth if t)
    if n_pos == 0:
        return NAN
    pairs = sorted(zip(scores, truth), key=lambda x: -x[0])
    ap, tp, fp, last_recall, i = 0.0, 0, 0, 0.0, 0
    while i < len(pairs):
        j = i
        while j < len(pairs) and pairs[j][0] == pairs[i][0]:  # one threshold per distinct score
            tp += int(bool(pairs[j][1]))
            fp += int(not pairs[j][1])
            j += 1
        rec = tp / n_pos
        ap += (rec - last_recall) * (tp / (tp + fp))
        last_recall, i = rec, j
    return ap


def bootstrap_ci(n_items: int, statistic: Callable[[list[int]], float], resamples: int = DEFAULT_RESAMPLES,
                 seed: int = DEFAULT_SEED, level: float = 0.95) -> tuple[float, float]:
    """Percentile interval of `statistic(indices)` over resamples of the items, with replacement.

    Resamples where the statistic is undefined (NaN) are dropped; NaN bounds if all are.
    """
    if n_items == 0:
        return NAN, NAN
    rng = random.Random(seed)
    values = []
    for _ in range(resamples):
        idx = [rng.randrange(n_items) for _ in range(n_items)]
        value = statistic(idx)
        if not math.isnan(value):
            values.append(value)
    if not values:
        return NAN, NAN
    values.sort()
    lo_q, hi_q = (1 - level) / 2, 1 - (1 - level) / 2
    return _quantile(values, lo_q), _quantile(values, hi_q)


def _quantile(sorted_values: list[float], q: float) -> float:
    """Linear interpolation between order statistics (numpy's default)."""
    pos = q * (len(sorted_values) - 1)
    lo = math.floor(pos)
    hi = min(lo + 1, len(sorted_values) - 1)
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (pos - lo)


CI_METRICS = ("precision", "recall", "specificity", "f1", "mcc", "kappa")


def binary_metrics_with_ci(truth: Sequence[bool], pred: Sequence[bool], names: Sequence[str] = CI_METRICS,
                           resamples: int = DEFAULT_RESAMPLES, seed: int = DEFAULT_SEED,
                           level: float = 0.95) -> dict:
    """binary_metrics plus `<name>_ci` [low, high] for each named metric, from the same resamples."""
    out = binary_metrics(truth, pred)
    cells = [(bool(t), bool(p)) for t, p in zip(truth, pred)]
    n = len(cells)
    samples: dict[str, list[float]] = {name: [] for name in names}
    if n:
        rng = random.Random(seed)
        for _ in range(resamples):
            tp = fp = fn = 0
            for _ in range(n):
                t, p = cells[rng.randrange(n)]
                if p:
                    tp += t
                    fp += not t
                elif t:
                    fn += 1
            m = metrics_from_counts(Counts(tp, fp, fn, n - tp - fp - fn))
            for name in names:
                if not math.isnan(m[name]):
                    samples[name].append(m[name])
    lo_q, hi_q = (1 - level) / 2, 1 - (1 - level) / 2
    for name in names:
        values = sorted(samples[name])
        out[f"{name}_ci"] = [_quantile(values, lo_q), _quantile(values, hi_q)] if values else [NAN, NAN]
    return out


def mcnemar(a_correct: Sequence[bool], b_correct: Sequence[bool]) -> dict:
    """Paired test of two classifiers on the same items.

    b = items only A got right, c = items only B got right. Exact two-sided binomial p-value
    (b ~ Binomial(b + c, 1/2)); the continuity-corrected chi-square is reported too.
    """
    if len(a_correct) != len(b_correct):
        raise ValueError("a and b differ in length")
    b = sum(1 for x, y in zip(a_correct, b_correct) if x and not y)
    c = sum(1 for x, y in zip(a_correct, b_correct) if y and not x)
    n = b + c
    if n == 0:
        return {"only_a_correct": 0, "only_b_correct": 0, "n_discordant": 0, "p_exact": 1.0, "chi2_cc": 0.0,
                "p_chi2": 1.0}
    tail = sum(math.comb(n, i) for i in range(0, min(b, c) + 1)) / 2 ** n
    chi2 = (abs(b - c) - 1) ** 2 / n
    return {"only_a_correct": b, "only_b_correct": c, "n_discordant": n, "p_exact": min(1.0, 2 * tail),
            "chi2_cc": chi2, "p_chi2": math.erfc(math.sqrt(chi2 / 2))}

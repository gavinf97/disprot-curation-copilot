"""Regions, residue overlap and one-to-one matching of predicted regions to gold regions.

Gold (DisProt) and predicted (agent draft) annotations both become `Region`s: a UniProt
accession, an inclusive residue range, a term with its namespace, and an evidence code.

Matching is one-to-one and greedy: all (prediction, gold) pairs on the same protein and in the
same DisProt group (structural state, structural transition, disorder function) with Jaccard
overlap >= 0.5 are sorted by Jaccard, best first, and taken while neither side is used yet.
Ties go to the pair with the same term, then the same ECO family, then the same ECO code, then
input order, so the result is deterministic. The term is not required to match: term agreement
is measured on the matched pairs.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable

from disprot_curation.bench import terms

MATCH_JACCARD = 0.5


def base_accession(acc: str | None) -> str:
    """UniProt accession without isoform suffix, upper case: 'p04637-2' -> 'P04637'."""
    return (acc or "").strip().upper().split("-")[0]


@dataclass(frozen=True)
class Region:
    """One annotation reduced to what scoring needs. `key` is region_key (gold) or draft_id."""

    key: str
    pmid: str
    acc: str
    start: int
    end: int
    term_id: str
    namespace: str
    ec_id: str = ""
    term_name: str = ""
    ec_name: str = ""
    region_id: str = ""
    validated: bool = False
    statement: str = ""
    quotes_verified: bool | None = None
    blocking: bool = False
    coord_status: str = ""

    @property
    def group(self) -> str | None:
        return terms.group_of(self.namespace)

    @property
    def term(self) -> str:
        return terms.normalise_term(self.term_id)

    @property
    def valid(self) -> bool:
        return 1 <= self.start <= self.end

    def residues(self) -> set[int]:
        return set(range(self.start, self.end + 1)) if self.valid else set()


def _int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def make_region(key: str, pmid: str, acc: str, start, end, term_id: str, namespace: str, **extra) -> Region:
    """A Region with the accession reduced to its base and the coordinates as integers
    (0 when missing or not a number, which makes the region invalid rather than crashing)."""
    return Region(key=str(key), pmid=str(pmid), acc=base_accession(acc), start=_int(start),
                  end=_int(end), term_id=(term_id or "").strip(), namespace=(namespace or "").strip(),
                  **extra)


def overlap(a_start: int, a_end: int, b_start: int, b_end: int) -> int:
    """Number of residues two inclusive ranges share."""
    return max(0, min(a_end, b_end) - max(a_start, b_start) + 1)


def span_jaccard(a_start: int, a_end: int, b_start: int, b_end: int) -> float:
    """|A ∩ B| / |A ∪ B| for two inclusive residue ranges (0 when they do not overlap)."""
    if a_end < a_start or b_end < b_start:
        return 0.0
    inter = overlap(a_start, a_end, b_start, b_end)
    if inter == 0:
        return 0.0
    union = (a_end - a_start + 1) + (b_end - b_start + 1) - inter
    return inter / union


def jaccard(a: Region, b: Region) -> float:
    return span_jaccard(a.start, a.end, b.start, b.end)


def comparable(a: Region, b: Region) -> bool:
    """Same protein and same DisProt group (only then can two regions be matched)."""
    return a.acc == b.acc and a.group is not None and a.group == b.group


@dataclass(frozen=True)
class Pair:
    pred: Region
    gold: Region
    jaccard: float
    pred_index: int
    gold_index: int


def match_regions(preds: list[Region], golds: list[Region], min_jaccard: float = MATCH_JACCARD,
                  same_family: Callable[[str, str], bool] | None = None) -> list[Pair]:
    """One-to-one greedy matching by Jaccard (see the module docstring). Pairs in match order."""
    same_family = same_family or (lambda a, b: terms.normalise_eco(a) == terms.normalise_eco(b))
    candidates = []
    for i, p in enumerate(preds):
        for j, g in enumerate(golds):
            if not comparable(p, g):
                continue
            jac = jaccard(p, g)
            if jac >= min_jaccard and jac > 0:
                tie = (p.term != g.term, not same_family(g.ec_id, p.ec_id),
                       terms.normalise_eco(p.ec_id) != terms.normalise_eco(g.ec_id))
                candidates.append((-jac, tie, i, j))
    candidates.sort()
    used_p: set[int] = set()
    used_g: set[int] = set()
    pairs = []
    for neg_jac, _, i, j in candidates:
        if i in used_p or j in used_g:
            continue
        used_p.add(i)
        used_g.add(j)
        pairs.append(Pair(preds[i], golds[j], -neg_jac, i, j))
    return pairs


def residue_sets(regions: Iterable[Region], keep: Callable[[Region], bool]) -> dict[str, set[int]]:
    """Union of residues per accession over the regions `keep` accepts."""
    out: dict[str, set[int]] = {}
    for r in regions:
        if keep(r):
            out.setdefault(r.acc, set()).update(r.residues())
    return out


def is_disorder_region(r: Region) -> bool:
    """A structural-state region with a disorder-type term (disorder, molten globule, ...)."""
    return r.group == terms.STATE_GROUP and terms.is_disorder_state(r.term_id)

"""Residue numbers from a paper -> UniProt canonical numbering, by code only.

`map_range` never shifts numbers silently. Every result has a `status`, a `method` saying how the
numbers were obtained, and the count of named residues ("anchors", e.g. Tyr34) checked and passed:
  ok         the numbers are UniProt numbering and every named residue matches (if none was
             named, a note says the mapping is unchecked);
  mapped     converted by the stated method, and every named residue matches;
  ambiguous  more than one conversion fits: `candidates` lists them, start and end are None;
  failed     nothing fits, or the range falls outside the protein: start and end are None.
An offset is always UniProt position minus paper position.
"""

from __future__ import annotations

import re

from disprot_curation.coords import net, sifts, uniprot

FRAMES = ("uniprot", "mature", "construct", "pdb_author", "unknown")
THREE_TO_ONE = {
    "ALA": "A", "ARG": "R", "ASN": "N", "ASP": "D", "CYS": "C", "GLN": "Q", "GLU": "E", "GLY": "G",
    "HIS": "H", "ILE": "I", "LEU": "L", "LYS": "K", "MET": "M", "PHE": "F", "PRO": "P", "SER": "S",
    "THR": "T", "TRP": "W", "TYR": "Y", "VAL": "V", "SEC": "U", "PYL": "O",
}
ONE_LETTER = set(THREE_TO_ONE.values())
RESIDUE = re.compile(r"^([A-Za-z]{3}|[A-Za-z])-?(-?\d+)$")
FRAGMENT = re.compile(r"^(?:(-?\d+):)?([A-Za-z]+)$")
SEED = 10            # length of the exact pieces used to place a construct sequence on UniProt
MAX_CANDIDATES = 10  # candidates listed when the mapping is ambiguous


def parse_residue(item) -> tuple[str, int]:
    """'Y34', 'Tyr34', 'Tyr-34', ('Y', 34) or {'residue': 'Y', 'position': 34} -> ('Y', 34)."""
    if isinstance(item, dict):
        letter, position = str(item.get("residue", "")), item.get("position")
    elif isinstance(item, (tuple, list)) and len(item) == 2:
        letter, position = str(item[0]), item[1]
    else:
        match = RESIDUE.match(str(item).strip())
        if not match:
            raise ValueError(f"Cannot read the named residue {item!r}; write it like Y34 or Tyr34")
        letter, position = match.group(1), match.group(2)
    letter = letter.strip().upper()
    letter = THREE_TO_ONE.get(letter, letter)
    if letter not in ONE_LETTER:
        raise ValueError(f"{item!r}: {letter!r} is not an amino acid")
    return letter, int(position)


def map_range(acc: str, start: int, end: int, frame: str, named_residues=(), offset: int | None = None,
              construct_sequence: str | None = None, fragments=(), pdb_id: str | None = None,
              chain: str | None = None, entry: dict | None = None) -> dict:
    """Maps the paper's range [start, end], numbered in `frame`, to UniProt numbering for acc.

    frame: uniprot; mature (after signal or transit peptide and propeptide); construct (needs
    offset, construct_sequence or fragments); pdb_author (needs pdb_id, chain optional); unknown.
    fragments: sequences quoted in the paper, 'SEQ' (taken to begin at `start`) or 'N:SEQ' (begins
    at paper residue N). entry: a uniprot.fetch_entry() result, if the caller already has one.
    """
    result = {
        "acc": acc, "frame": frame, "as_stated": {"start": start, "end": end},
        "start": None, "end": None, "status": "failed", "method": None, "offset": None,
        "anchors_checked": 0, "anchors_passed": 0, "candidates": [], "uniprot": None, "pdb": None,
        "notes": [],
    }
    notes = result["notes"]
    if frame not in FRAMES:
        notes.append(f"Unknown frame {frame!r}; use one of {', '.join(FRAMES)}.")
        return result
    try:
        start, end = int(start), int(end)
        anchors = [parse_residue(x) for x in named_residues or ()]
    except (TypeError, ValueError) as exc:
        notes.append(str(exc))
        return result
    result["anchors_checked"] = len(anchors)
    if start > end:
        notes.append(f"Start {start} is after end {end}.")
        return result
    try:
        entry = entry or uniprot.fetch_entry(acc)
    except (uniprot.UniProtError, net.FetchError) as exc:
        notes.append(f"UniProt entry not available: {exc}")
        return result
    notes.extend(entry.get("notes", []))
    if not entry.get("sequence"):
        return result
    result["uniprot"] = {k: entry.get(k) for k in ("acc", "status", "length", "sequence_md5", "uniprot_release")}
    if frame != "construct" and (offset is not None or construct_sequence or fragments):
        notes.append("Offset, construct sequence and fragments are only used with frame 'construct'; ignored.")
    seq = entry["sequence"]

    if frame == "uniprot":
        as_is = _shifted(start, end, anchors, 0, "UniProt numbering as stated")
        if not anchors or _passes(seq, as_is, anchors) == len(anchors):
            return _decide(result, [as_is], seq, anchors)
        notes.append(f"As UniProt numbering, {_failures(seq, as_is, anchors)}; trying the usual shifts "
                     "(initiator methionine, signal peptide, propeptide).")
        return _decide(result, [_shifted(start, end, anchors, o, why) for o, why in _small_shifts(entry)],
                       seq, anchors)
    if frame == "mature":
        shifts = _mature_shifts(entry)
        if not shifts:
            notes.append(f"UniProt {entry['acc']} has no signal peptide, transit peptide, propeptide or initiator "
                         "methionine feature, so mature numbering cannot be converted.")
            return result
        return _decide(result, [_shifted(start, end, anchors, o, why) for o, why in shifts], seq, anchors)
    if frame == "construct":
        candidates = _construct_candidates(seq, start, end, anchors, offset, construct_sequence, fragments, notes)
        return _decide(result, candidates, seq, anchors)
    if frame == "pdb_author":
        return _decide(result, _pdb_candidates(result, entry, acc, start, end, anchors, pdb_id, chain),
                       seq, anchors)
    return _unknown_frame(result, entry, start, end, anchors)


# ── candidates for each frame ────────────────────────────────────────────────────────────────────

def _shifted(start: int, end: int, anchors: list, offset: int, method: str) -> dict:
    return {"start": start + offset, "end": end + offset, "offset": offset, "method": method,
            "anchor_positions": [pos + offset for _, pos in anchors]}


def _small_shifts(entry: dict) -> list[tuple[int, str]]:
    """Shifts tried when UniProt numbering fails the named residues."""
    shifts = [(1, "shifted +1: the paper does not count the initiator methionine"),
              (-1, "shifted -1: the paper counts one residue more than UniProt (e.g. an added methionine)")]
    shifts += [(o, f"shifted {o:+d}: mature numbering, {why}") for o, why in uniprot.mature_offsets(entry)]
    unique: dict[int, str] = {}
    for o, why in shifts:
        unique.setdefault(o, why)
    return list(unique.items())


def _mature_shifts(entry: dict) -> list[tuple[int, str]]:
    shifts = uniprot.mature_offsets(entry)
    if not shifts and any(f["type"] == "Initiator methionine" for f in entry.get("features", [])):
        shifts = [(1, "initiator methionine removed")]
    return [(o, f"mature numbering, {why} (offset {o:+d})") for o, why in shifts]


def _construct_candidates(seq: str, start: int, end: int, anchors: list, offset, construct_sequence,
                          fragments, notes: list) -> list[dict]:
    """One candidate per offset. Sources (offset, construct, fragments) must agree, or anchors choose."""
    sources: list[dict[int, str]] = []
    if offset is not None:
        sources.append({int(offset): f"construct offset {int(offset):+d} as given"})
    if construct_sequence:
        placed = _place_construct(seq, construct_sequence, start, end, notes)
        if not placed:
            return []  # the construct itself cannot place this range: other sources must not override it
        sources.append(placed)
    for fragment in fragments or ():
        placed = _place_fragment(seq, fragment, start, notes)
        if placed:
            sources.append(placed)
    if not sources:
        if offset is None and not construct_sequence and not fragments:
            notes.append("Construct numbering needs an offset, the construct sequence or a sequence fragment.")
        return []
    shared = set.intersection(*(set(s) for s in sources))
    if not shared:
        notes.append("The offset sources disagree: " + "; ".join(m for s in sources for m in s.values()) + ".")
    chosen = shared or set().union(*(set(s) for s in sources))
    return [_shifted(start, end, anchors, o, "; ".join(s[o] for s in sources if o in s)) for o in sorted(chosen)]


def _place_construct(seq: str, construct: str, start: int, end: int, notes: list) -> dict[int, str]:
    """Offsets that place the stated range of the construct on UniProt.

    Uses exact pieces of SEED residues that occur once in UniProt, so a tag or a point mutation only
    breaks the pieces that contain it. A range that reaches into residues that do not match UniProt
    (tag, linker) is refused, with the part that does map given in a note.
    """
    construct = re.sub(r"[^A-Za-z]", "", construct).upper()
    k = min(SEED, len(construct))
    covered: dict[int, set[int]] = {}
    for i in range(len(construct) - k + 1 if k else 0):
        hits = _find_all(seq, construct[i:i + k])
        if len(hits) == 1:
            covered.setdefault(hits[0] - i, set()).update(range(i + 1, i + k + 1))
    if not covered:
        notes.append(f"No {k}-residue stretch of the construct sequence occurs exactly once in UniProt.")
        return {}
    stated = set(range(start, end + 1))
    out = {}
    for o, cov in sorted(covered.items()):
        lo, hi = min(cov), max(cov)
        if not cov & stated:
            continue
        if start < lo or end > hi:
            a, b = max(start, lo), min(end, hi)
            notes.append(f"Construct residues {start}-{end} reach beyond {lo}-{hi}, the part that matches UniProt "
                         f"(the rest is tag, linker or another protein). Only {a}-{b} map, to UniProt {a + o}-{b + o}.")
            continue
        out[o] = f"construct residues {lo}-{hi} match UniProt {lo + o}-{hi + o} exactly (offset {o:+d})"
    if not out and not any(cov & stated for cov in covered.values()):
        notes.append(f"Construct residues {start}-{end} do not match UniProt (tag, linker or another protein).")
    return out


def _place_fragment(seq: str, fragment: str, start: int, notes: list) -> dict[int, str]:
    match = FRAGMENT.match(str(fragment).strip())
    if not match:
        notes.append(f"Cannot read the fragment {fragment!r}; give SEQ or N:SEQ.")
        return {}
    first = int(match.group(1)) if match.group(1) else start
    piece = match.group(2).upper()
    hits = _find_all(seq, piece)
    if not hits:
        notes.append(f"Fragment {piece} is not in the UniProt sequence; ignored.")
        return {}
    where = "once" if len(hits) == 1 else f"{len(hits)} times"
    return {h + 1 - first: f"fragment {piece} (paper residue {first}) found {where} in UniProt, at {h + 1} "
                           f"(offset {h + 1 - first:+d})" for h in hits}


def _pdb_candidates(result: dict, entry: dict, acc: str, start: int, end: int, anchors: list,
                    pdb_id: str | None, chain: str | None) -> list[dict]:
    """One candidate per distinct answer among the chains mapped to acc (or the chain given)."""
    notes = result["notes"]
    if not pdb_id:
        notes.append("Frame pdb_author needs the PDB id.")
        return []
    accs = {acc, entry["acc"]}
    try:
        pdb = sifts.normalise_pdb_id(pdb_id)
        chains = [chain] if chain else list(dict.fromkeys(c for a in sorted(accs) for c in sifts.chains_for_acc(pdb, a)))
        result["pdb"] = {"pdb_id": pdb, "chains": chains, "source": sifts.SIFTS_URL.format(pdb=pdb)}
        if not chains:
            notes.append(f"No chain of {pdb} maps to {entry['acc']} in SIFTS.")
            return []
        found: dict[tuple, dict] = {}
        for c in chains:
            first, last = sifts.author_to_uniprot(pdb, c, start), sifts.author_to_uniprot(pdb, c, end)
            problem = _unmapped(first, start, accs) or _unmapped(last, end, accs)
            if problem:
                notes.append(f"Chain {c}: {problem}.")
                continue
            positions = [_author_position(pdb, c, pos, accs) for _, pos in anchors]
            key = (first["position"], last["position"], tuple(positions))
            if key in found:
                found[key]["chains"].append(c)
                continue
            in_step = last["position"] - first["position"] == end - start
            if not in_step:
                notes.append(f"Chain {c}: author residues {start}-{end} are UniProt {first['position']}-"
                             f"{last['position']}, not numbered in step; check for gaps, insertions or deletions.")
            found[key] = {"start": first["position"], "end": last["position"],
                          "offset": first["position"] - start if in_step else None,
                          "anchor_positions": positions, "chains": [c]}
    except (ValueError, sifts.SiftsError, net.FetchError) as exc:
        notes.append(str(exc))
        return []
    for cand in found.values():
        cand["method"] = (f"SIFTS residue mapping of PDB {pdb} chain {', '.join(cand['chains'])}: author residues "
                          f"{start}-{end} are UniProt {cand['start']}-{cand['end']}")
    if len(found) > 1:
        notes.append("The chains of the entry disagree on where these author numbers are in UniProt.")
    return list(found.values())


def _unmapped(residue: dict | None, number: int, accs: set) -> str:
    if residue is None:
        return f"no residue with author number {number}"
    if residue["acc"] not in accs:
        return (f"author residue {number} maps to {residue['acc']} position {residue['position']}"
                if residue["acc"] else f"author residue {number} has no UniProt mapping (tag or linker?)")
    return ""


def _author_position(pdb: str, chain: str, number: int, accs: set) -> int | None:
    residue = sifts.author_to_uniprot(pdb, chain, number)
    return residue["position"] if residue and residue["acc"] in accs else None


def _unknown_frame(result: dict, entry: dict, start: int, end: int, anchors: list) -> dict:
    """Ambiguous, unless the named residues fit exactly one shift of the whole range."""
    seq = entry["sequence"]
    if not anchors:
        result["notes"].append("The numbering is unknown and no residue is named, so the paper's numbers cannot "
                               "be placed on UniProt. Readings to check against the paper are listed.")
        readings = [(0, "if the numbers are UniProt numbering")] + _small_shifts(entry)
        result["status"] = "ambiguous"
        result["candidates"] = [_public(c, 0) for c in (_shifted(start, end, [], o, why) for o, why in readings)
                                if _in_bounds(c, len(seq))][:MAX_CANDIDATES]
        return result
    fits: set[int] | None = None
    for letter, pos in anchors:
        here = {i + 1 - pos for i, aa in enumerate(seq) if aa == letter}
        fits = here if fits is None else fits & here
    fits = {o for o in fits or set() if start + o >= 1 and end + o <= len(seq)}
    preferred = [0] + [o for o, _ in _small_shifts(entry)]
    ordered = sorted(fits, key=lambda o: (o not in preferred, abs(o), o))
    if not ordered:
        result["notes"].append("No single shift of the range fits all the named residues.")
    elif len(ordered) > 1:
        result["notes"].append(f"{len(ordered)} different shifts fit all {len(anchors)} named residues.")
    which = "the only shift" if len(ordered) == 1 else "a shift"
    candidates = [_shifted(start, end, anchors, o, f"frame unknown: {o:+d} is {which} that fits all "
                                                   f"{len(anchors)} named residues") for o in ordered[:MAX_CANDIDATES]]
    return _decide(result, candidates, seq, anchors)


# ── decision ─────────────────────────────────────────────────────────────────────────────────────

def _decide(result: dict, candidates: list[dict], seq: str, anchors: list) -> dict:
    """Keeps the candidates inside the protein that pass every named residue; one left -> its range."""
    notes = result["notes"]
    inside = [c for c in candidates if _in_bounds(c, len(seq))]
    if candidates and not inside:
        notes.extend(f"{c['method']}: UniProt {c['start']}-{c['end']} is outside the protein (1-{len(seq)})."
                     for c in candidates[:3])
    fitting = [c for c in inside if _passes(seq, c, anchors) == len(anchors)]
    if anchors:
        result["anchors_passed"] = max((_passes(seq, c, anchors) for c in inside), default=0)
    if len(fitting) == 1:
        best = fitting[0]
        as_is = result["frame"] == "uniprot" and best["offset"] == 0
        result.update(status="ok" if as_is else "mapped", start=best["start"], end=best["end"],
                      method=best["method"], offset=best["offset"])
        if not anchors:
            notes.append("No residue named, mapping unchecked.")
        elif len(anchors) == 1 and not as_is:
            notes.append("Only one named residue supports this mapping; check it against the paper.")
        return result
    if len(fitting) > 1:
        result["status"] = "ambiguous"
        result["candidates"] = [_public(c, _passes(seq, c, anchors)) for c in fitting[:MAX_CANDIDATES]]
        notes.append("Several mappings fit; a curator must choose (naming a residue from the paper may decide it).")
        return result
    if inside and anchors:
        best = max(inside, key=lambda c: _passes(seq, c, anchors))
        notes.append(f"{best['method']}: {_failures(seq, best, anchors)}.")
    result["status"] = "failed"
    return result


def _passes(seq: str, cand: dict, anchors: list) -> int:
    """How many named residues are the right amino acid at the candidate's positions."""
    return sum(1 for (letter, _), pos in zip(anchors, cand["anchor_positions"])
               if pos is not None and 1 <= pos <= len(seq) and seq[pos - 1] == letter)


def _failures(seq: str, cand: dict, anchors: list) -> str:
    bad = []
    for (letter, stated), pos in zip(anchors, cand["anchor_positions"]):
        if pos is None:
            bad.append(f"{letter}{stated} has no UniProt position")
        elif not 1 <= pos <= len(seq):
            bad.append(f"{letter}{stated} falls outside the protein")
        elif seq[pos - 1] != letter:
            bad.append(f"{letter}{stated} is {seq[pos - 1]} at UniProt {pos}")
    return ", ".join(bad) if bad else "every named residue matches"


def _in_bounds(cand: dict, length: int) -> bool:
    return 1 <= cand["start"] <= cand["end"] <= length


def _public(cand: dict, passed: int) -> dict:
    out = {"start": cand["start"], "end": cand["end"], "offset": cand["offset"], "method": cand["method"],
           "anchors_passed": passed}
    if "chains" in cand:
        out["chains"] = cand["chains"]
    return out


def _find_all(seq: str, piece: str) -> list[int]:
    """0-based start of every occurrence of piece in seq, overlaps included."""
    hits, i = [], seq.find(piece)
    while i != -1:
        hits.append(i)
        i = seq.find(piece, i + 1)
    return hits

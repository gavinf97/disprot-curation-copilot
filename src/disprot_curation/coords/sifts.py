"""Residue-level PDB to UniProt mapping from SIFTS (PDBe), cached under data/cache/sifts/.

Source: the per-entry SIFTS XML, https://www.ebi.ac.uk/pdbe/files/sifts/<pdb>.xml.gz (updated
weekly by PDBe). Every residue of the deposited sequence is listed with its chain, PDBe index,
author number, UniProt accession and position (if mapped) and annotations such as Not_Observed
(no coordinates in the model), Engineered mutation, Conflict, Expression tag or Linker.

SIFTS gives no author number for residues that are not observed. When one is needed
(`author_to_uniprot`), it comes from the PDBe API residue listing,
https://www.ebi.ac.uk/pdbe/api/pdb/entry/residue_listing/<pdb>, which holds the depositor's
numbering for every residue, observed or not. Nothing is interpolated.
"""

from __future__ import annotations

import dataclasses
import functools
import gzip
import json
import re
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from disprot_curation.coords import net

SIFTS_URL = "https://www.ebi.ac.uk/pdbe/files/sifts/{pdb}.xml.gz"
RESIDUE_LISTING_URL = "https://www.ebi.ac.uk/pdbe/api/pdb/entry/residue_listing/{pdb}"
NS = "{http://www.ebi.ac.uk/pdbe/docs/sifts/eFamily.xsd}"
MAX_AGE_DAYS = 30
MISSING_MAX_AGE_DAYS = 7  # how long to remember that SIFTS has no file for an entry

PDB_ID = re.compile(r"^(?:pdb_0000)?([0-9][a-z0-9]{3})$")
AUTHOR_NUMBER = re.compile(r"^(-?\d+)([A-Za-z]?)$")


class SiftsError(RuntimeError):
    pass


class SiftsNotFound(SiftsError):
    """SIFTS has no file for this entry (obsolete, withdrawn, not yet processed or a bad id)."""


@dataclass(frozen=True)
class Residue:
    chain: str                 # author chain id, as papers and PDB files name chains
    struct_asym_id: str        # PDBe/mmCIF chain id (the SIFTS entityId)
    pdbe_index: int            # position in the deposited sequence (mmCIF label_seq_id)
    author_number: int | None  # None when SIFTS gives none (unobserved residues)
    insertion_code: str
    residue_name: str          # three-letter code in the structure
    acc: str | None            # UniProt accession, None for tags, linkers and other unmapped residues
    position: int | None       # UniProt position
    uniprot_residue: str | None
    annotations: tuple[str, ...]

    @property
    def observed(self) -> bool:
        return "Not_Observed" not in self.annotations

    def as_dict(self) -> dict:
        return dataclasses.asdict(self) | {"observed": self.observed}


def normalise_pdb_id(pdb_id: str) -> str:
    """'5EFM', ' 5efm' or 'pdb_00005efm' -> '5efm'. Raises ValueError for anything else."""
    match = PDB_ID.match((pdb_id or "").strip().lower())
    if not match:
        raise ValueError(f"{pdb_id!r} is not a PDB id")
    return match.group(1)


def residue_map(pdb_id: str, with_author_numbers: bool = False) -> dict[str, list[Residue]]:
    """Every residue of every chain, in sequence order, keyed by author chain id.

    with_author_numbers: also fill the author numbers of unobserved residues from the PDBe API.
    """
    residues = _parse(normalise_pdb_id(pdb_id))
    if with_author_numbers and any(r.author_number is None for r in residues):
        numbers = _author_numbers(normalise_pdb_id(pdb_id))
        residues = tuple(
            dataclasses.replace(r, author_number=numbers[(r.struct_asym_id, r.pdbe_index)][0],
                                insertion_code=numbers[(r.struct_asym_id, r.pdbe_index)][1])
            if r.author_number is None and (r.struct_asym_id, r.pdbe_index) in numbers else r
            for r in residues)
    out: dict[str, list[Residue]] = {}
    for r in residues:
        out.setdefault(r.chain, []).append(r)
    return out


def chains_for_acc(pdb_id: str, acc: str) -> list[str]:
    """Author chain ids with at least one residue mapped to acc."""
    return [chain for chain, res in residue_map(pdb_id).items() if any(r.acc == acc for r in res)]


def author_to_uniprot(pdb_id: str, chain: str, author_number: int | str) -> dict | None:
    """The residue with this author number (e.g. 157 or '100A') in chain, with its UniProt mapping.

    None if the chain has no such residue. The dict's `acc` is None if the residue is not mapped
    to UniProt (an expression tag or linker).
    """
    match = AUTHOR_NUMBER.match(str(author_number).strip())
    if not match:
        raise ValueError(f"{author_number!r} is not an author residue number")
    number, icode = int(match.group(1)), match.group(2).upper()
    for r in residue_map(pdb_id, with_author_numbers=True).get(chain, []):
        if r.author_number == number and r.insertion_code.upper() == icode:
            return r.as_dict()
    return None


def segments(positions: Iterable[int]) -> list[list[int]]:
    """Runs of consecutive numbers: {3, 4, 5, 9} -> [[3, 5], [9, 9]]."""
    out: list[list[int]] = []
    for p in sorted(set(positions)):
        if out and p == out[-1][1] + 1:
            out[-1][1] = p
        else:
            out.append([p, p])
    return out


def unobserved_segments(pdb_id: str, acc: str, chain: str | None = None) -> dict:
    """Residues of acc that have no coordinates in the entry, as UniProt-numbered segments.

    Per chain mapped to acc: `unobserved` and `observed` segments and `construct`, the UniProt
    ranges the chain's residues cover. Residues without a UniProt mapping (tags, linkers) are left
    out and only counted. `all_chains` lists residues observed in no chain of the entry (each one
    is in at least one chain's construct and unobserved in every chain that contains it).
    """
    pdb = normalise_pdb_id(pdb_id)
    by_chain = residue_map(pdb)
    out: dict = {"pdb_id": pdb, "acc": acc, "source": SIFTS_URL.format(pdb=pdb), "chains": [],
                 "all_chains": None, "other_accessions": {}, "notes": []}
    for name, residues in by_chain.items():
        for other in sorted({r.acc for r in residues if r.acc and r.acc != acc}):
            out["other_accessions"].setdefault(other, []).append(name)
    mapped_chains = [c for c, res in by_chain.items() if any(r.acc == acc for r in res)]
    if chain is not None:
        if chain not in mapped_chains:
            out["notes"].append(f"Chain {chain} of {pdb} has no residue mapped to {acc}; chains mapped to "
                                f"{acc}: {', '.join(mapped_chains) or 'none'}.")
            return out
        mapped_chains = [chain]
    if not mapped_chains:
        others = ", ".join(sorted(out["other_accessions"])) or "no UniProt entry"
        out["notes"].append(f"No residue of {pdb} maps to {acc} in SIFTS (it maps to {others}).")
        return out

    observed_any: set[int] = set()
    covered_any: set[int] = set()
    for name in mapped_chains:
        residues = by_chain[name]
        mine = [r for r in residues if r.acc == acc]
        observed = {r.position for r in mine if r.observed}
        unobserved = {r.position for r in mine if not r.observed} - observed
        covered = observed | unobserved
        observed_any |= observed
        covered_any |= covered
        extra = Counter(a for r in mine for a in r.annotations if a != "Not_Observed")
        out["chains"].append({
            "chain": name,
            "struct_asym_id": residues[0].struct_asym_id,
            "construct": segments(covered),
            "observed": segments(observed),
            "unobserved": segments(unobserved),
            "unobserved_residues": len(unobserved),
            "residues_without_uniprot": sum(1 for r in residues if r.acc is None),
            "other_accessions": sorted({r.acc for r in residues if r.acc and r.acc != acc}),
            "annotations": dict(sorted(extra.items())),
        })
    out["all_chains"] = {
        "chains": mapped_chains,
        "construct": segments(covered_any),
        "unobserved": segments(covered_any - observed_any),
    }
    if len(mapped_chains) > 1:
        out["notes"].append(f"{len(mapped_chains)} chains map to {acc}: `chains` gives each one, "
                            "`all_chains` the residues observed in none of them.")
    return out


def missing_residues(pdb_id: str, acc: str, chain: str | None = None, min_length: int = 10) -> dict:
    """unobserved_segments() laid out for curators and the agent.

    Each unobserved segment gets its length, where it lies in the chain's construct (N-terminal,
    C-terminal, internal or whole construct) and `short: true` below min_length: DisProt
    structural-state regions are at least 10 residues long, so a shorter segment is not a region
    on its own. `chains_agree` is false when the chains mapped to acc have different unobserved
    segments: then no automatic rule reliably matches DisProt and a curator should choose
    (docs/reports/coordinate-validation.md). `status` is ok when SIFTS maps the entry to acc,
    otherwise not_mapped.
    """
    out = unobserved_segments(pdb_id, acc, chain)
    out["chains_agree"] = len({json.dumps(c["unobserved"]) for c in out["chains"]}) == 1 if out["chains"] else None
    if out["chains_agree"] is False:
        out["notes"].append("The chains differ in which residues are unobserved: a curator should choose which "
                            "chain's boundaries to use, guided by the paper.")
    for item in out["chains"] + ([out["all_chains"]] if out["all_chains"] else []):
        item["unobserved"] = _describe(item["unobserved"], item["construct"], min_length)
    out["status"] = "ok" if out["chains"] else "not_mapped"
    out["min_length"] = min_length
    return out


def merge_entries(results: list[dict], min_length: int = 10) -> list[dict]:
    """Groups the unobserved stretches of several entries of one protein (missing_residues results).

    A paper often deposits several structures of the same protein, whose missing stretches differ
    by a few residues. DisProt makes one region per stretch, cross-referencing every entry. Each
    group gives `common`, the residues unobserved in all its entries (per entry: observed in no
    chain), and `use`: `common` if it is at least min_length long, else None (then use the entry
    the paper describes). Stretches are grouped when they overlap; a group's short segments count.
    """
    segs = []
    for res in results:
        if res.get("status") != "ok" or not res.get("all_chains"):
            continue
        for seg in res["all_chains"]["unobserved"]:
            segs.append((seg["start"], seg["end"], res["pdb_id"]))
    groups: list[dict] = []
    for start, end, pdb in sorted(segs):
        if groups and start <= groups[-1]["span"][1]:
            g = groups[-1]
            g["span"][1] = max(g["span"][1], end)
            g["by_entry"].append({"pdb_id": pdb, "start": start, "end": end})
        else:
            groups.append({"span": [start, end], "by_entry": [{"pdb_id": pdb, "start": start, "end": end}]})
    out = []
    for g in groups:
        entries = sorted({e["pdb_id"] for e in g["by_entry"]})
        lo = max(e["start"] for e in g["by_entry"])
        hi = min(e["end"] for e in g["by_entry"])
        common = {"start": lo, "end": hi, "length": hi - lo + 1} if hi >= lo else None
        long_enough = [e for e in g["by_entry"] if e["end"] - e["start"] + 1 >= min_length]
        if not long_enough:
            continue  # every entry's version is short: not a region
        use = common if common and common["length"] >= min_length else None
        out.append({"entries": entries, "by_entry": g["by_entry"], "common": common, "use": use,
                    "note": None if use else "The residues missing in every entry are fewer than "
                                             f"{min_length}: use the segment of the entry the paper describes."})
    return out


def _describe(segs: list[list[int]], construct: list[list[int]], min_length: int) -> list[dict]:
    first, last = construct[0][0], construct[-1][1]
    out = []
    for s, e in segs:
        where = ("whole construct" if (s, e) == (first, last) else "N-terminal" if s == first
                 else "C-terminal" if e == last else "internal")
        out.append({"start": s, "end": e, "length": e - s + 1, "where": where, "short": e - s + 1 < min_length})
    return out


# ── download, cache and parse ────────────────────────────────────────────────────────────────────

def _sifts_file(pdb: str) -> Path:
    folder = net.cache_dir("sifts")
    path, missing = folder / f"{pdb}.xml.gz", folder / f"{pdb}.missing"
    if net.is_fresh(path, MAX_AGE_DAYS):
        return path
    if net.is_fresh(missing, MISSING_MAX_AGE_DAYS):
        raise SiftsNotFound(f"SIFTS has no file for {pdb} (checked recently)")
    response = net.get(SIFTS_URL.format(pdb=pdb))
    if response.status_code == 404:
        missing.write_text(SIFTS_URL.format(pdb=pdb) + " answered 404\n")
        raise SiftsNotFound(f"SIFTS has no file for {pdb}")
    if response.status_code != 200 or response.content[:2] != b"\x1f\x8b":
        raise SiftsError(f"SIFTS download of {pdb} failed (HTTP {response.status_code})")
    tmp = path.with_suffix(".part")
    tmp.write_bytes(response.content)
    tmp.replace(path)
    missing.unlink(missing_ok=True)
    return path


@functools.lru_cache(maxsize=64)
def _parse(pdb: str) -> tuple[Residue, ...]:
    out = []
    entity = ""
    try:
        with gzip.open(_sifts_file(pdb)) as fh:
            for event, elem in ET.iterparse(fh, events=("start", "end")):
                if event == "start" and elem.tag == NS + "entity":
                    entity = elem.get("entityId", "")
                elif event == "end" and elem.tag == NS + "residue":
                    out.append(_residue(elem, entity))
                    elem.clear()
    except (OSError, ET.ParseError) as exc:
        raise SiftsError(f"Could not read the SIFTS file of {pdb}: {exc}") from exc
    return tuple(out)


def _residue(elem: ET.Element, entity: str) -> Residue:
    pdb_ref = unp_ref = None
    annotations = []
    for child in elem:
        if child.tag == NS + "crossRefDb":
            if child.get("dbSource") == "PDB" and pdb_ref is None:
                pdb_ref = child
            elif child.get("dbSource") == "UniProt" and unp_ref is None:
                unp_ref = child
        elif child.tag == NS + "residueDetail" and child.get("property") == "Annotation" and child.text:
            annotations.append(child.text.strip())
    number, icode = None, ""
    match = AUTHOR_NUMBER.match(pdb_ref.get("dbResNum", "")) if pdb_ref is not None else None
    if match:
        number, icode = int(match.group(1)), match.group(2)
    position = unp_ref.get("dbResNum") if unp_ref is not None else None
    return Residue(
        chain=pdb_ref.get("dbChainId", entity) if pdb_ref is not None else entity,
        struct_asym_id=entity,
        pdbe_index=int(elem.get("dbResNum")),
        author_number=number,
        insertion_code=icode,
        residue_name=elem.get("dbResName", ""),
        acc=unp_ref.get("dbAccessionId") if unp_ref is not None else None,
        position=int(position) if position and position.lstrip("-").isdigit() else None,
        uniprot_residue=unp_ref.get("dbResName") if unp_ref is not None else None,
        annotations=tuple(annotations),
    )


@functools.lru_cache(maxsize=16)
def _author_numbers(pdb: str) -> dict[tuple[str, int], tuple[int, str]]:
    """(struct_asym_id, PDBe index) -> (author number, insertion code) for every residue."""
    path = net.cache_dir("sifts") / f"{pdb}.residue_listing.json"
    if net.is_fresh(path, MAX_AGE_DAYS):
        data = json.loads(path.read_text())
    else:
        response = net.get(RESIDUE_LISTING_URL.format(pdb=pdb))
        if response.status_code != 200:
            raise SiftsError(f"The PDBe residue listing of {pdb} failed (HTTP {response.status_code})")
        data = response.json()
        path.write_text(json.dumps(data))
    out = {}
    for molecule in (data.get(pdb) or {}).get("molecules", []):
        for chain in molecule.get("chains", []):
            for res in chain.get("residues", []):
                if res.get("author_residue_number") is not None:
                    out[(chain["struct_asym_id"], int(res["residue_number"]))] = (
                        int(res["author_residue_number"]), (res.get("author_insertion_code") or "").strip())
    return out

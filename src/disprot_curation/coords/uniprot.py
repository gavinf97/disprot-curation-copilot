"""UniProtKB entries and search, from rest.uniprot.org, cached under data/cache/uniprot/.

`fetch_entry(acc)` always says what happened to the accession, in `status`:
  current    acc is the primary accession of an active entry;
  merged     acc is a secondary accession: UniProt merged it into another entry, whose data are
             returned (`acc` is then the new accession; check it before using the numbers);
  demerged   the entry was split into several; no data, `replaced_by` lists them;
  deleted    the entry was removed from UniProtKB; no data;
  not_found, invalid   no such accession, or not an accession at all.
"""

from __future__ import annotations

import hashlib
import json
import re
import time

from disprot_curation.coords import net

ENTRY_URL = "https://rest.uniprot.org/uniprotkb/{acc}.json"
SEARCH_URL = "https://rest.uniprot.org/uniprotkb/search"
SEARCH_FIELDS = "accession,reviewed,protein_name,gene_names,organism_name,length"
ENTRY_MAX_AGE_DAYS = 30  # sequences change rarely; the md5 in every result shows which one was used
SEARCH_MAX_AGE_DAYS = 7

# Features that describe how the protein is processed: they set "mature" numbering.
PROCESSING_FEATURES = ("Signal", "Transit peptide", "Propeptide", "Initiator methionine", "Chain", "Peptide")

ACCESSION = re.compile(
    r"^(?:[OPQ][0-9][A-Z0-9]{3}[0-9]|[A-NR-Z][0-9](?:[A-Z][A-Z0-9]{2}[0-9]){1,2})(?:-\d+)?$")


class UniProtError(RuntimeError):
    pass


def fetch_entry(acc: str, _depth: int = 0) -> dict:
    """The entry for acc (cached), summarised; see the module docstring for `status`."""
    query = acc.strip().upper()
    if not ACCESSION.match(query):
        return _no_entry(query, "invalid", f"{acc!r} is not a UniProtKB accession.")
    raw = _entry_json(query)
    if raw["http_status"] == 404:
        return _no_entry(query, "not_found", f"UniProtKB has no entry {query}.")
    if raw["http_status"] == 400:
        return _no_entry(query, "invalid", f"UniProt refused {query!r} as an accession.")
    data = raw["data"] or {}
    if data.get("entryType") != "Inactive":
        return _summary(query, data, raw.get("release"))

    reason = data.get("inactiveReason") or {}
    kind = reason.get("inactiveReasonType", "")
    targets = [t for t in reason.get("mergeDemergeTo") or [] if t]
    if kind == "MERGED" and len(targets) == 1 and _depth < 3:
        entry = fetch_entry(targets[0], _depth + 1)
        entry["notes"].insert(0, f"{query} is no longer a primary accession: UniProt merged it into "
                                 f"{targets[0]}. The data below are for {entry.get('acc') or targets[0]}.")
        entry.update(query=query, replaced_by=targets)
        if entry["status"] == "current":
            entry["status"] = "merged"
        return entry
    if kind == "DEMERGED" or len(targets) > 1:
        return _no_entry(query, "demerged",
                         f"UniProt split {query} into {', '.join(targets)}. Choose one by organism and sequence.",
                         replaced_by=targets)
    if kind == "DELETED":
        why = reason.get("deletedReason") or "no reason given"
        return _no_entry(query, "deleted", f"UniProt deleted {query} ({why}).")
    return _no_entry(query, "inactive", f"UniProt marks {query} inactive ({kind or 'no reason given'}).",
                     replaced_by=targets)


def search(query: str, organism: str | None = None, limit: int = 10) -> list[dict]:
    """UniProtKB search, reviewed (Swiss-Prot) entries first, then unreviewed, up to `limit` in all.

    organism is a scientific name ("Homo sapiens") or an NCBI taxon id ("9606").
    """
    text = _plain(query)
    if not text:
        raise UniProtError("Empty search query.")
    q = f"({text})"
    if organism:
        organism = organism.strip()
        q += f" AND (organism_id:{organism})" if organism.isdigit() else f' AND (organism_name:"{_plain(organism)}")'
    found = _search(q + " AND (reviewed:true)", limit)
    if len(found) < limit:
        found += _search(q + " AND (reviewed:false)", limit - len(found))
    return found


def mature_offsets(entry: dict) -> list[tuple[int, str]]:
    """(offset, why) for each way UniProt says the N-terminus is processed, offset = residues removed.

    A paper's "mature" residue n is UniProt residue n + offset. Signal and transit peptides first,
    then those followed by a propeptide, then a propeptide alone at the N-terminus.
    """
    out: list[tuple[int, str]] = []
    features = [f for f in entry.get("features", []) if f.get("start") and f.get("end")]
    leaders = [f for f in features if f["type"] in ("Signal", "Transit peptide") and f["start"] == 1]
    for lead in leaders:
        out.append((lead["end"], f"{lead['type'].lower()} {lead['start']}-{lead['end']} removed"))
        for pro in features:
            if pro["type"] == "Propeptide" and pro["start"] == lead["end"] + 1:
                out.append((pro["end"], f"{lead['type'].lower()} {lead['start']}-{lead['end']} and "
                                        f"propeptide {pro['start']}-{pro['end']} removed"))
    if not leaders:
        for pro in features:
            if pro["type"] == "Propeptide" and pro["start"] in (1, 2):
                out.append((pro["end"], f"propeptide {pro['start']}-{pro['end']} removed"))
    unique: dict[int, str] = {}
    for offset, why in out:
        unique.setdefault(offset, why)
    return list(unique.items())


# ── internals ────────────────────────────────────────────────────────────────────────────────────

def _entry_json(acc: str) -> dict:
    """{http_status, release, data} for one accession, from the cache or the API (no redirects:
    a 303 for a merged accession carries the explanation in its body)."""
    path = net.cache_dir("uniprot") / f"{acc}.json"
    if net.is_fresh(path, ENTRY_MAX_AGE_DAYS):
        return json.loads(path.read_text())
    response = net.get(ENTRY_URL.format(acc=acc), allow_redirects=False)
    if response.status_code in (200, 303):
        try:
            data = response.json()
        except ValueError as exc:
            raise UniProtError(f"UniProt returned something other than JSON for {acc}") from exc
    elif response.status_code in (400, 404):
        data = None
    else:
        raise UniProtError(f"UniProt answered HTTP {response.status_code} for {acc}")
    raw = {"http_status": response.status_code, "release": response.headers.get("x-uniprot-release"),
           "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "data": data}
    path.write_text(json.dumps(raw))
    return raw


def _no_entry(query: str, status: str, note: str, replaced_by: list | None = None) -> dict:
    return {"query": query, "acc": None, "status": status, "notes": [note], "replaced_by": replaced_by or [],
            "reviewed": None, "sequence": None, "length": None, "sequence_md5": None, "features": []}


def _summary(query: str, data: dict, release: str | None) -> dict:
    sequence = (data.get("sequence") or {}).get("value", "")
    organism = data.get("organism") or {}
    features = []
    for f in data.get("features", []):
        if f.get("type") not in PROCESSING_FEATURES:
            continue
        loc = f.get("location") or {}
        start, end = loc.get("start") or {}, loc.get("end") or {}
        features.append({
            "type": f["type"], "start": start.get("value"), "end": end.get("value"),
            "description": f.get("description") or "",
            "exact": start.get("modifier") == "EXACT" and end.get("modifier") == "EXACT",
        })
    return {
        "query": query,
        "acc": data.get("primaryAccession"),
        "status": "current",
        "notes": [],
        "replaced_by": [],
        "reviewed": str(data.get("entryType", "")).startswith("UniProtKB reviewed"),
        "entry_type": data.get("entryType"),
        "uniprot_id": data.get("uniProtkbId"),
        "protein_name": _protein_name(data),
        "gene": _gene(data),
        "organism": organism.get("scientificName"),
        "taxon_id": organism.get("taxonId"),
        "sequence": sequence,
        "length": len(sequence),
        "sequence_md5": hashlib.md5(sequence.encode()).hexdigest(),
        "sequence_version": (data.get("entryAudit") or {}).get("sequenceVersion"),
        "secondary_accessions": data.get("secondaryAccessions", []),
        "features": features,
        "uniprot_release": release,
    }


def _protein_name(data: dict) -> str | None:
    desc = data.get("proteinDescription") or {}
    for name in [desc.get("recommendedName")] + (desc.get("submissionNames") or []):
        if name and (name.get("fullName") or {}).get("value"):
            return name["fullName"]["value"]
    return None


def _gene(data: dict) -> str | None:
    for gene in data.get("genes") or []:
        for key in ("geneName", "orderedLocusNames", "orfNames"):
            value = gene.get(key)
            if isinstance(value, list):
                value = value[0] if value else None
            if value and value.get("value"):
                return value["value"]
    return None


def _plain(text: str) -> str:
    """Free text without the characters UniProt's query syntax treats as operators."""
    return " ".join(re.sub(r'[()\[\]{}"^~*?:\\/!+]', " ", text or "").split())


def _search(q: str, size: int) -> list[dict]:
    if size <= 0:
        return []
    params = {"query": q, "fields": SEARCH_FIELDS, "format": "json", "size": str(size)}
    key = hashlib.sha1(json.dumps(params, sort_keys=True).encode()).hexdigest()[:20]
    path = net.cache_dir("uniprot/search") / f"{key}.json"
    if net.is_fresh(path, SEARCH_MAX_AGE_DAYS):
        results = json.loads(path.read_text())
    else:
        response = net.get(SEARCH_URL, params=params)
        if response.status_code != 200:
            raise UniProtError(f"UniProt search answered HTTP {response.status_code} for {q!r}")
        results = response.json().get("results", [])
        path.write_text(json.dumps(results))
    return [{
        "acc": r.get("primaryAccession"),
        "reviewed": str(r.get("entryType", "")).startswith("UniProtKB reviewed"),
        "protein_name": _protein_name(r),
        "gene": _gene(r),
        "organism": (r.get("organism") or {}).get("scientificName"),
        "length": (r.get("sequence") or {}).get("length"),
    } for r in results]

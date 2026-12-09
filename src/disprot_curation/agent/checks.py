"""Checks on the agent's output for one paper.

They run twice: by the agent before it finishes (skill script validate_output.py), and again by
agent/postprocess.py, which trusts nothing the agent says about its own work. A problem is either
blocking (the draft cannot be accepted until a curator resolves it) or a warning.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from functools import lru_cache

import jsonschema

from disprot_curation import config
from disprot_curation.agent.vocabulary import TOO_GENERAL, Vocabulary
from disprot_curation.papers.text import Quotes

SCHEMA_PATH = config.REPO_ROOT / "skill" / "disprot-curate" / "references" / "skill_output.schema.json"
STATE_MIN = 10  # residues, structural state (Quaglia et al. 2024)
FUNCTION_MIN = 5  # residues, functions
FUNCTION_NAMESPACES = {"Disorder function", "Molecular function", "Biological process", "Cellular component"}
IDPO_NAMESPACES = {"Structural state", "Structural transition", "Disorder function"}
OK_COORDINATES = {"ok", "mapped"}
XREF_PATTERNS = {
    "PDB": re.compile(r"^[0-9][A-Za-z0-9]{3}$"),
    "BMRB": re.compile(r"^\d{1,6}$"),
    "EMDB": re.compile(r"^EMD-\d{4,5}$"),
    "SASBDB": re.compile(r"^SAS[A-Z]{2}[0-9A-Z]{2,}$"),
    "PCDDB": re.compile(r"^CD\d{7}$"),
}


@lru_cache(maxsize=1)
def output_schema() -> dict:
    return json.loads(SCHEMA_PATH.read_text())


def final_range(annotation: dict) -> tuple[int, int] | None:
    """The UniProt range to use: the mapped one if mapping succeeded, the stated one if the paper
    already uses UniProt numbering and nothing was mapped; otherwise None (needs a curator)."""
    mapped = annotation.get("mapped") or {}
    if mapped:
        if mapped.get("status") in OK_COORDINATES and mapped.get("start") and mapped.get("end"):
            return int(mapped["start"]), int(mapped["end"])
        return None
    stated = annotation.get("as_stated") or {}
    if stated.get("frame") == "uniprot":
        return int(stated["start"]), int(stated["end"])
    return None


def check_output(output: dict, text: str | None, vocab: Vocabulary | None = None,
                 lengths: dict[str, int] | None = None, pmid: str | None = None) -> dict:
    """Check one paper's output. Returns {ok, blocking, warnings, annotations: [per annotation]}."""
    result = {"ok": True, "blocking": [], "warnings": [], "annotations": [], "proteins": []}
    errors = sorted(jsonschema.Draft202012Validator(output_schema()).iter_errors(output), key=lambda e: list(e.path))
    for e in errors[:20]:
        where = "/".join(str(p) for p in e.path) or "(top)"
        result["blocking"].append(f"schema: {where}: {e.message}")
    if errors:
        result["ok"] = False
        return result

    vocab = vocab or Vocabulary()
    quotes = Quotes(text) if text else None
    lengths = lengths or {}
    if pmid and str(output["pmid"]).strip() != str(pmid):
        result["blocking"].append(f"pmid {output['pmid']} is not this paper's PMID {pmid}")
    annotations = output["annotations"]
    if output["verdict"] == "curatable" and not annotations:
        result["blocking"].append("verdict is 'curatable' but there are no annotations")
    if output["verdict"] != "curatable" and annotations:
        result["blocking"].append(f"verdict is '{output['verdict']}' but there are annotations")
    if output["text_source"] == "abstract_only" and output["verdict"] == "curatable":
        result["warnings"].append("annotated from the abstract only: check the full paper")

    protein_accs = {p["acc"] for p in output["proteins"]}
    for p in output["proteins"]:
        check = quotes.find(p["evidence_quote"]) if quotes else None
        result["proteins"].append({"acc": p["acc"], "quote": check})
        if check and not check["found"]:
            result["warnings"].append(f"protein {p['acc']}: evidence_quote {check['reason']}")

    seen = Counter()
    for i, a in enumerate(annotations):
        blocking, warnings, found_quotes = [], [], []
        if a["acc"] not in protein_accs:
            blocking.append(f"accession {a['acc']} is not in the proteins list")

        # Terms
        term = vocab.info(a["term_id"])
        if term is None:
            blocking.append(f"term {a['term_id']} is unknown")
        else:
            if a["term_ontology"] != term["ontology"]:
                blocking.append(f"term {a['term_id']} is {term['ontology']}, not {a['term_ontology']}")
            if term["namespace"] and a["term_namespace"] != term["namespace"]:
                blocking.append(f"term {a['term_id']} ({term['name']}) belongs to '{term['namespace']}', not '{a['term_namespace']}'")
            if term["ontology"] == "IDPO" and not term["on_curation_interface"]:
                blocking.append(f"term {a['term_id']} is not on DisProt's curation interface")
            if term["obsolete_in_ontology"]:
                note = f" (replaced by {', '.join(term['replaced_by'])})" if term["replaced_by"] else ""
                warnings.append(f"term {a['term_id']} ({term['name']}) is obsolete in the current {term['ontology']} release{note}")
            if a["term_id"] in TOO_GENERAL:
                warnings.append(f"term {a['term_id']} ({term['name']}) is the most general term: use a more specific one")
            if term["name"] and a["term_name"].strip().lower() != term["name"].strip().lower():
                warnings.append(f"term name '{a['term_name']}' differs from '{term['name']}' for {a['term_id']}")
        if a["term_ontology"] == "IDPO" and a["term_namespace"] not in IDPO_NAMESPACES:
            blocking.append(f"IDPO term with namespace '{a['term_namespace']}'")
        if a["term_ontology"] == "GO" and a["term_namespace"] in IDPO_NAMESPACES:
            blocking.append(f"GO term with namespace '{a['term_namespace']}'")

        evidence = vocab.info(a["ec_id"])
        if evidence is None or evidence["ontology"] != "ECO":
            blocking.append(f"evidence {a['ec_id']} is not an ECO term")
        else:
            if not evidence["on_curation_interface"]:
                blocking.append(f"evidence {a['ec_id']} ({evidence['name']}) is not on DisProt's curation interface")
            if vocab.is_experimental_evidence(a["ec_id"]) is False:
                warnings.append(f"evidence {a['ec_id']} ({evidence['name']}) is not under 'experimental evidence' in ECO")

        # Statements: at least one passage from the paper, each found word for word.
        published = [s for s in a["statement"] if s["type"] != "Curator statement"]
        if not published:
            blocking.append("no statement from the paper (a curator statement alone is not evidence)")
        if any(s["type"] == "Curator statement" for s in a["statement"]):
            warnings.append("has a model-written curator statement: the curator must check its wording")
        for s in published:
            check = quotes.find(s["text"]) if quotes else {"found": None, "label": None, "type": None, "page": None, "reason": "no paper text to check against"}
            found_quotes.append({"text": s["text"], "type": s["type"], **check})
            if check["found"] is False:
                blocking.append(f"statement not verified: {check['reason']}: \"{s['text'][:80]}\"")
            elif check["found"] and check["type"] and check["type"] != s["type"] and check["type"] != "Article":
                warnings.append(f"statement typed '{s['type']}' was found in '{check['label']}'")

        # Coordinates
        stated = a["as_stated"]
        if stated["start"] < 1 or stated["end"] < stated["start"]:
            blocking.append(f"stated range {stated['start']}-{stated['end']} is not a valid range")
        mapped = a.get("mapped") or {}
        rng = final_range(a)
        if a.get("pdb_missing_residues") and not mapped:
            blocking.append("missing-residue evidence without coordinates from scripts/pdb_missing.py")
        if rng is None:
            if mapped:
                blocking.append(f"residue numbering not confirmed (mapping status '{mapped.get('status')}'): a curator must check it")
                if "AMBSEQ" not in (a.get("ambiguity") or []):
                    warnings.append("unconfirmed numbering should carry the AMBSEQ flag")
            else:
                blocking.append(f"numbering frame is '{stated['frame']}' and scripts/map_coordinates.py was not run")
        else:
            start, end = rng
            size = end - start + 1
            length = lengths.get(a["acc"])
            if length and end > length:
                blocking.append(f"region {start}-{end} goes past the end of {a['acc']} ({length} residues)")
            if a["term_namespace"] == "Structural state" and size < STATE_MIN:
                blocking.append(f"structural state region of {size} residues: DisProt needs at least {STATE_MIN}")
            if a["term_namespace"] in FUNCTION_NAMESPACES and size < FUNCTION_MIN:
                warnings.append(f"function region of {size} residues: it will be widened to {FUNCTION_MIN}, as DisProt requires")
            key = (a["acc"], start, end, a["term_id"], a["ec_id"])
            seen[key] += 1
            if seen[key] == 2:
                warnings.append(f"same region, term and evidence as an earlier annotation ({start}-{end} {a['term_id']} {a['ec_id']})")

        for x in a.get("cross_refs") or []:
            pattern = XREF_PATTERNS.get(x["db"])
            if pattern and not pattern.match(x["id"]):
                warnings.append(f"cross-reference {x['db']}:{x['id']} does not look like a {x['db']} id")
        if a.get("term_namespace") == "Molecular function" and "binding" in a["term_name"].lower() and not a.get("interaction_partner"):
            warnings.append("binding function without an interaction partner")

        result["annotations"].append({"index": i, "blocking": blocking, "warnings": warnings,
                                      "quotes": found_quotes, "range": list(rng) if rng else None})
        result["blocking"] += [f"annotation {i + 1}: {m}" for m in blocking]
        result["warnings"] += [f"annotation {i + 1}: {m}" for m in warnings]

    result["ok"] = not result["blocking"]
    return result

"""The triage prompt: a short preamble, criteria/TRIAGE_CRITERIA.md word for word, output rules.

Adapted from dome-ml-observatory-triage `llm_classify/prompts.py` (same author, MIT): the criteria
go in whole (a summary would drop the boundary rules being tested), static text sits in the
system message so providers can cache it, and the paper goes in the user message.

Blinding. `user_message` reads exactly four fields by key: title, journal, year, abstract. It
never sends the PMID, DOI, the DisTriage score or rank, or whether DisProt already cites the
paper. Those would leak the benchmark answer (DisTriage positives are DisProt PMIDs) and anchor
the model on another system's opinion. tests/test_triage.py checks this.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from disprot_curation import config

PROMPT_VERSION = "t1"

CLASSES = (
    "curatable_experimental",
    "structure_only_missing_residues",
    "prediction_only",
    "not_relevant",
    "undeterminable",
)
POSITIVE = ("curatable_experimental", "structure_only_missing_residues")
POSITIVE_STRICT = ("curatable_experimental",)

CRITERIA_PATH = config.REPO_ROOT / "criteria" / "TRIAGE_CRITERIA.md"

PREAMBLE = (
    "You help the curators of DisProt, the database of intrinsically disordered proteins, decide "
    "which new papers to read first. You will see one paper's title, journal, year and abstract. "
    "Classify it with the criteria below. Judge only from the text you are given and your general "
    "knowledge of biology: you have no tools, no database access and no information about any "
    "earlier decision on this paper."
)

OUTPUT_RULES = (
    "Answer with one JSON object and nothing else, in exactly this shape:\n"
    '{"classification": "<one of: ' + ", ".join(CLASSES) + '>", '
    '"rationale": "<one line, at most 30 words>", '
    '"protein_hint": "<the protein(s) or gene(s) studied, as named in the text, or empty>", '
    '"organism_hint": "<the organism, or empty>", '
    '"method_hint": "<the experimental methods named, or empty>"}\n'
    'Use "undeterminable" only when the abstract is missing or too short to decide, not when a '
    "case is merely hard."
)


def load_criteria(path: Path | None = None) -> tuple[str, str]:
    """(criteria text, its sha256). The hash is stored on every event."""
    text = Path(path or CRITERIA_PATH).read_text(encoding="utf-8")
    return text, criteria_sha256(text)


def criteria_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def system_prompt(criteria_text: str) -> str:
    return "\n\n---\n\n".join([PREAMBLE, criteria_text.strip(), OUTPUT_RULES])


def user_message(record) -> str:
    """Title, journal, year and abstract only, read by key. Nothing else from `record` is used."""
    title = (record.get("title") or "").strip() or "(no title)"
    journal = (record.get("journal") or "").strip() or "(unknown journal)"
    year = record.get("year") or "(unknown year)"
    abstract = (record.get("abstract") or "").strip() or "(no abstract available)"
    return f"Title: {title}\nJournal: {journal}\nYear: {year}\n\nAbstract:\n{abstract}"


def build_messages(record, criteria_text: str) -> list[dict]:
    return [
        {"role": "system", "content": system_prompt(criteria_text)},
        {"role": "user", "content": user_message(record)},
    ]

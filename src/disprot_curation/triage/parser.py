"""Turns a model reply into a triage label and hints. Never raises; never guesses a label.

Adapted from dome-ml-observatory-triage `llm_classify/response_parser.py` (same author, MIT):
clean JSON first, then JSON after a <think> block, then a JSON object inside prose, then the
first class name written as a whole word. Anything else is `parse_error`, which the runner does
not count as done, so re-running the same command retries it.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from disprot_curation.triage.prompts import CLASSES

PARSE_ERROR = "parse_error"

_THINK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)
_BRACES = re.compile(r"\{.*\}", re.DOTALL)
_CLASS_WORD = re.compile(r"\b(" + "|".join(CLASSES) + r")\b", re.IGNORECASE)


@dataclass
class Reply:
    classification: str
    rationale: str = ""
    protein_hint: str = ""
    organism_hint: str = ""
    method_hint: str = ""
    fallback_used: bool = False


def _label(value) -> str | None:
    text = re.sub(r"[\s\-]+", "_", str(value or "").strip().lower())
    return text if text in CLASSES else None


def _hint(value, limit: int = 200) -> str:
    if isinstance(value, (list, tuple)):
        value = "; ".join(str(v) for v in value if v)
    text = " ".join(str(value or "").split())
    return text[:limit]


def _one_line(value, limit: int = 300) -> str:
    text = " ".join(str(value or "").split())
    return text[:limit]


def _from_json(text: str) -> Reply | None:
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    label = _label(data.get("classification"))
    if label is None:
        return None
    return Reply(label, _one_line(data.get("rationale")), _hint(data.get("protein_hint")),
                 _hint(data.get("organism_hint")), _hint(data.get("method_hint")))


def parse_reply(content: str | None) -> Reply:
    text = (content or "").strip()
    reply = _from_json(text)
    if reply is not None:
        return reply
    cleaned = _FENCE.sub("", _THINK.sub("", text).strip()).strip()
    reply = _from_json(cleaned)
    if reply is None:
        match = _BRACES.search(cleaned)
        reply = _from_json(match.group(0)) if match else None
    if reply is not None:
        reply.fallback_used = True
        return reply
    word = _CLASS_WORD.search(cleaned)
    if word:
        return Reply(word.group(1).lower(), _one_line(cleaned), fallback_used=True)
    return Reply(PARSE_ERROR, _one_line(cleaned), fallback_used=True)

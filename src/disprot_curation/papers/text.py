"""The paper text format shared by the fetcher, the skill's scripts, the checks and the review app.

main.txt is plain text split by marker lines:

    --- Section: <Type> | <heading> ---    from Europe PMC full-text XML; <Type> is the DisProt
                                           statement type (Results, Methods, Figure, ...)
    --- Page <N> ---                       from a PDF; the type must be read from the headings
"""

from __future__ import annotations

import re

from disprot_curation.papers.textutil import MIN_QUOTE, QuoteFinder, fold

STATEMENT_TYPES = ("Results", "Abstract", "Discussion", "Figure", "Methods", "Introduction",
                   "Supplementary material", "Title", "Conclusion", "Table", "Article")
MARKER = re.compile(r"^--- (?:Section: (?P<type>[^|\n]+?)(?: \| (?P<heading>[^\n]*?))?|Page (?P<page>\d+)) ---$", re.M)

__all__ = ["STATEMENT_TYPES", "MARKER", "MIN_QUOTE", "fold", "section_marker", "read_chunks", "Quotes"]


def section_marker(kind: str, heading: str = "") -> str:
    heading = " ".join(heading.split()).replace("---", "-")
    return f"--- Section: {kind} | {heading} ---" if heading else f"--- Section: {kind} ---"


def read_chunks(text: str) -> list[dict]:
    """Split paper text at its marker lines: [{label, type, page, text}]. Text before the first
    marker is one chunk labelled 'Start'."""
    chunks, last, current = [], 0, {"label": "Start", "type": None, "page": None}
    for m in MARKER.finditer(text):
        body = text[last:m.start()]
        if body.strip():
            chunks.append({**current, "text": body})
        if m.group("page"):
            current = {"label": f"Page {m.group('page')}", "type": None, "page": int(m.group("page"))}
        else:
            kind, heading = m.group("type").strip(), (m.group("heading") or "").strip()
            current = {"label": f"{kind} | {heading}" if heading else kind, "type": kind, "page": None}
        last = m.end()
    if text[last:].strip():
        chunks.append({**current, "text": text[last:]})
    return chunks


class Quotes:
    """Finds quotes in one paper's text and says which chunk (section or page) holds each."""

    def __init__(self, text: str) -> None:
        self.chunks = read_chunks(text)
        self._finder = QuoteFinder([[c["text"] for c in self.chunks]])

    def find(self, quote: str) -> dict:
        """{found, label, type, page, reason}. Quotes shorter than MIN_QUOTE characters (without
        spaces) cannot be checked and count as not found."""
        if len(fold(quote)) < MIN_QUOTE:
            return {"found": False, "label": None, "type": None, "page": None,
                    "reason": f"too short to check (fewer than {MIN_QUOTE} characters)"}
        hit = self._finder.find(quote, 0, None)
        if not hit:
            return {"found": False, "label": None, "type": None, "page": None,
                    "reason": "not found word for word in the paper text"}
        chunk = self.chunks[hit[1] - 1]
        return {"found": True, "label": chunk["label"], "type": chunk["type"], "page": chunk["page"], "reason": None}

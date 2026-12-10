"""Paper text for review: section and page markers, and quote matching that ignores layout.

`fold` reduces text to what must match, so a statement still matches the paper when line breaks,
ligatures, quote marks, dashes or a hyphen at a line end differ. static/js/fold.js does the same in
the browser to highlight a statement; keep the two in step (tests/test_review.py checks examples).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

QUOTE_MARKS = {c: "'" for c in "‘’‚‛′´`"}
QUOTE_MARKS.update({c: '"' for c in "“”„‟″«»"})
DASHES = {c: "-" for c in "‐‑‒–—―−﹣－"}
# Soft hyphen and zero-width characters: never part of what a reader sees.
DROPPED = set("­​‌‍⁠﻿")

SECTION = re.compile(r"^---\s*Section:\s*(?P<title>.*?)\s*---\s*$")
PAGE = re.compile(r"^---\s*Page\s+(?P<page>\d+)\s*---\s*$")

# Statements written by the model or a curator in their own words, not quotes.
OWN_WORDS = {"Curator statement"}


def _letter(ch: str) -> bool:
    return unicodedata.category(ch).startswith("L")


def fold_map(text: str) -> tuple[str, list[int]]:
    """The folded text, and for each folded character the index of the character it came from."""
    chars: list[str] = []
    index: list[int] = []
    for i, ch in enumerate(text):
        if ch in DROPPED:
            continue
        for c in unicodedata.normalize("NFKC", ch):
            c = QUOTE_MARKS.get(c, c)
            c = DASHES.get(c, c)
            if c.isspace() or c in DROPPED:
                continue
            chars.append(c)
            index.append(i)
    # A hyphen between two letters may be a line break in a PDF ("disor-\nder"), so it is dropped
    # on both sides of a comparison.
    keep = [
        not (c == "-" and 0 < k < len(chars) - 1 and _letter(chars[k - 1]) and _letter(chars[k + 1]))
        for k, c in enumerate(chars)
    ]
    return "".join(c for c, ok in zip(chars, keep) if ok), [i for i, ok in zip(index, keep) if ok]


def fold(text: str) -> str:
    """Text reduced to what must match: whitespace, ligatures, quote marks, dashes and word hyphens."""
    return fold_map(text)[0]


def is_marker(line: str) -> bool:
    return bool(SECTION.match(line.strip()) or PAGE.match(line.strip()))


def body(text: str) -> str:
    """The text without its `--- Section: ... ---` and `--- Page N ---` lines."""
    return "\n".join(line for line in text.splitlines() if not is_marker(line))


@dataclass
class PaperText:
    """The saved text of one paper (main.txt), ready for quote checks."""

    raw: str
    folded: str = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self.folded = fold(body(self.raw))
        self._lower = self.folded.lower()

    @classmethod
    def read(cls, path: Path) -> "PaperText | None":
        if not path.is_file():
            return None
        return cls(path.read_text(encoding="utf-8", errors="replace"))

    def contains(self, quote: str) -> bool:
        """True when the quote is in the text, word for word (layout and typography aside)."""
        wanted = fold(quote)
        return bool(wanted) and wanted in self.folded

    def contains_ignoring_case(self, quote: str) -> bool:
        wanted = fold(quote).lower()
        return bool(wanted) and wanted in self._lower

    def sections(self) -> list[str]:
        return [m.group("title") for m in map(SECTION.match, self.raw.splitlines()) if m]


def statement_found(paper: PaperText | None, statement: dict) -> bool | None:
    """True or False for a quote, None when it cannot be checked (own words, or no saved text)."""
    if statement.get("type") in OWN_WORDS or paper is None:
        return None
    return paper.contains(str(statement.get("text") or ""))

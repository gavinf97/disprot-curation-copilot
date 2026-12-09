"""Folding text and finding quotes, so a statement can be checked against the paper word for word.

Copied from the DOME copilot skill (dome-agent-skill/scripts/dome_textutil.py), itself from DOME
Registry v3 registry-copilot/copilot/textutil.py at commit e555901 (MIT licence, Copyright (c)
2026 DOME Registry contributors). Unchanged apart from this docstring.
"""

import re
import unicodedata

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]")

_QUOTE_MARKS = dict.fromkeys(map(ord, "\u2018\u2019\u201a\u201b\u2032\u00b4`"), "'")
_QUOTE_MARKS |= dict.fromkeys(map(ord, "\u201c\u201d\u201e\u201f\u2033\u00ab\u00bb"), '"')
_DASHES = dict.fromkeys([0x2010, 0x2011, 0x2012, 0x2013, 0x2014, 0x2015, 0x2212, 0xFE63, 0xFF0D])
_DASHES = dict.fromkeys(_DASHES, "-")
# A hyphen between two letters may be a line break in the PDF, so it is ignored there. A minus
# sign before a number is kept.
_WORD_HYPHEN = re.compile(r"(?<=[^\W\d_])-\s*(?=[^\W\d_])")
MIN_QUOTE = 12
# How far down the next page a sentence may go on, after headers.
TOP_LINES = 6
TOP_CHARACTERS = 300
MAX_STARTS = 20


def clean(text: str) -> str:
    """Tidies PDF text. PDFium marks a hyphen at a line end with U+FFFE or U+0002."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\ufffe", "-").replace("\x02", "-").replace("\ufeff", "")
    return _CONTROL.sub("", text)


def fold(text: str) -> str:
    """Text reduced to what must match: ligatures, quote marks, hyphens and spaces are folded."""
    text = unicodedata.normalize("NFKC", text.replace("\u00ad", ""))
    text = text.translate(_QUOTE_MARKS).translate(_DASHES)
    text = _WORD_HYPHEN.sub("", text)
    return "".join(text.split())


def _line_starts(page: str) -> list[int]:
    """Where each line starts in the folded page. Empty when the lines do not add up to it."""
    starts, at = [], 0
    for line in page.split("\n"):
        starts.append(at)
        at += len(fold(line))
    # Folding a line alone keeps a hyphen at its end, so a page that breaks words needs a second go.
    if at == len(fold(page)):
        return starts
    starts, at, lines = [], 0, page.split("\n")
    for i, line in enumerate(lines):
        starts.append(at)
        rest = next((x for x in lines[i + 1 :] if x.strip()), "").lstrip()[:1]
        folded = fold(line)
        broken = folded.endswith("-") and folded[-2:-1].isalpha() and rest.isalpha()
        at += len(folded) - broken
    return starts if at == len(fold(page)) else []


class QuoteFinder:
    """Finds quotes in the text that was sent to the model."""

    def __init__(self, documents: list[list[str]]) -> None:
        self._raw = documents
        self._starts: dict[tuple[int, int], list[int]] = {}
        self._folded = [[fold(page) for page in pages] for pages in documents]

    def _over_page_end(self, wanted: str, d: int, i: int) -> bool:
        """True when a sentence stops at a line end of page i and goes on at the top of the next.

        Footers, notes and headers come between the two parts in the text of a PDF. Both parts must
        fall on whole lines, so words from two places cannot be joined.
        """
        page, following = self._folded[d][i], self._folded[d][i + 1]
        tops = [s for s in self._lines(d, i + 1)[:TOP_LINES] if s <= TOP_CHARACTERS]
        at = -1
        for _ in range(MAX_STARTS):
            at = page.find(wanted[:MIN_QUOTE], at + 1)
            if at < 0:
                return False
            for end in self._lines(d, i):
                cut = end - at
                if cut < MIN_QUOTE or len(wanted) - cut < MIN_QUOTE or wanted[cut - 1] in ".!?:;":
                    continue
                if not page.startswith(wanted[:cut], at):
                    break
                if any(following.startswith(wanted[cut:], t) for t in tops):
                    return True
        return False

    def _lines(self, d: int, i: int) -> list[int]:
        if (d, i) not in self._starts:
            self._starts[d, i] = _line_starts(self._raw[d][i])
        return self._starts[d, i]

    def find(self, quote: str, document: int, page: int | None) -> tuple[int, int] | None:
        """(document, page) where the quote is, or None. Pages start at 1."""
        wanted = fold(quote)
        if len(wanted) < MIN_QUOTE:
            return None
        order = sorted(range(len(self._folded)), key=lambda d: d != document)
        for d in order:
            pages = self._folded[d]
            hint = page - 1 if page and d == document and 0 < page <= len(pages) else None
            if hint is not None and wanted in pages[hint]:
                return d, hint + 1
            for i, text in enumerate(pages):
                if wanted in text:
                    return d, i + 1
            # A sentence may run from one page to the next.
            for i in range(len(pages) - 1):
                at = (pages[i] + pages[i + 1]).find(wanted)
                if 0 <= at < len(pages[i]) or self._over_page_end(wanted, d, i):
                    return d, i + 1
        return None

"""Reading agent runs and review suggestions from the data folder. Nothing here writes.

    data/runs/<run_id>/<pmid>/drafts.jsonl   one draft per line (draft.schema.json)
                              main.txt       paper text with --- Section / --- Page marks
                              paper.pdf      the paper, when there is one
                              paper.json     pmid, pmcid, doi, title, journal, year, licence
                              run.json       model, cost, timing
    data/audit/<run_id>/suggestions.jsonl   review-existing mode (suggestion.schema.json)
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from pathlib import Path

from disprot_curation import config
from disprot_curation.review.paths import SAFE_PART, Unsafe, inside, part

log = logging.getLogger(__name__)

DRAFTS = "drafts.jsonl"
TEXT = "main.txt"
PDF = "paper.pdf"
PAPER = "paper.json"
RUN = "run.json"
SUGGESTIONS = "suggestions.jsonl"


class NotFound(LookupError):
    pass


@dataclass(frozen=True)
class PaperRef:
    run_id: str
    pmid: str
    path: Path

    @property
    def key(self) -> str:
        return f"{self.run_id}/{self.pmid}"

    def file(self, name: str) -> Path:
        return inside(self.path / name)

    def has(self, name: str) -> bool:
        try:
            return self.file(name).is_file()
        except Unsafe:
            return False


def audit_dir() -> Path:
    return config.data_dir() / "audit"


def _plain_dirs(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    out = []
    for child in sorted(root.iterdir()):
        if not SAFE_PART.match(child.name) or not child.is_dir():
            continue
        try:
            inside(child)
        except Unsafe:
            log.warning("skipping %s: it leads outside the data folder", child.name)
            continue
        out.append(child)
    return out


def list_runs() -> list[str]:
    return [p.name for p in _plain_dirs(config.runs_dir())]


def list_papers(run_id: str | None = None) -> list[PaperRef]:
    """Every paper folder of one run, or of all runs, that holds drafts or paper text."""
    runs = [part(run_id)] if run_id else list_runs()
    out = []
    for run in runs:
        for folder in _plain_dirs(config.runs_dir() / run):
            ref = PaperRef(run, folder.name, folder)
            if ref.has(DRAFTS) or ref.has(TEXT) or ref.has(PDF):
                out.append(ref)
    return out


def paper_ref(run_id: str, pmid: str) -> PaperRef:
    try:
        folder = inside(config.runs_dir() / part(run_id) / part(pmid))
    except Unsafe:
        raise NotFound("No such paper.") from None
    if not folder.is_dir():
        raise NotFound("No such paper.")
    return PaperRef(run_id, pmid, folder)


def read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def read_jsonl(path: Path) -> list[dict]:
    """Objects from a JSON-lines file. A broken line is logged and skipped, never guessed at."""
    if not path.is_file():
        return []
    out = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except ValueError:
            log.warning("%s line %d is not JSON; skipped", path.name, n)
            continue
        if isinstance(item, dict):
            out.append(item)
    return out


def drafts(ref: PaperRef) -> list[dict]:
    return [d for d in read_jsonl(ref.file(DRAFTS)) if isinstance(d.get("draft_id"), str)]


def paper_meta(ref: PaperRef) -> dict:
    return read_json(ref.file(PAPER)) if ref.has(PAPER) else {}


def run_meta(ref: PaperRef) -> dict:
    """run.json beside the paper, else at the run's top level."""
    if ref.has(RUN):
        return read_json(ref.file(RUN))
    top = config.runs_dir() / ref.run_id / RUN
    try:
        return read_json(inside(top)) if top.is_file() else {}
    except Unsafe:
        return {}


def draft_digest(draft: dict) -> str:
    """sha256 of the draft without its review block: a decision is tied to the draft it was made on."""
    body = {k: v for k, v in draft.items() if k != "review"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def find_draft(draft_id: str) -> tuple[PaperRef, dict]:
    """The paper and draft for a draft id (<run_id>/<pmid>/<n>), else NotFound."""
    if not isinstance(draft_id, str) or not draft_id:
        raise NotFound("No such draft.")
    bits = draft_id.split("/")
    candidates: list[PaperRef] = []
    if len(bits) >= 3:
        try:
            candidates.append(paper_ref(bits[0], bits[1]))
        except NotFound:
            pass
    for ref in candidates or list_papers():
        for draft in drafts(ref):
            if draft["draft_id"] == draft_id:
                return ref, draft
    raise NotFound("No such draft.")


# ── Suggestions (review-existing mode) ─────────────────────────────────────────────────────────

def audit_meta(run_id: str) -> dict:
    """summary.json of an audit run (snapshot_kind: which snapshot the suggestions were made on)."""
    try:
        path = inside(audit_dir() / part(run_id) / "summary.json")
    except Unsafe:
        return {}
    return read_json(path) if path.is_file() else {}


def suggestion_runs() -> list[str]:
    return [p.name for p in _plain_dirs(audit_dir()) if (p / SUGGESTIONS).is_file()]


def suggestions(run_id: str | None = None) -> list[dict]:
    """Suggestions with `_run` added (the audit folder they came from)."""
    out = []
    for run in [part(run_id)] if run_id else suggestion_runs():
        path = audit_dir() / run / SUGGESTIONS
        try:
            path = inside(path)
        except Unsafe:
            continue
        for item in read_jsonl(path):
            if isinstance(item.get("suggestion_id"), str) and item["suggestion_id"]:
                out.append({**item, "_run": run})
    return out


def find_suggestion(suggestion_id: str) -> dict:
    for item in suggestions():
        if item["suggestion_id"] == suggestion_id:
            return item
    raise NotFound("No such suggestion.")

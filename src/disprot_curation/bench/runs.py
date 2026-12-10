"""Reading one agent run: data/runs/<run_id>/<pmid>/drafts.jsonl and run.json.

A run over a benchmark split is one <run_id> folder with one sub-folder per paper. drafts.jsonl
holds the drafts that survived the code checks (draft.schema.json), one per line; run.json holds
{pmid, model, harness, mode, total_cost_usd, duration_ms, num_turns, usage, verdict, exit_status}.

A paper's status is "ok", "missing" (no folder, or neither file) or "error" (run.json unreadable,
a drafts line unreadable, or an exit_status that is not a success). Missing and failed papers are
never dropped: they are scored with whatever drafts exist, usually none.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from disprot_curation import config
from disprot_curation.bench.match import Region, make_region

OK_EXIT = {"", "0", "ok", "success", "succeeded", "completed", "complete", "done", "finished"}


@dataclass
class PaperRun:
    pmid: str
    status: str
    run: dict = field(default_factory=dict)
    drafts: list[dict] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def run_dir(run_id: str, root: Path | None = None) -> Path:
    if not run_id or "/" in run_id or "\\" in run_id or run_id.startswith("."):
        raise ValueError(f"Not a run id: {run_id!r}")
    return Path(root or config.runs_dir()) / run_id


def list_papers(run_id: str, root: Path | None = None) -> list[str]:
    """PMIDs that have a folder in the run."""
    folder = run_dir(run_id, root)
    if not folder.is_dir():
        raise FileNotFoundError(f"No run folder at {folder}")
    return sorted((p.name for p in folder.iterdir() if p.is_dir() and p.name.isdigit()), key=int)


def exit_ok(value) -> bool:
    return value is None or str(value).strip().lower() in OK_EXIT


def load_paper(run_id: str, pmid: str, root: Path | None = None) -> PaperRun:
    folder = run_dir(run_id, root) / str(pmid)
    run_file, drafts_file = folder / "run.json", folder / "drafts.jsonl"
    if not folder.is_dir() or not (run_file.is_file() or drafts_file.is_file()):
        return PaperRun(pmid=str(pmid), status="missing", problems=["no output for this paper"])
    out = PaperRun(pmid=str(pmid), status="ok")
    if run_file.is_file():
        try:
            out.run = json.loads(run_file.read_text(encoding="utf-8"))
        except ValueError:
            out.problems.append("run.json is not valid JSON")
    else:
        out.problems.append("no run.json")
    if drafts_file.is_file():
        for n, line in enumerate(drafts_file.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            try:
                draft = json.loads(line)
            except ValueError:
                out.problems.append(f"drafts.jsonl line {n} is not valid JSON")
                continue
            paper_pmid = str(((draft.get("paper") or {}).get("pmid")) or pmid)
            if paper_pmid != str(pmid):
                out.problems.append(f"draft {draft.get('draft_id')} is for PMID {paper_pmid}")
            out.drafts.append(draft)
    unreadable = any(p != "no run.json" for p in out.problems)
    if unreadable or not exit_ok(out.run.get("exit_status")):
        out.status = "error"
    return out


def draft_region(draft: dict, pmid: str, index: int = 0) -> Region:
    """A draft as a Region (DisProt field names live in draft['region'])."""
    region = draft.get("region") or {}
    checks = draft.get("checks") or {}
    quotes = [q for q in (checks.get("quotes") or []) if isinstance(q, dict)]
    statements = [s for s in (region.get("statement") or []) if isinstance(s, dict)]
    return make_region(
        key=draft.get("draft_id") or f"{pmid}/{index}",
        pmid=pmid,
        acc=(draft.get("protein") or {}).get("acc") or "",
        start=region.get("start"), end=region.get("end"),
        term_id=region.get("term_id") or "",
        namespace=region.get("term_namespace") or region.get("disprot_namespace") or "",
        ec_id=region.get("ec_id") or "",
        term_name=region.get("term_name") or "",
        ec_name=region.get("ec_name") or "",
        statement=" | ".join((s.get("text") or "").strip() for s in statements),
        quotes_verified=bool(quotes) and all(bool(q.get("found")) for q in quotes),
        blocking=bool(checks.get("blocking")),
        coord_status=str(((checks.get("coordinates") or {}).get("status")) or ""),
    )


def paper_regions(paper: PaperRun) -> list[Region]:
    return [draft_region(d, paper.pmid, i) for i, d in enumerate(paper.drafts)]

"""Current review state, derived from the event log (store.py) applied over the files on disk.

Draft decisions: proposed -> accepted | edited | rejected, and reopened -> proposed. An edit is
"accept with changes". Accepting or editing needs (1) at least one statement opened in the paper
and (2) every blocking check resolved, either by an edit that fixes it or by an override with a
written note. A decision is tied to the draft it was made on (draft_sha256): if the draft file
changes later, the decision is stale and must be made again.
"""

from __future__ import annotations

import copy

from disprot_curation.review.runs import draft_digest
from disprot_curation.review.text import PaperText, statement_found

EDITABLE = ("start", "end", "term_id", "term_name", "term_namespace", "term_ontology", "disprot_namespace",
            "ec_id", "ec_name", "ec_ontology", "statement", "cross_refs")
DECIDED = ("accepted", "edited", "rejected")
POSITIVE = ("accepted", "edited")


def _resolve(resolutions: dict, after: dict, event: dict) -> None:
    by = (event.get("curator") or {}).get("name")
    for problem in after.get("resolves") or []:
        resolutions[problem] = {"how": "edit", "note": None, "at": event["at"], "by": by}
    for problem, note in (after.get("overrides") or {}).items():
        resolutions[problem] = {"how": "override", "note": note, "at": event["at"], "by": by}


def draft_state(draft: dict, events: list[dict], paper: PaperText | None = None) -> dict:
    """The draft as it stands now: region with edits, decision, opened quotes, blocking checks."""
    original = draft.get("region") or {}
    region = copy.deepcopy(original)
    state, decision = "proposed", None
    opened: list[dict] = []
    resolutions: dict[str, dict] = {}
    history = []
    statements_typed = False
    for event in sorted(events, key=lambda e: e["id"]):
        action, after = event["action"], event.get("after") or {}
        if action == "quote_opened":
            opened.append({"index": after.get("index"), "text": after.get("text"), "at": event["at"]})
            continue
        if action == "edited":
            region.update(after.get("region") or {})
            statements_typed = statements_typed or "statement" in (after.get("region") or {})
            _resolve(resolutions, after, event)
            state = "edited"
        elif action == "accepted":
            _resolve(resolutions, after, event)
            state = after.get("state") if after.get("state") in POSITIVE else "accepted"
        elif action == "rejected":
            state = "rejected"
        elif action == "reopened":
            state = "proposed"
        decision = event
        history.append({"id": event["id"], "at": event["at"], "action": action, "note": event.get("note"),
                        "by": (event.get("curator") or {}).get("name"), "before": event.get("before"),
                        "after": event.get("after")})
    checks = draft.get("checks") or {}
    blocking = [{"problem": p, "resolved": p in resolutions, **resolutions.get(p, {})}
                for p in checks.get("blocking") or []]
    edited_fields = [k for k in EDITABLE if region.get(k) != original.get(k)]
    digest = draft_digest(draft)
    made_on = (decision.get("after") or {}).get("draft_sha256") if decision else None
    stale = state in DECIDED and bool(made_on) and made_on != digest
    statements = [{"type": s.get("type"), "text": s.get("text"), "found": statement_found(paper, s)}
                  for s in region.get("statement") or [] if isinstance(s, dict)]
    return {
        "state": state,
        "region": region,
        "statements": statements,
        "edited_fields": edited_fields,
        "opened": opened,
        # The evidence was looked at: a statement was opened in the paper, or typed in an edit
        # (and then checked against the paper text by code).
        "evidence_seen": bool(opened) or statements_typed,
        "blocking": blocking,
        "unresolved": [b["problem"] for b in blocking if not b["resolved"]],
        "decision": {"action": decision["action"], "at": decision["at"], "note": decision.get("note"),
                     "by": (decision.get("curator") or {}).get("name"),
                     "curator": decision.get("curator")} if decision else None,
        "history": history,
        "stale": stale,
        "draft_sha256": digest,
    }


def decision_problems(view: dict, overrides: dict | None = None, resolves: list | None = None,
                      seen: bool = False) -> list[str]:
    """Why a draft cannot be accepted or edited now. Empty when it can. `seen`: this edit types statements."""
    overrides = {k: v for k, v in (overrides or {}).items() if isinstance(v, str) and v.strip()}
    resolves = set(resolves or [])
    problems = []
    if view["state"] != "proposed":
        problems.append(f"This draft is already {view['state']}. Reopen it to change the decision.")
    if not (view["evidence_seen"] or seen):
        problems.append("Open at least one statement in the paper first.")
    for problem in view["unresolved"]:
        if problem not in resolves and problem not in overrides:
            problems.append(f"Resolve by an edit, or override with a note: {problem}")
    return problems


def export_problems(view: dict) -> list[str]:
    """Why an accepted or edited draft cannot be exported (checked again at export time)."""
    problems = [f"Unresolved blocking check: {p}" for p in view["unresolved"]]
    if view["stale"]:
        problems.append("The draft changed after it was reviewed. Review it again.")
    if not view["evidence_seen"]:
        problems.append("No statement was opened in the paper before the decision.")
    return problems


def suggestion_state(suggestion: dict, events: list[dict]) -> dict:
    """open, applied_by_curator or dismissed, from the file's own decision and then the events."""
    given = suggestion.get("decision") or {}
    out = {"state": given.get("state") or "open", "by": given.get("by"), "at": given.get("at"),
           "note": given.get("note")}
    for event in sorted(events, key=lambda e: e["id"]):
        state = {"suggestion_applied": "applied_by_curator", "suggestion_dismissed": "dismissed",
                 "reopened": "open"}.get(event["action"])
        if state:
            out = {"state": state, "by": (event.get("curator") or {}).get("name"), "at": event["at"],
                   "note": event.get("note")}
    return out


def triage_state(events: list[dict]) -> dict | None:
    """The curator's triage decision on a paper, or None."""
    out = None
    for event in sorted(events, key=lambda e: e["id"]):
        after = event.get("after") or {}
        if event["action"] == "triage_accept":
            out = {"decision": "accepted", "label": after.get("label")}
        elif event["action"] == "triage_override":
            out = {"decision": "overridden", "label": after.get("label")}
        elif event["action"] == "reopened":
            out = None
            continue
        else:
            continue
        out.update({"by": (event.get("curator") or {}).get("name"), "at": event["at"], "note": event.get("note")})
    return out

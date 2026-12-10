"""The review app: a local web page where curators check AI-drafted DisProt annotations.

    python -m disprot_curation.review.app --host 127.0.0.1 --port 8765

It listens on 127.0.0.1. There is no login, so the port must never be open to other computers
(Docker listens on 0.0.0.0 inside the container and publishes the port on 127.0.0.1 only).
It sends nothing anywhere: no code here makes a network request, and nothing is written to DisProt.
Curator decisions go to the append-only review log (store.py); hand-off is an export file
(handoff/export.py). Another web page open in the same browser cannot drive the app: requests
must carry this server's own Host, no foreign Origin, and API writes must be JSON.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import socket
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.responses import FileResponse, JSONResponse, RedirectResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from disprot_curation import __version__, config
from disprot_curation.review import curator as curators
from disprot_curation.review import pdb, runs
from disprot_curation.review.paths import Unsafe, inside, part
from disprot_curation.review.queue import Queue
from disprot_curation.review.state import decision_problems, draft_state, suggestion_state, triage_state
from disprot_curation.review.store import Store
from disprot_curation.review.terms import Terms
from disprot_curation.review.text import OWN_WORDS, PaperText
from disprot_curation.snapshot.reader import Snapshot
from disprot_curation.triage.prompts import CLASSES as TRIAGE_CLASSES

log = logging.getLogger("disprot_curation.review")

STATIC = Path(__file__).with_name("static")
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
MAX_JSON = 1024 * 1024
PAGES = {"queue": "queue.html", "triage": "triage.html", "suggestions": "suggestions.html",
         "settings": "settings.html"}
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".wasm": "application/wasm",
    ".pfb": "application/octet-stream",
    ".ttf": "font/ttf",
    ".icc": "application/vnd.iccprofile",
    ".txt": "text/plain; charset=utf-8",
    ".json": "application/json",
}
EXPORT_FILES = {
    "external_submissions.jsonl": "application/x-ndjson; charset=utf-8",
    "annotations.tsv": "text/tab-separated-values; charset=utf-8",
    "manifest.json": "application/json",
}
STATEMENT_TYPES = ("Results", "Abstract", "Discussion", "Figure", "Methods", "Introduction", "Supplementary material",
                   "Title", "Conclusion", "Table", "Article", "Curator statement")
XREF_DBS = ("PDB", "BMRB", "EMDB", "SASBDB", "PCDDB", "ELM", "IntAct", "DisProt")
XREF_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
STAMP = re.compile(r"^\d{8}T\d{6}Z(-\d+)?$")
CSP = ("default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self'; img-src 'self' data: blob:; "
       "font-src 'self' data: blob:; connect-src 'self'; worker-src 'self' blob:; object-src 'none'; "
       "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
SECURITY_HEADERS = [
    (b"content-security-policy", CSP.encode()),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
    (b"x-frame-options", b"DENY"),
    (b"cross-origin-opener-policy", b"same-origin"),
    (b"cross-origin-resource-policy", b"same-origin"),
]


class Problem(Exception):
    """An error the curator can act on: shown as it is."""

    def __init__(self, message: str, status: int = 400, **extra: Any) -> None:
        super().__init__(message)
        self.message, self.status, self.extra = message, status, extra


def _problem(message: str, status: int, **extra: Any) -> JSONResponse:
    return JSONResponse({"detail": message, **extra}, status, headers={"cache-control": "no-store"})


class Guard:
    """Refuses requests from other web pages and adds security headers to every answer."""

    def __init__(self, app: ASGIApp, ports: set[int]) -> None:
        self.app = app
        self.hosts = {f"{name}:{port}" for port in ports for name in ("127.0.0.1", "localhost", "[::1]")}
        self.origins = {f"http://{h}" for h in self.hosts}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            return  # No websockets.
        refused = self._refused(Headers(scope=scope), scope["method"], scope["path"])
        if refused is not None:
            await refused(scope, receive, send)
            return
        fresh = scope["path"].startswith("/api/") or not scope["path"].startswith("/static/")

        async def send_with_headers(message: dict) -> None:
            if message["type"] == "http.response.start":
                dropped = {b"server", b"cache-control"} if fresh else {b"server"}
                message["headers"] = [*[h for h in message.get("headers", []) if h[0].lower() not in dropped],
                                      *SECURITY_HEADERS, *([(b"cache-control", b"no-store")] if fresh else [])]
            await send(message)

        await self.app(scope, receive, send_with_headers)

    def _refused(self, headers: Headers, method: str, path: str) -> Response | None:
        if headers.get("host", "") not in self.hosts:
            return _problem("This address is not served here. Open http://127.0.0.1 with the app's port.", 403)
        origin = headers.get("origin")
        if origin is not None and origin not in self.origins:
            return _problem("Requests from other web pages are refused.", 403)
        if not path.startswith("/api/"):
            return None
        if headers.get("sec-fetch-site") not in (None, "same-origin", "none"):
            return _problem("Requests from other web pages are refused.", 403)
        if method not in ("GET", "HEAD"):
            kind = headers.get("content-type", "").split(";")[0].strip().lower()
            if kind != "application/json":
                return _problem("Send JSON.", 415)
        return None


# ── Request helpers ─────────────────────────────────────────────────────────────────────────────

async def _json(request: Request) -> dict:
    raw = b""
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_JSON:
            raise Problem("The request is too large.", 413)
    try:
        data = json.loads(raw or b"{}")
    except ValueError:
        raise Problem("The request is not valid JSON.") from None
    if not isinstance(data, dict):
        raise Problem("Send a JSON object.")
    return data


def _text(data: dict, name: str, most: int = 2000, needed: bool = False) -> str:
    value = data.get(name)
    if value is None:
        value = ""
    if not isinstance(value, str) or len(value) > most:
        raise Problem(f"{name} must be text of up to {most} characters.")
    value = value.strip()
    if needed and not value:
        raise Problem(f"Add the {name.replace('_', ' ')}.")
    return value


def _int(value: Any, name: str) -> int:
    if isinstance(value, bool):
        raise Problem(f"{name} must be a whole number.")
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if not isinstance(value, int):
        raise Problem(f"{name} must be a whole number.")
    return value


def _notes(given: Any, allowed: list[str]) -> dict[str, str]:
    """Override notes keyed by blocking problem. Only problems that exist are kept."""
    if given is None:
        return {}
    if not isinstance(given, dict):
        raise Problem("overrides must map each blocking problem to a note.")
    out = {}
    for problem, note in given.items():
        if problem in allowed and isinstance(note, str) and note.strip():
            if len(note) > 2000:
                raise Problem("An override note is at most 2000 characters.")
            out[problem] = note.strip()
    return out


# ── The app ─────────────────────────────────────────────────────────────────────────────────────

def create_app(port: int = DEFAULT_PORT, snapshot: Snapshot | None = None, also_port: int | None = None) -> ASGIApp:
    """The pages and the JSON API, behind the guard. `port` is the port the browser uses; `also_port`
    another port the app answers on (inside Docker: the port it listens on, for the health check)."""
    store = Store()
    if snapshot is None:
        try:
            snapshot = Snapshot.open("best")
        except FileNotFoundError:
            log.warning("no DisProt snapshot found; existing regions and term search are off")
            snapshot = None
    terms = Terms(snapshot)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    proteins_cache: dict[str, dict] = {}

    @app.exception_handler(Problem)
    async def problem(_: Request, error: Problem) -> Response:
        return _problem(error.message, error.status, **error.extra)

    @app.exception_handler(runs.NotFound)
    async def not_found(_: Request, error: runs.NotFound) -> Response:
        return _problem(str(error) or "Not found.", 404)

    @app.exception_handler(Unsafe)
    async def unsafe(_: Request, __: Unsafe) -> Response:
        return _problem("Not found.", 404)

    @app.exception_handler(HTTPException)
    async def http_error(_: Request, error: HTTPException) -> Response:
        messages = {404: "There is nothing at this address.", 405: "This method is not allowed."}
        return _problem(messages.get(error.status_code, "The request could not be read."), error.status_code)

    @app.exception_handler(Exception)
    async def failed(_: Request, error: Exception) -> Response:
        log.error("request failed with %s", type(error).__name__)
        return _problem("Something went wrong. The log in the terminal says more.", 500)

    def who() -> dict:
        found = curators.load()
        if not found:
            raise Problem("Add your name in Settings first, so decisions are signed.", 400, settings=True)
        return found

    # ── Pages and static files ────────────────────────────────────────────────────────────────

    def page(name: str) -> Response:
        return FileResponse(STATIC / name, media_type=CONTENT_TYPES[".html"])

    @app.get("/health", include_in_schema=False)
    async def health() -> dict:
        return {"status": "ok"}

    @app.get("/", include_in_schema=False)
    async def home() -> Response:
        return RedirectResponse("/queue", status_code=303)

    @app.get("/paper/{run_id}/{pmid}", include_in_schema=False)
    async def paper_page(run_id: str, pmid: str) -> Response:
        runs.paper_ref(run_id, pmid)
        return page("paper.html")

    @app.get("/static/{path:path}", include_in_schema=False)
    async def static(path: str) -> Response:
        target = inside(STATIC / path, STATIC)
        kind = CONTENT_TYPES.get(target.suffix.lower())
        if kind is None and target.name.startswith("LICENSE") and not target.suffix:
            kind = CONTENT_TYPES[".txt"]
        if kind is None or not target.is_file():
            raise Problem("There is nothing at this address.", 404)
        return FileResponse(target, media_type=kind)

    def page_route(file: str):
        async def endpoint() -> Response:
            return page(file)
        return endpoint

    for route, file in PAGES.items():
        app.add_api_route(f"/{route}", page_route(file), methods=["GET"], include_in_schema=False)

    # ── Settings and status ───────────────────────────────────────────────────────────────────

    @app.get("/api/info")
    async def info() -> dict:
        papers = runs.list_papers()
        meta = snapshot.meta() if snapshot is not None else {}
        return {
            "version": __version__,
            "data_dir": str(config.data_dir()),
            "snapshot": {"kind": meta.get("kind"), "file": snapshot.path.name, "built_at": meta.get("built_at"),
                         "release": meta.get("release")} if snapshot is not None else None,
            "queue": Queue.open() is not None,
            "go_search": terms.go_available(),
            "curator": curators.load(),
            "runs": runs.list_runs(),
            "papers": len(papers),
            "suggestion_runs": runs.suggestion_runs(),
            "vocab": {"statement_types": STATEMENT_TYPES, "xref_dbs": XREF_DBS},
        }

    @app.get("/api/curator")
    async def get_curator() -> dict:
        return {"curator": curators.load()}

    @app.put("/api/curator")
    async def put_curator(request: Request) -> dict:
        try:
            return {"curator": curators.save(await _json(request))}
        except curators.BadCurator as error:
            raise Problem(str(error)) from None

    # ── Queue and triage ──────────────────────────────────────────────────────────────────────

    def run_summaries() -> dict[str, list[dict]]:
        """For each PMID with a run folder: one summary per run."""
        events = store.by_object("draft")
        out: dict[str, list[dict]] = {}
        for ref in runs.list_papers():
            counts = {"proposed": 0, "accepted": 0, "edited": 0, "rejected": 0}
            for draft in runs.drafts(ref):
                counts[draft_state(draft, events.get(draft["draft_id"], []))["state"]] += 1
            meta = runs.paper_meta(ref)
            out.setdefault(ref.pmid, []).append({
                "run_id": ref.run_id, "pmid": ref.pmid, "title": meta.get("title"), "journal": meta.get("journal"),
                "year": meta.get("year"), "drafts": sum(counts.values()), **counts,
                "pdf": ref.has(runs.PDF), "text": ref.has(runs.TEXT), "demo": bool(runs.run_meta(ref).get("demo")),
            })
        return out

    @app.get("/api/queue")
    async def queue_list(q: str = "", stage: str = "", drafts_only: bool = False, limit: int = 200) -> dict:
        limit = max(1, min(limit, 1000))
        q = q.strip()[:200]
        queue = Queue.open()
        by_pmid = run_summaries()
        in_queue = queue.get_many(list(by_pmid)) if queue and by_pmid else {}
        counts = dict(queue.stages()) if queue else {}
        rows: dict[str, dict] = {}
        for pmid, found in by_pmid.items():
            row = dict(in_queue.get(pmid) or {"pmid": pmid, "stage": "drafted", "title": found[0]["title"],
                                              "journal": found[0]["journal"], "year": found[0]["year"]})
            if pmid not in in_queue:
                counts["drafted"] = counts.get("drafted", 0) + 1
            row["runs"] = found
            if _matches(row, q, stage):
                rows[pmid] = row
        total = len(rows)
        if queue and not drafts_only:
            listed, matching = queue.papers(q or None, stage or None, limit)
            total = matching + sum(1 for pmid in rows if pmid not in in_queue)
            for row in listed:
                rows.setdefault(row["pmid"], {**row, "runs": []})
        ordered = sorted(rows.values(), key=lambda r: (not r["runs"], -(r.get("distriage_score") or 0)))
        return {"queue": queue is not None, "stages": counts, "papers": ordered[:limit], "total": total}

    @app.get("/api/triage")
    async def triage_list(q: str = "", label: str = "", decision: str = "", limit: int = 300) -> dict:
        queue = Queue.open()
        if queue is None:
            return {"queue": False, "papers": [], "total": 0, "labels": []}
        rows, total = queue.triaged(q.strip()[:200] or None, label or None, max(1, min(limit, 1000)))
        events = store.by_object("triage", [r["pmid"] for r in rows])
        for row in rows:
            row["decision"] = triage_state(events.get(row["pmid"], []))
        if decision == "open":
            rows = [r for r in rows if not r["decision"]]
        elif decision == "decided":
            rows = [r for r in rows if r["decision"]]
        return {"queue": True, "papers": rows, "total": total, "labels": triage_labels(queue)}

    def triage_labels(queue: Queue) -> list[str]:
        """The triage classes, then any other label already in the queue."""
        return list(dict.fromkeys([*TRIAGE_CLASSES, *queue.labels()]))

    @app.post("/api/triage/decide")
    async def triage_decide(request: Request) -> dict:
        data = await _json(request)
        curator = who()
        pmid = _text(data, "pmid", 20, needed=True)
        action = _text(data, "action", 20, needed=True)
        note = _text(data, "note", 2000) or None
        queue = Queue.open()
        row = queue.get(pmid) if queue else None
        if row is None or not row.get("llm_label"):
            raise Problem("This paper has no triage label to decide on.", 404)
        current = triage_state(store.events("triage", [pmid]))
        if action == "reopen":
            if current is None:
                raise Problem("There is no decision to undo.", 409)
            store.append("triage", pmid, "reopened", curator, before=current, after=None, note=note)
        elif current is not None:
            raise Problem("This paper already has a decision. Undo it first.", 409)
        elif action == "accept":
            store.append("triage", pmid, "triage_accept", curator, after={"label": row["llm_label"]}, note=note)
        elif action == "override":
            label = _text(data, "label", 64, needed=True)
            if label == row["llm_label"]:
                raise Problem("Pick a label other than the model's, or accept it.")
            if label not in triage_labels(queue):
                raise Problem(f"The label must be one of {', '.join(triage_labels(queue))}.")
            store.append("triage", pmid, "triage_override", curator, before={"label": row["llm_label"]},
                         after={"label": label}, note=note)
        else:
            raise Problem("action is accept, override or reopen.")
        return {"pmid": pmid, "decision": triage_state(store.events("triage", [pmid]))}

    # ── Papers and drafts ─────────────────────────────────────────────────────────────────────

    def protein(acc: str, given: dict) -> dict:
        if acc not in proteins_cache:
            found = snapshot.protein(acc) if snapshot is not None else None
            regions = snapshot.regions_for_acc(acc) if snapshot is not None else []
            proteins_cache[acc] = {
                "acc": acc,
                "in_disprot": found is not None,
                "disprot_id": (found or {}).get("disprot_id"),
                "name": (found or {}).get("name"),
                "organism": (found or {}).get("organism"),
                "length": (found or {}).get("length"),
                "regions": [{k: r.get(k) for k in ("region_id", "start", "end", "term_id", "term_name", "term_namespace",
                                                   "ec_id", "ec_name", "reference_source", "reference_id", "validated")}
                            for r in regions],
            }
        out = dict(proteins_cache[acc])
        out["name"] = out["name"] or given.get("name")
        out["organism"] = out["organism"] or given.get("organism")
        out["length"] = out["length"] or given.get("uniprot_length")
        return out

    def draft_view(ref: runs.PaperRef, draft: dict, events: list[dict], paper: PaperText | None) -> dict:
        view = draft_state(draft, events, paper)
        checks = draft.get("checks") or {}
        acc = str((draft.get("protein") or {}).get("acc") or "")
        return {
            "draft_id": draft["draft_id"],
            "run_id": ref.run_id,
            "pmid": ref.pmid,
            "protein": protein(acc, draft.get("protein") or {}) if acc else None,
            "novelty": draft.get("novelty") or {},
            "provenance": {k: (draft.get("provenance") or {}).get(k) for k in
                           ("model", "skill_version", "agent_confidence", "agent_note", "as_stated", "created_at")},
            "checks": {"coordinates": checks.get("coordinates") or {}, "warnings": checks.get("warnings") or [],
                       "terms": checks.get("terms") or {}, "quotes": checks.get("quotes") or []},
            "ai_region": draft.get("region") or {},
            "pdb_unobserved": pdb.unobserved(draft),
            "problems": decision_problems(view),
            **view,
        }

    def paper_text(ref: runs.PaperRef) -> PaperText | None:
        return PaperText.read(ref.file(runs.TEXT)) if ref.has(runs.TEXT) else None

    def find_draft(draft_id: Any) -> tuple[runs.PaperRef, dict, dict]:
        if not isinstance(draft_id, str) or len(draft_id) > 300:
            raise Problem("Send the draft_id.")
        ref, draft = runs.find_draft(draft_id)
        view = draft_view(ref, draft, store.events("draft", [draft_id]), paper_text(ref))
        return ref, draft, view

    @app.get("/api/papers/{run_id}/{pmid}")
    async def paper(run_id: str, pmid: str) -> dict:
        ref = runs.paper_ref(run_id, pmid)
        text = paper_text(ref)
        drafts = runs.drafts(ref)
        events = store.by_object("draft", [d["draft_id"] for d in drafts])
        queue = Queue.open()
        run = runs.run_meta(ref)
        return {
            "run_id": ref.run_id,
            "pmid": ref.pmid,
            "paper": runs.paper_meta(ref),
            "run": {k: run.get(k) for k in ("run_id", "model", "harness", "skill_version", "cost_usd", "cost",
                                            "started_at", "finished_at", "duration_s", "seconds", "demo", "note")
                    if run.get(k) is not None},
            "demo": bool(run.get("demo")),
            "files": {"pdf": ref.has(runs.PDF), "text": text is not None},
            "sections": text.sections() if text else [],
            "queue": queue.get(ref.pmid) if queue else None,
            "snapshot": snapshot.kind if snapshot is not None else None,
            "curator": curators.load(),
            "drafts": [draft_view(ref, d, events.get(d["draft_id"], []), text) for d in drafts],
        }

    @app.get("/api/papers/{run_id}/{pmid}/text")
    async def paper_text_file(run_id: str, pmid: str) -> Response:
        ref = runs.paper_ref(run_id, pmid)
        if not ref.has(runs.TEXT):
            raise Problem("This paper has no saved text.", 404)
        return FileResponse(ref.file(runs.TEXT), media_type="text/plain; charset=utf-8")

    @app.get("/api/papers/{run_id}/{pmid}/pdf")
    async def paper_pdf(run_id: str, pmid: str) -> Response:
        ref = runs.paper_ref(run_id, pmid)
        if not ref.has(runs.PDF):
            raise Problem("This paper has no PDF.", 404)
        return FileResponse(ref.file(runs.PDF), media_type="application/pdf",
                            headers={"content-disposition": f'inline; filename="{ref.pmid}.pdf"'})

    @app.post("/api/draft/quote-opened")
    async def quote_opened(request: Request) -> dict:
        data = await _json(request)
        curator = who()
        ref, draft, view = find_draft(data.get("draft_id"))
        index = _int(data.get("index"), "index")
        if not 0 <= index < len(view["statements"]):
            raise Problem("No statement with that number.")
        statement = view["statements"][index]
        if statement["type"] in OWN_WORDS:
            raise Problem(f"Statement {index + 1} is in the curator's own words, so it is not in the paper. "
                          "Open a quoted statement.")
        shown = data.get("shown")
        store.append("draft", draft["draft_id"], "quote_opened", curator,
                     after={"index": index, "type": statement["type"], "text": statement["text"],
                            "found": statement["found"], "shown": shown if isinstance(shown, bool) else None})
        return find_draft(draft["draft_id"])[2]

    @app.post("/api/draft/accept")
    async def accept(request: Request) -> dict:
        data = await _json(request)
        curator = who()
        ref, draft, view = find_draft(data.get("draft_id"))
        overrides = _notes(data.get("overrides"), view["unresolved"])
        problems = decision_problems(view, overrides)
        if problems:
            raise Problem(problems[0], 409, problems=problems)
        state = "edited" if view["edited_fields"] else "accepted"
        store.append("draft", draft["draft_id"], "accepted", curator, before={"state": view["state"]},
                     after={"state": state, "overrides": overrides, "draft_sha256": view["draft_sha256"]},
                     note=_text(data, "note", 2000) or None)
        return find_draft(draft["draft_id"])[2]

    @app.post("/api/draft/edit")
    async def edit(request: Request) -> dict:
        data = await _json(request)
        curator = who()
        ref, draft, view = find_draft(data.get("draft_id"))
        current = view["region"]
        changes = _changes(data.get("changes"), current, view, terms, paper_text(ref))
        if not changes:
            raise Problem("Nothing was changed.")
        given = data.get("resolves") or []
        if not isinstance(given, list):
            raise Problem("resolves is a list of the blocking problems this edit fixes.")
        resolves = [p for p in given if p in view["unresolved"]]
        overrides = _notes(data.get("overrides"), view["unresolved"])
        # Statements typed in this edit were checked against the paper above, so they count as seen.
        problems = decision_problems(view, overrides, resolves, seen="statement" in changes)
        if problems:
            raise Problem(problems[0], 409, problems=problems)
        store.append("draft", draft["draft_id"], "edited", curator,
                     before={"region": {k: current.get(k) for k in changes}},
                     after={"region": changes, "resolves": resolves, "overrides": overrides,
                            "draft_sha256": view["draft_sha256"]},
                     note=_text(data, "note", 2000) or None)
        return find_draft(draft["draft_id"])[2]

    @app.post("/api/draft/reject")
    async def reject(request: Request) -> dict:
        data = await _json(request)
        curator = who()
        ref, draft, view = find_draft(data.get("draft_id"))
        reason = _text(data, "reason", 2000, needed=True)
        if view["state"] != "proposed":
            raise Problem(f"This draft is already {view['state']}. Reopen it to change the decision.", 409)
        store.append("draft", draft["draft_id"], "rejected", curator, before={"state": view["state"]},
                     after={"state": "rejected", "draft_sha256": view["draft_sha256"]}, note=reason)
        return find_draft(draft["draft_id"])[2]

    @app.post("/api/draft/reopen")
    async def reopen(request: Request) -> dict:
        data = await _json(request)
        curator = who()
        ref, draft, view = find_draft(data.get("draft_id"))
        if view["state"] == "proposed":
            raise Problem("This draft has no decision to reopen.", 409)
        store.append("draft", draft["draft_id"], "reopened", curator, before={"state": view["state"]},
                     after={"state": "proposed"}, note=_text(data, "note", 2000) or None)
        return find_draft(draft["draft_id"])[2]

    @app.get("/api/terms")
    async def term_search(q: str = "", ontology: str = "", namespace: str = "", limit: int = 20) -> dict:
        wanted = [o.strip().upper() for o in ontology.split(",") if o.strip()] or ["IDPO", "GO"]
        wanted = [o for o in wanted if o in ("IDPO", "GO", "ECO")]
        return {"terms": terms.search(q[:100], wanted, namespace[:60] or None, max(1, min(limit, 50)))}

    # ── Suggestions (review-existing mode) ────────────────────────────────────────────────────

    def human_region(target: dict) -> dict | None:
        acc, region_id = target.get("acc"), target.get("region_id")
        if snapshot is None or not acc or not region_id:
            return None
        found = [r for r in snapshot.regions_for_acc(acc, include_obsolete=True) if r["region_id"] == region_id]
        if not found:
            return None
        from disprot_curation.audit.compare import region_sha256

        r = sorted(found, key=lambda x: x["obsolete"])[0]
        keys = ("region_id", "disprot_id", "start", "end", "term_id", "term_name", "term_namespace", "ec_id", "ec_name",
                "reference_source", "reference_id", "statement", "cross_refs", "validated", "version", "obsolete")
        return {**{k: r.get(k) for k in keys}, "sha256": region_sha256(r.get("raw") or {})}

    def region_changed(item: dict, region: dict | None) -> bool | None:
        """Whether the human region changed since the suggestion; None when that cannot be told
        (the suggestion was made against another snapshot than the one the app reads)."""
        target = item.get("target") or {}
        made_on = runs.audit_meta(item["_run"]).get("snapshot_kind")
        if region is None or snapshot is None or made_on != snapshot.kind:
            return None
        if target.get("region_sha256"):
            return target["region_sha256"] != region["sha256"]
        if target.get("version") is not None and region.get("version") is not None:
            return target["version"] != region["version"]
        return None

    def suggestion_view(item: dict, events: list[dict]) -> dict:
        target = item.get("target") or {}
        region = human_region(target)
        acc = str(target.get("acc") or "")
        pmid = str(item.get("pmid") or "")
        has_paper = False
        if pmid:
            try:
                has_paper = runs.paper_ref(item["_run"], pmid) is not None
            except runs.NotFound:
                has_paper = False
        return {
            **{k: v for k, v in item.items() if k != "_run"},
            "audit_run": item["_run"],
            "decision": suggestion_state(item, events),
            "human_region": region,
            "region_changed": region_changed(item, region),
            "protein": protein(acc, {}) if acc else None,
            "paper_link": f"/paper/{item['_run']}/{pmid}" if has_paper else None,
        }

    @app.get("/api/suggestions")
    async def suggestion_list(run: str = "", state: str = "") -> dict:
        items = runs.suggestions(part(run) if run else None)
        events = store.by_object("suggestion", [s["suggestion_id"] for s in items])
        views = [suggestion_view(s, events.get(s["suggestion_id"], [])) for s in items]
        if state in ("open", "applied_by_curator", "dismissed"):
            views = [v for v in views if v["decision"]["state"] == state]
        return {"runs": runs.suggestion_runs(), "suggestions": views}

    @app.post("/api/suggestion/decide")
    async def suggestion_decide(request: Request) -> dict:
        data = await _json(request)
        curator = who()
        suggestion_id = _text(data, "suggestion_id", 300, needed=True)
        action = _text(data, "action", 20, needed=True)
        note = _text(data, "note", 2000) or None
        item = runs.find_suggestion(suggestion_id)
        current = suggestion_state(item, store.events("suggestion", [suggestion_id]))
        if action == "reopen":
            if current["state"] == "open":
                raise Problem("This suggestion is already open.", 409)
            store.append("suggestion", suggestion_id, "reopened", curator, before=current, after={"state": "open"},
                         note=note)
        elif current["state"] != "open":
            raise Problem("This suggestion already has a decision. Reopen it first.", 409)
        elif action == "applied":
            store.append("suggestion", suggestion_id, "suggestion_applied", curator, before=current,
                         after={"state": "applied_by_curator"}, note=note)
        elif action == "dismissed":
            if not note:
                raise Problem("Add a note saying why the suggestion is dismissed.")
            store.append("suggestion", suggestion_id, "suggestion_dismissed", curator, before=current,
                         after={"state": "dismissed"}, note=note)
        else:
            raise Problem("action is applied, dismissed or reopen.")
        return suggestion_view(item, store.events("suggestion", [suggestion_id]))

    # ── Export (a file for the DisProt team; nothing is sent) ─────────────────────────────────

    @app.post("/api/export")
    async def export(request: Request) -> dict:
        from disprot_curation.handoff import export as handoff

        data = await _json(request)
        who()
        run = _text(data, "run", 128) or None
        if run:
            part(run)
        try:
            return handoff.export(run=run, terms=terms, store=store)
        except handoff.ExportError as error:
            raise Problem(str(error), 400, refused=error.refused) from None

    @app.get("/api/exports")
    async def export_list() -> dict:
        root = config.exports_dir()
        out = []
        if root.is_dir():
            for folder in sorted(root.iterdir(), reverse=True):
                if STAMP.match(folder.name) and (folder / "manifest.json").is_file():
                    manifest = runs.read_json(inside(folder / "manifest.json"))
                    out.append({"stamp": folder.name, "created_at": manifest.get("created_at"),
                                "counts": manifest.get("counts"), "run": manifest.get("run")})
        return {"exports": out}

    @app.get("/api/exports/{stamp}/{name}")
    async def export_file(stamp: str, name: str) -> Response:
        if not STAMP.match(stamp) or name not in EXPORT_FILES:
            raise Problem("There is nothing at this address.", 404)
        target = inside(config.exports_dir() / stamp / name)
        if not target.is_file():
            raise Problem("There is nothing at this address.", 404)
        return FileResponse(target, media_type=EXPORT_FILES[name],
                            headers={"content-disposition": f'attachment; filename="{stamp}-{name}"'})

    return Guard(app, {port} | ({also_port} if also_port else set()))


def _matches(row: dict, q: str, stage: str) -> bool:
    if stage and row.get("stage") != stage:
        return False
    if not q:
        return True
    if q.isdigit():
        return row["pmid"] == q
    return q.lower() in str(row.get("title") or "").lower()


def _statements(given: Any, paper: PaperText | None) -> list[dict]:
    if not isinstance(given, list) or not given or len(given) > 30:
        raise Problem("Give one to 30 statements.")
    out = []
    for n, item in enumerate(given, 1):
        if not isinstance(item, dict):
            raise Problem(f"Statement {n} must have a type and a text.")
        kind = _text(item, "type", 40, needed=True)
        text = _text(item, "text", 5000, needed=True)
        if kind not in STATEMENT_TYPES:
            raise Problem(f"Statement {n}: the type must be one of {', '.join(STATEMENT_TYPES)}.")
        if paper is not None and kind not in OWN_WORDS and not paper.contains(text):
            raise Problem(f"Statement {n} is not in the paper text word for word. Copy it from the paper, "
                          "or mark it as a Curator statement.", statement=n)
        out.append({"type": kind, "text": text})
    return out


def _cross_refs(given: Any) -> list[dict]:
    if not isinstance(given, list) or len(given) > 50:
        raise Problem("cross_refs is a list of up to 50 {db, id}.")
    out = []
    for item in given:
        if not isinstance(item, dict):
            raise Problem("Each cross reference needs a db and an id.")
        db, ident = _text(item, "db", 20, needed=True), _text(item, "id", 64, needed=True)
        if db not in XREF_DBS:
            raise Problem(f"The database must be one of {', '.join(XREF_DBS)}.")
        if not XREF_ID.match(ident):
            raise Problem(f"{ident} does not look like a {db} id.")
        if {"db": db, "id": ident} not in out:
            out.append({"db": db, "id": ident})
    return out


def _changes(given: Any, current: dict, view: dict, terms: Terms, paper: PaperText | None) -> dict:
    """The fields that change, checked: coordinates, term, evidence, statements and cross references."""
    if not isinstance(given, dict):
        raise Problem("Send the changes as an object.")
    unknown = set(given) - {"start", "end", "term_id", "ec_id", "statement", "cross_refs"}
    if unknown:
        raise Problem(f"These fields cannot be edited here: {', '.join(sorted(unknown))}.")
    new: dict = {}
    if "start" in given:
        new["start"] = _int(given["start"], "start")
    if "end" in given:
        new["end"] = _int(given["end"], "end")
    start, end = new.get("start", current.get("start")), new.get("end", current.get("end"))
    if "start" in new or "end" in new:
        if not isinstance(start, int) or not isinstance(end, int) or start < 1 or end < start:
            raise Problem("Start must be 1 or more, and end at least start.")
        length = (view.get("protein") or {}).get("length")
        if length and end > length:
            raise Problem(f"End is past the end of the protein ({length} residues).")
    if given.get("term_id") is not None:
        try:
            term = terms.region_term(_text(given, "term_id", 40, needed=True))
        except ValueError as error:
            raise Problem(str(error)) from None
        new.update({"term_id": term["term_id"], "term_name": term["term_name"],
                    "term_namespace": term["term_namespace"], "term_ontology": term["term_ontology"],
                    "disprot_namespace": term["disprot_namespace"]})
    if given.get("ec_id") is not None:
        try:
            ec = terms.evidence(_text(given, "ec_id", 40, needed=True))
        except ValueError as error:
            raise Problem(str(error)) from None
        new.update({"ec_id": ec["term_id"], "ec_name": ec["term_name"], "ec_ontology": "ECO"})
    if "statement" in given:
        statements = _statements(given["statement"], paper)
        # Line breaks inside a quote are not a change: keep the text as it was.
        if _flat(statements) != _flat(current.get("statement") or []):
            new["statement"] = statements
    if "cross_refs" in given:
        new["cross_refs"] = _cross_refs(given["cross_refs"])
    return {k: v for k, v in new.items() if v != current.get(k)}


def _flat(statements: list) -> list[tuple[str, str]]:
    return [(str(s.get("type")), " ".join(str(s.get("text") or "").split())) for s in statements if isinstance(s, dict)]


def _listen(host: str, port: int) -> socket.socket:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((host, port))
    return sock


def main(argv: list[str] | None = None) -> int:
    import uvicorn

    parser = argparse.ArgumentParser(description="The local review app for AI-drafted DisProt annotations.")
    parser.add_argument("--host", default=DEFAULT_HOST,
                        help="Address to listen on (default 127.0.0.1). Only Docker should change it.")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Port (default 8765).")
    parser.add_argument("--browser-port", type=int,
                        help="Port the browser uses, when it differs from --port (Docker publishing another port).")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    # The app reads cached files only; this makes coords/ refuse any download in this process.
    os.environ["DISPROT_CURATION_OFFLINE"] = "1"
    sock = _listen(args.host, args.port)
    port = sock.getsockname()[1]
    browser = args.browser_port or port
    app = create_app(port=browser, also_port=port)
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        print(f"Listening on {args.host}: keep port {port} closed to other computers (there is no login).")
    print(f"DisProt review app: http://127.0.0.1:{browser}/  (data: {config.data_dir()})")
    print("Nothing is sent to DisProt. Press Ctrl+C to stop.", flush=True)
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False, server_header=False,
                                           date_header=False, ws="none", lifespan="off"))
    server.run(sockets=[sock])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

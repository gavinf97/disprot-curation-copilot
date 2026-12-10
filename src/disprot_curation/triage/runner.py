"""Resumable, capped triage of abstracts with DeepSeek or GLM, writing results to the queue.

Adapted from dome-ml-observatory-triage `llm_classify/runner.py` (same author, MIT):
- every answer is one line in an append-only JSONL events file, written as it arrives;
- an answer counts as done for the key (pmid, model, prompt_version, criteria_sha256) unless it
  is `parse_error` or `error`, so re-running the same command pays only for what is missing and
  retries failures; a changed criteria file or prompt version is a new key, never mixed with old;
- calls run in a thread pool; one failed call never loses the others;
- one run at a time per events file (an exclusive lock), because concurrent runs once paid twice
  for the same records in the DOME project.

    python -m disprot_curation.triage.runner --model deepseek-v4-flash --limit 50 --estimate
    python -m disprot_curation.triage.runner --model deepseek-v4-flash --limit 50 --max-usd 0.50 --confirm
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable

from disprot_curation import config
from disprot_curation.triage import budget as budget_mod
from disprot_curation.triage import pricing
from disprot_curation.triage.clients import ChatClient, ProviderError, model_spec
from disprot_curation.triage.parser import PARSE_ERROR, parse_reply
from disprot_curation.triage.prompts import PROMPT_VERSION, build_messages, load_criteria

ERROR = "error"
NOT_DONE = (PARSE_ERROR, ERROR)


def default_events_path() -> Path:
    return config.data_dir() / "triage" / "events.jsonl"


def now_utc() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


# ── events ────────────────────────────────────────────────────────────────────────────────────


def load_events(path: Path) -> list[dict]:
    """All events in the file. A torn last line (crash mid-write) is skipped, not fatal."""
    path = Path(path)
    if not path.is_file():
        return []
    events = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return events


def event_key(event: dict) -> tuple[str, str, str, str]:
    return (str(event.get("pmid")), event.get("model"), event.get("prompt_version"), event.get("criteria_sha256"))


def latest_results(events: Iterable[dict], model: str, criteria_sha: str,
                   prompt_version: str = PROMPT_VERSION) -> dict[str, dict]:
    """{pmid: latest completed event} for one model, prompt version and criteria hash."""
    out: dict[str, dict] = {}
    for event in events:
        if event.get("classification") in NOT_DONE:
            continue
        if (event.get("model"), event.get("prompt_version"), event.get("criteria_sha256")) == (
                model, prompt_version, criteria_sha):
            held = out.get(str(event["pmid"]))
            if held is None or event.get("timestamp", "") >= held.get("timestamp", ""):
                out[str(event["pmid"])] = event
    return out


@contextmanager
def events_lock(path: Path):
    """Exclusive lock on <events>.lock for the length of a run; a second run fails at once."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(path.name + ".lock")
    fh = open(lock_path, "a+")
    try:
        try:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except ImportError:  # not POSIX: no lock, the runner still works
            pass
        except OSError:
            raise RuntimeError(f"Another triage run holds {lock_path}. Wait for it, or check it is really gone.")
        yield
    finally:
        fh.close()


def append_event(fh, event: dict) -> None:
    fh.write(json.dumps(event, ensure_ascii=False) + "\n")
    fh.flush()
    os.fsync(fh.fileno())


# ── planning ──────────────────────────────────────────────────────────────────────────────────


@dataclass
class Plan:
    model: str
    criteria_sha256: str
    rate: pricing.Rate
    max_tokens: int
    todo: list[dict]                       # records to call
    done: dict[str, dict] = field(default_factory=dict)  # pmid -> existing completed event
    n_selected: int = 0
    prompt_tokens: int = 0
    output_tokens: int = 0
    estimated_usd: float = 0.0
    worst_case_usd: dict[str, float] = field(default_factory=dict)

    def summary(self) -> str:
        return (f"{self.n_selected} selected, {len(self.done)} already done for this model/prompt/criteria, "
                f"{len(self.todo)} to call. Estimated {self.prompt_tokens:,} prompt + {self.output_tokens:,} output "
                f"tokens = ${self.estimated_usd:.4f} at {self.rate.source} "
                f"(${self.rate.input_cache_miss}/M in, ${self.rate.output}/M out, no cache discount).")


def plan_run(records: list[dict], model: str, criteria_text: str, criteria_sha: str, events: list[dict],
             rate: pricing.Rate, max_tokens: int) -> Plan:
    """Which records still need a call, and what they should cost (errs high)."""
    done_all = latest_results(events, model, criteria_sha)
    plan = Plan(model=model, criteria_sha256=criteria_sha, rate=rate, max_tokens=max_tokens, todo=[],
                n_selected=len(records))
    out_tokens = pricing.PLANNING_OUTPUT_TOKENS[model_spec(model).provider]
    for record in records:
        pmid = str(record["pmid"])
        if pmid in done_all:
            plan.done[pmid] = done_all[pmid]
            continue
        chars = sum(len(m["content"]) for m in build_messages(record, criteria_text))
        tokens = pricing.estimate_tokens(chars)
        plan.todo.append(record)
        plan.prompt_tokens += tokens
        plan.output_tokens += out_tokens
        plan.estimated_usd += rate.cost(tokens, out_tokens)
        plan.worst_case_usd[pmid] = rate.cost(tokens, max_tokens)
    return plan


# ── running ───────────────────────────────────────────────────────────────────────────────────


def _event(run_id: str, record: dict, client, criteria_sha: str) -> dict:
    return {
        "event_id": uuid.uuid4().hex, "run_id": run_id, "pmid": str(record["pmid"]), "model": client.model,
        "provider": client.spec.provider, "served_model": None, "prompt_version": PROMPT_VERSION,
        "criteria_sha256": criteria_sha, "settings": client.settings(), "classification": ERROR, "rationale": "",
        "protein_hint": "", "organism_hint": "", "method_hint": "", "parse_fallback_used": False,
        "finish_reason": None, "prompt_tokens": 0, "completion_tokens": 0, "cache_hit_tokens": 0,
        "reasoning_tokens": 0, "cost_usd": 0.0, "latency_s": None, "raw_content": "", "error": None,
        "timestamp": None,
    }


def run_plan(plan: Plan, client, criteria_text: str, events_path: Path, run_budget: budget_mod.RunBudget | None,
             workers: int = 8, run_id: str | None = None, on_event: Callable[[dict], None] | None = None) -> dict:
    """Calls the model for every record in plan.todo, appending one event per answer.

    Stops dispatching when the budget refuses a call or the provider returns an error no retry
    can fix (bad key, unknown model, no balance). Returns counts and list-price spend.
    """
    run_id = run_id or uuid.uuid4().hex[:12]
    stop = threading.Event()
    stats = {"run_id": run_id, "called": 0, "ok": 0, "parse_error": 0, "error": 0, "skipped_budget": 0,
             "skipped_stop": 0, "cost_usd": 0.0, "fatal_error": None}

    def one(record: dict):
        pmid = str(record["pmid"])
        if stop.is_set():
            return "skipped_stop", None
        worst = plan.worst_case_usd.get(pmid, 0.0)
        if run_budget is not None and not run_budget.reserve(worst):
            stop.set()
            return "skipped_budget", None
        event = _event(run_id, record, client, plan.criteria_sha256)
        started = time.monotonic()
        cost = 0.0
        try:
            resp = client.chat(build_messages(record, criteria_text))
            reply = parse_reply(resp.content)
            cost = plan.rate.cost(resp.prompt_tokens, resp.completion_tokens, resp.cache_hit_tokens)
            event.update({
                "served_model": resp.served_model, "classification": reply.classification,
                "rationale": reply.rationale, "protein_hint": reply.protein_hint,
                "organism_hint": reply.organism_hint, "method_hint": reply.method_hint,
                "parse_fallback_used": reply.fallback_used, "finish_reason": resp.finish_reason,
                "prompt_tokens": resp.prompt_tokens, "completion_tokens": resp.completion_tokens,
                "cache_hit_tokens": resp.cache_hit_tokens, "reasoning_tokens": resp.reasoning_tokens,
                "cost_usd": round(cost, 8), "raw_content": (resp.content or "")[:4000],
            })
        except ProviderError as exc:
            event["error"] = str(exc)[:1000]
            if exc.fatal:
                stop.set()
        except Exception as exc:  # network failure after retries; recorded, retried on re-run
            event["error"] = f"{type(exc).__name__}: {exc}"[:1000]
        finally:
            if run_budget is not None:
                run_budget.settle(worst, cost)
        event["latency_s"] = round(time.monotonic() - started, 2)
        event["timestamp"] = now_utc()
        return "event", event

    events_path = Path(events_path)
    with events_lock(events_path), events_path.open("a", encoding="utf-8") as fh:
        consumed = set()

        def consume(future) -> None:
            consumed.add(future)
            kind, event = future.result()
            if kind != "event":
                stats[kind] += 1
                return
            append_event(fh, event)
            stats["called"] += 1
            stats["cost_usd"] += event["cost_usd"]
            if event["classification"] == ERROR:
                stats["error"] += 1
                if stats["fatal_error"] is None and stop.is_set():
                    stats["fatal_error"] = event["error"]
            elif event["classification"] == PARSE_ERROR:
                stats["parse_error"] += 1
            else:
                stats["ok"] += 1
            if on_event is not None:
                on_event(event)

        pool = concurrent.futures.ThreadPoolExecutor(max_workers=max(1, workers))
        futures = [pool.submit(one, record) for record in plan.todo]
        try:
            for i, future in enumerate(concurrent.futures.as_completed(futures), start=1):
                consume(future)
                if i % 50 == 0:
                    print(f"  {i}/{len(futures)} done, ${stats['cost_usd']:.4f} so far", flush=True)
        except KeyboardInterrupt:
            # Calls already in flight were paid for: wait for them and keep their answers.
            stop.set()
            pool.shutdown(wait=True, cancel_futures=True)
            for future in futures:
                if future not in consumed and future.done() and not future.cancelled():
                    consume(future)
            raise
        finally:
            pool.shutdown(wait=True)
    stats["cost_usd"] = round(stats["cost_usd"], 6)
    return stats


# ── queue triage CLI ──────────────────────────────────────────────────────────────────────────


def add_paid_run_arguments(parser: argparse.ArgumentParser) -> None:
    """Flags shared by the queue triage and the benchmark."""
    parser.add_argument("--model", required=True, help="deepseek-v4-flash | deepseek-v4-pro | glm-5.3-flash | glm-5.3")
    parser.add_argument("--estimate", action="store_true", help="print calls and estimated cost, call nothing")
    parser.add_argument("--max-usd", type=float, default=None, help="hard cap for this run, USD (required to spend)")
    parser.add_argument("--confirm", action="store_true", help="really spend, up to --max-usd")
    parser.add_argument("--price-in", type=float, default=None, help="USD per 1M prompt tokens (overrides the table)")
    parser.add_argument("--price-out", type=float, default=None, help="USD per 1M output tokens (overrides the table)")
    parser.add_argument("--workers", type=int, default=8, help="concurrent calls")
    parser.add_argument("--max-tokens", type=int, default=6000, help="output cap per call (thinking included)")
    parser.add_argument("--reasoning-effort", default="high", help="GLM only: minimal|low|medium|high|xhigh|max")
    parser.add_argument("--no-thinking", action="store_true", help="DeepSeek only: switch thinking off")
    parser.add_argument("--criteria", type=Path, default=None, help="criteria file (default criteria/TRIAGE_CRITERIA.md)")


def execute_paid_run(args, records: list[dict], events_path: Path, purpose: str,
                     on_event: Callable[[dict], None] | None = None) -> int:
    """Plans, gates, runs and logs a paid run. Shared by the queue CLI and the benchmark."""
    criteria_text, criteria_sha = load_criteria(args.criteria)
    model_spec(args.model)
    try:
        rate = pricing.rate_for(args.model, args.price_in, args.price_out)
    except pricing.UnknownPrice as exc:
        print(exc, file=sys.stderr)
        return 2
    events = load_events(events_path)
    plan = plan_run(records, args.model, criteria_text, criteria_sha, events, rate, args.max_tokens)
    print(f"Model {args.model}, prompt {PROMPT_VERSION}, criteria sha256 {criteria_sha[:12]}..., events {events_path}")
    print(plan.summary())
    if args.estimate:
        return 0
    if on_event is not None:
        for event in plan.done.values():  # answers already paid for but not yet written back
            on_event(event)
    if not plan.todo:
        print("Nothing to call.")
        return 0
    try:
        budget_mod.check_paid_run(plan.estimated_usd, args.max_usd, args.confirm)
    except budget_mod.BudgetError as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return 2
    client = ChatClient(args.model, reasoning_effort=args.reasoning_effort, disable_thinking=args.no_thinking,
                        max_tokens=args.max_tokens, workers=args.workers)
    run_id = f"{purpose}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:6]}"
    log_row = {"run_id": run_id, "purpose": purpose, "model": args.model, "n_planned": len(plan.todo),
               "estimated_usd": round(plan.estimated_usd, 6), "max_usd": args.max_usd,
               "rate_source": plan.rate.source, "events_file": str(events_path)}
    print(f"Spend logged so far (list price): ${budget_mod.total_logged_usd():.4f}. Starting run {run_id}.")
    budget_mod.log_spend({**log_row, "status": "started"})
    run_budget = budget_mod.RunBudget(args.max_usd)
    status = "finished"
    try:
        stats = run_plan(plan, client, criteria_text, events_path, run_budget, workers=args.workers, run_id=run_id,
                         on_event=on_event)
        if stats["fatal_error"]:
            status = "stopped_provider_error"
        elif stats["skipped_budget"]:
            status = "stopped_at_cap"
    except BaseException:
        stats = {"called": None, "cost_usd": run_budget.spent}
        status = "interrupted"
        raise
    finally:
        budget_mod.log_spend({**log_row, "status": status, "n_calls": stats.get("called"),
                              "list_price_usd": round(run_budget.spent, 6)})
        client.close()
    print(json.dumps({**stats, "status": status}, indent=1))
    if stats.get("parse_error") or stats.get("error"):
        print("Some answers failed; re-run the same command to retry only those.")
    return 0 if status == "finished" else 3


def main(argv: list[str] | None = None) -> int:
    from disprot_curation.intake import queue as q
    from disprot_curation.intake.pmids import read_pmids

    parser = argparse.ArgumentParser(description="Triage queued papers (title + abstract) with an LLM.")
    add_paid_run_arguments(parser)
    parser.add_argument("--stage", default="new", help="queue stage to take papers from (default new)")
    parser.add_argument("--limit", type=int, default=None, help="at most N papers, best DisTriage score first")
    parser.add_argument("--pmids", type=Path, default=None, help="only these PMIDs (text or CSV file)")
    parser.add_argument("--include-no-abstract", action="store_true",
                        help="also send papers without an abstract (the model will mostly answer undeterminable)")
    parser.add_argument("--events", type=Path, default=None, help="events file (default data/triage/events.jsonl)")
    parser.add_argument("--queue", type=Path, default=None, help="queue file (default data/queue/queue.sqlite)")
    args = parser.parse_args(argv)

    pmids = read_pmids(args.pmids) if args.pmids else None
    with q.opened(args.queue) as conn:
        records = q.select_papers(conn, stage=args.stage, limit=args.limit, pmids=pmids,
                                  require_abstract=not args.include_no_abstract)
        if not args.include_no_abstract:
            if pmids is None:
                n_missing = conn.execute("SELECT COUNT(*) FROM papers WHERE stage = ? AND COALESCE(abstract, '') = ''",
                                         (args.stage,)).fetchone()[0]
            else:
                n_missing = sum(1 for r in q.select_papers(conn, stage=args.stage, pmids=pmids) if not r.get("abstract"))
            if n_missing:
                print(f"{n_missing} papers at stage {args.stage!r} have no abstract and are left out "
                      "(fill them with: python -m disprot_curation.intake.distriage --epmc-fill ...).")
        pending: list[dict] = []

        def write_back(event: dict) -> None:
            q.set_triage(conn, event)
            pending.append(event)
            if len(pending) >= 25:
                conn.commit()
                pending.clear()

        code = execute_paid_run(args, records, args.events or default_events_path(), "queue", on_event=write_back)
        conn.commit()
        print("Queue stages:", json.dumps(q.stage_counts(conn)))
    return code


if __name__ == "__main__":
    sys.exit(main())

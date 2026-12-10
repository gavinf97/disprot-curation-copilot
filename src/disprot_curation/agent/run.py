"""Run the curation skill unattended on one or more papers, with Claude Code (`claude -p`).

Each paper gets its own folder, data/runs/<run_id>/<pmid>/, holding the paper text, the agent's
output, the checked drafts and run.json (model, cost, time, tokens). Runs resume: a paper with
a finished run.json is skipped unless --force. A batch stops when the provider refuses the
account (HTTP 401, 402, 403 or 429), since every later paper would fail the same way.

Providers:
  claude    the curator's own Claude Code login (subscription, or a token from
            `claude setup-token` in CLAUDE_CODE_OAUTH_TOKEN). Model: opus, sonnet, ...
  deepseek  DeepSeek's Anthropic-compatible endpoint, DEEPSEEK_API_KEY. Open-access text only.
  zai       Z.ai's Anthropic-compatible endpoint, ZAI_API_KEY. Open-access text only.

The agent may read only its folder and the skill, may run only the skill's scripts, and has no
web access. Third-party runs use an empty Claude configuration folder, so no Claude login can
reach another provider.

    python -m disprot_curation.agent.run --run-id trial --provider claude --model opus --pmid 12345678
    python -m disprot_curation.agent.run --run-id dev-ds --provider deepseek --model deepseek-v4-pro \
        --pmids-file benchmarks/splits/curation_dev.csv --max-papers 5 --confirm
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from disprot_curation import config
from disprot_curation.agent.postprocess import SKILL_DIR, postprocess, skill_sha256
from disprot_curation.papers.fetch import prepare, prepare_closed_book

SCHEMA = SKILL_DIR / "references" / "skill_output.schema.json"
RUN_SCRIPT = SKILL_DIR / "scripts" / "run"
PROVIDERS = {
    "claude": {"base_url": None, "key_env": None},
    "deepseek": {"base_url": "https://api.deepseek.com/anthropic", "key_env": "DEEPSEEK_API_KEY"},
    "zai": {"base_url": "https://api.z.ai/api/anthropic", "key_env": "ZAI_API_KEY"},
}
# Never passed to the agent's environment.
SECRETS = ("DISPROT_SNAPSHOT_MONGO_URI", "DEEPSEEK_API_KEY", "ZAI_API_KEY", "ANTHROPIC_API_KEY",
           "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "OPENAI_API_KEY", "GITHUB_TOKEN", "GH_TOKEN")
# Variables a parent Claude Code session sets; a nested run must not inherit them.
PARENT_SESSION = ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SSE_PORT", "CLAUDE_AGENT_SDK_VERSION")
# Anything else in the curator's shell that looks like a credential is dropped too (cloud keys,
# Hugging Face tokens, database URLs). Only the curator's own Claude token for unattended runs stays.
SECRET_NAME = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIALS?|_URI|_URL|_DSN)$|MONGO|DATABASE", re.I)
KEEP = ("CLAUDE_CODE_OAUTH_TOKEN",)

PROMPT = """Curate PubMed paper {pmid} for DisProt.

Read {skill}/SKILL.md first and follow it. Run its scripts as {run} <name> [options].
The paper text is already saved in ./main.txt and its metadata in ./paper.json (text source: {source}).
Work only in the current folder. Write ./output.json, validate it with {run} validate_output output.json,
and return its content as your structured output."""

CLOSED_BOOK_PROMPT = """This is a closed-book test of what you remember. You do NOT have the paper.

PubMed paper {pmid}: "{title}" ({journal}, {year}).
From memory only, give the DisProt annotations this paper supports, in the output schema:
proteins with UniProt accessions, regions in UniProt numbering (frame "uniprot"), IDPO or GO
terms, ECO evidence codes, and statements as you remember them (they will not be checked
against the paper). Do not use any tools. If you do not know the paper, give verdict
"needs_full_text" with no annotations."""


DEFAULT_MAX_USD = 2.0  # per run, for paid providers; raise it with --max-usd for a large batch

# Provider answers after which every later paper would fail the same way: the batch stops, and the
# same command run again later does only the papers that did not finish.
ACCOUNT_ERRORS = {
    401: "the API key was refused",
    402: "the account has no credit left",
    403: "the account may not use this model",
    429: "a rate or usage limit was reached (some providers also answer 429 for an empty balance)",
}


def is_deepseek_peak(when: dt.datetime) -> bool:
    """DeepSeek charges double 01:00-04:00 and 06:00-10:00 UTC, Monday to Friday."""
    when = when.astimezone(dt.timezone.utc)
    return when.weekday() < 5 and (1 <= when.hour < 4 or 6 <= when.hour < 10)


def provider_cost(provider: str, model: str, usage: dict, started: dt.datetime) -> dict:
    """Cost of a third-party run from its token counts and the provider's list price."""
    from disprot_curation.triage.pricing import PRICES, PRICES_AS_OF

    entry = PRICES.get(model)
    if not entry:
        return {"total_cost_usd": None, "price_basis": f"no listed price for {model}"}
    rate = "peak" if provider == "deepseek" and is_deepseek_peak(started) else "off_peak" if "off_peak" in entry else "list"
    table = entry[rate]
    miss = int(usage.get("input_tokens") or 0) + int(usage.get("cache_creation_input_tokens") or 0)
    hit = int(usage.get("cache_read_input_tokens") or 0)
    out = int(usage.get("output_tokens") or 0)
    cost = (miss * table["input_cache_miss"] + hit * table["input_cache_hit"] + out * table["output"]) / 1e6
    return {"total_cost_usd": round(cost, 4), "price_basis": f"{entry['source']}, {rate} rate as of {PRICES_AS_OF}"}


def find_claude() -> str:
    """The `claude` command: on PATH, or bundled with the VS Code extension."""
    found = shutil.which("claude")
    if found:
        return found
    for ext in sorted(Path.home().glob(".vscode/extensions/anthropic.claude-code-*/resources/native-binary/claude"), reverse=True):
        return str(ext)
    raise SystemExit("Claude Code (`claude`) was not found. Install it and sign in: https://claude.com/claude-code")


def agent_env(provider: str, model: str, isolated_config: Path | None) -> dict:
    env = {k: v for k, v in os.environ.items()
           if k not in SECRETS and k not in PARENT_SESSION and (k in KEEP or not SECRET_NAME.search(k))}
    venv_bin = Path(sys.executable).parent
    env["PATH"] = f"{venv_bin}{os.pathsep}{env.get('PATH', '')}"
    env["DISPROT_PY"] = sys.executable
    env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
    spec = PROVIDERS[provider]
    if spec["base_url"]:
        key = os.environ.get(spec["key_env"])
        if not key:
            raise SystemExit(f"{spec['key_env']} is not set (see .env.example).")
        env.pop("CLAUDE_CODE_OAUTH_TOKEN", None)
        env["CLAUDE_CONFIG_DIR"] = str(isolated_config)
        env["ANTHROPIC_BASE_URL"] = spec["base_url"]
        env["ANTHROPIC_AUTH_TOKEN"] = key
        env["ANTHROPIC_MODEL"] = model
        env["ANTHROPIC_DEFAULT_OPUS_MODEL"] = model
        env["ANTHROPIC_DEFAULT_SONNET_MODEL"] = model
        env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] = model
        env["API_TIMEOUT_MS"] = "600000"
    return env


def claude_command(claude: str, prompt: str, model: str, closed_book: bool) -> list[str]:
    # Claude Code validates --json-schema with a draft-07 validator: drop the 2020-12 header.
    schema = {k: v for k, v in json.loads(SCHEMA.read_text()).items() if k not in ("$schema", "$id")}
    schema = json.dumps(schema)
    cmd = [claude, "-p", prompt, "--output-format", "json", "--json-schema", schema,
           "--model", model, "--no-session-persistence", "--strict-mcp-config",
           "--setting-sources", "project", "--disable-slash-commands"]
    if closed_book:
        return cmd + ["--tools", ""]
    skill = str(SKILL_DIR)
    return cmd + [
        "--tools", "Read,Write,Edit,Bash,Grep,Glob",
        "--allowedTools", "Read(./**)", f"Read(/{skill}/**)", "Write(./**)", "Edit(./**)",
        "Grep", "Glob", f"Bash({RUN_SCRIPT} *)",
        "--disallowedTools", "WebFetch", "WebSearch",
        "--permission-mode", "default",
    ]


def run_paper(pmid: str, run_id: str, provider: str, model: str, claude: str, closed_book: bool,
              timeout: int, force: bool) -> dict:
    work = config.runs_dir() / run_id / pmid
    run_json = work / "run.json"
    if run_json.exists() and not force:
        previous = json.loads(run_json.read_text())
        if previous.get("exit_status") in ("ok", "skipped_licence"):
            return {**previous, "resumed": True}
    work.mkdir(parents=True, exist_ok=True)
    started = dt.datetime.now(dt.timezone.utc)
    meta = {"pmid": pmid, "run_id": run_id, "provider": provider, "model": model,
            "mode": "closed_book" if closed_book else "normal", "started_at": started.isoformat(timespec="seconds")}

    try:
        # A closed-book run uses only the citation: fetching the text would only add ways to fail.
        paper = prepare_closed_book(pmid, work) if closed_book else prepare(pmid, work, force=force)
    except Exception as exc:  # Europe PMC down, a bad record...: this paper fails, the batch goes on
        meta.update(exit_status="fetch_error", note=f"{type(exc).__name__}: {exc}"[:500])
        run_json.write_text(json.dumps(meta, indent=2) + "\n")
        return meta
    if closed_book:
        (work / "main.txt").unlink(missing_ok=True)  # left by an earlier run in this folder: quotes must not verify
    elif provider != "claude" and not paper.get("third_party_models_allowed"):
        meta.update(exit_status="skipped_licence", note="Full text is not open access: only a Claude run may read it.")
        run_json.write_text(json.dumps(meta, indent=2) + "\n")
        return meta
    if not closed_book and paper.get("text_source") == "none":
        meta.update(exit_status="no_text")
        run_json.write_text(json.dumps(meta, indent=2) + "\n")
        return meta

    meta["skill_sha256"] = skill_sha256()  # before the agent starts: the version it actually read
    prompt = (CLOSED_BOOK_PROMPT if closed_book else PROMPT).format(
        pmid=pmid, skill=SKILL_DIR, run=RUN_SCRIPT, source=paper.get("text_source"),
        title=paper.get("title") or "", journal=paper.get("journal") or "", year=paper.get("year") or "")
    with tempfile.TemporaryDirectory(prefix="disprot-agent-config-") as isolated:
        env = agent_env(provider, model, Path(isolated))
        version = subprocess.run([claude, "--version"], capture_output=True, text=True, env=env).stdout.strip()
        meta["harness"] = f"claude-code {version.split()[0] if version else 'unknown'}"
        t0 = time.monotonic()
        try:
            proc = subprocess.run(claude_command(claude, prompt, model, closed_book), cwd=work, env=env,
                                  capture_output=True, text=True, timeout=timeout)
            stdout, stderr, code = proc.stdout, proc.stderr, proc.returncode
        except subprocess.TimeoutExpired as exc:
            stdout, stderr, code = exc.stdout or "", f"timeout after {timeout} s", -1
            stdout = stdout.decode() if isinstance(stdout, bytes) else stdout
    meta["wall_seconds"] = round(time.monotonic() - t0, 1)
    (work / "agent_stderr.txt").write_text(stderr or "")
    try:
        result = json.loads(stdout.strip().splitlines()[-1]) if stdout.strip() else {}
    except (ValueError, IndexError):
        result = {}
    (work / "agent_result.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    for key in ("total_cost_usd", "duration_ms", "num_turns", "usage", "session_id", "subtype", "is_error",
                "terminal_reason", "api_error_status"):
        if key in result:
            meta[key] = result[key]
    if provider == "claude":
        meta["billing"] = "Claude login (subscription or token); total_cost_usd is Claude Code's API-price equivalent"
    elif "total_cost_usd" in meta:
        # Claude Code prices every model at Anthropic's rates; replace with the provider's list price.
        meta["claude_code_cost_usd"] = meta.pop("total_cost_usd")
        meta.update(provider_cost(provider, model, meta.get("usage") or {}, started))
    structured = result.get("structured_output")
    if isinstance(structured, dict):
        (work / "output.json").write_text(json.dumps(structured, indent=2, ensure_ascii=False) + "\n")
    if not (work / "output.json").exists():
        meta.update(exit_status="no_output", returncode=code, error=(result.get("result") or stderr or "")[-2000:])
        run_json.write_text(json.dumps(meta, indent=2) + "\n")
        return meta
    try:
        summary = postprocess(work, meta)
        meta.update(exit_status="ok", verdict=summary["verdict"], drafts=summary["drafts"],
                    blocked=summary["blocked"], quotes_checked=summary["quotes_checked"],
                    quotes_found=summary["quotes_found"], paper_blocking=summary["paper_blocking"])
    except Exception as exc:  # noqa: BLE001 - recorded, so the run can continue with other papers
        meta.update(exit_status="postprocess_failed", error=str(exc))
    meta["finished_at"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    run_json.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n")
    return meta


def read_pmids(args) -> list[str]:
    pmids = list(args.pmid or [])
    if args.pmids_file:
        with open(args.pmids_file, newline="") as fh:
            first = fh.readline()
            fh.seek(0)
            if "pmid" in first.lower().split(","):
                pmids += [row["pmid"].strip() for row in csv.DictReader(fh) if row.get("pmid", "").strip()]
            else:
                pmids += [line.strip() for line in fh if line.strip().isdigit()]
    seen, ordered = set(), []
    for p in pmids:
        if p not in seen:
            seen.add(p)
            ordered.append(p)
    return ordered


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the disprot-curate skill headless on papers.")
    parser.add_argument("--run-id", required=True, help="Folder name under data/runs/")
    parser.add_argument("--pmid", action="append", help="Repeatable")
    parser.add_argument("--pmids-file", help="CSV with a pmid column, or one PMID per line")
    parser.add_argument("--provider", choices=sorted(PROVIDERS), default="claude")
    parser.add_argument("--model", default="opus", help="claude: opus, sonnet, ...; deepseek: deepseek-v4-pro, ...; zai: glm-5.3, ...")
    parser.add_argument("--closed-book", action="store_true", help="No paper text and no tools (memorisation baseline)")
    parser.add_argument("--max-papers", type=int, help="Stop after this many papers")
    parser.add_argument("--timeout", type=int, default=1800, help="Seconds per paper")
    parser.add_argument("--force", action="store_true", help="Run again even if a paper has finished")
    parser.add_argument("--confirm", action="store_true", help="Needed for more than 3 papers")
    parser.add_argument("--max-usd", type=float,
                        help="Stop before the next paper once this run's papers have cost this much, "
                             f"finished papers included (default ${DEFAULT_MAX_USD:g} for deepseek and zai; "
                             "none for claude, whose cost is only Claude Code's estimate)")
    args = parser.parse_args(argv)
    pmids = read_pmids(args)[: args.max_papers]
    if not pmids:
        parser.error("no PMIDs given")
    if len(pmids) > 3 and not args.confirm:
        print(f"{len(pmids)} papers with {args.provider}/{args.model}. Each paper is a full agent run "
              "(minutes, and usage on your plan or API account). Add --confirm to go ahead.")
        return 2
    cap = args.max_usd if args.max_usd is not None else (None if args.provider == "claude" else DEFAULT_MAX_USD)
    claude = find_claude()
    totals = {"papers": 0, "ok": 0, "cost_usd": 0.0}
    for pmid in pmids:
        if cap is not None and totals["cost_usd"] >= cap:  # checked between papers: the last one can go a little over
            totals["stopped"] = f"spending cap ${cap:g} reached before {pmid}"
            break
        try:
            meta = run_paper(pmid, args.run_id, args.provider, args.model, claude, args.closed_book, args.timeout,
                             args.force)
        except Exception as exc:  # never let one paper stop the batch; the scorer counts it as failed
            meta = {"pmid": pmid, "exit_status": "error", "note": f"{type(exc).__name__}: {exc}"[:500]}
            work = config.runs_dir() / args.run_id / pmid
            work.mkdir(parents=True, exist_ok=True)
            (work / "run.json").write_text(json.dumps({"run_id": args.run_id, "provider": args.provider,
                                                       "model": args.model, **meta}, indent=2) + "\n")
        totals["papers"] += 1
        totals["ok"] += meta.get("exit_status") == "ok"
        totals["cost_usd"] += float(meta.get("total_cost_usd") or 0)
        print(json.dumps({k: meta.get(k) for k in ("pmid", "exit_status", "verdict", "drafts", "blocked",
                                                     "quotes_found", "quotes_checked", "num_turns",
                                                     "total_cost_usd", "wall_seconds", "resumed")}), flush=True)
        status = meta.get("api_error_status")
        if status in ACCOUNT_ERRORS and meta.get("exit_status") != "ok":
            totals["stopped"] = (f"{args.provider} answered HTTP {status} at {pmid}: {ACCOUNT_ERRORS[status]}. "
                                 "The remaining papers were not started; run the same command again once "
                                 "this is fixed, and only unfinished papers will run.")
            break
    print(json.dumps(totals))
    return 0


if __name__ == "__main__":
    sys.exit(main())

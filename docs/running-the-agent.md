# Running the curation agent

The agent is a Claude Code skill. It reads one paper and drafts DisProt annotations; you then
check them in the review app. It runs on your own computer under your own Claude account.

## Once

1. Install [Claude Code](https://claude.com/claude-code) and sign in with your own Claude account
   (Pro or higher includes it).
2. Install this project and build the local DisProt copy (see the [README](../README.md)).

## One paper, interactively

Open a terminal in the project folder, start `claude`, and type:

    /disprot-curate 12345678

The agent fetches the paper (open-access full text from Europe PMC, otherwise the abstract),
works through it, and writes `output.json` in `data/runs/manual/12345678/`. It asks before running
anything it is not sure about.

**Papers that are not open access.** Download the PDF yourself, through your library access,
and save it as `data/papers/inbox/<PMID>.pdf` before starting. One paper at a time: publisher
licences forbid bulk downloading.

## Many papers, unattended

    disprot-curation agent-run --run-id my-batch --pmids-file my_pmids.txt --confirm

Each paper runs in its own folder, `data/runs/my-batch/<PMID>/`, and a stopped batch resumes
where it left off: run the same command again and only the papers that did not finish run. A
batch stops by itself when the provider refuses the account (HTTP 401, 402, 403 or 429: a key
refused, no credit left, a rate limit), since every later paper would fail the same way. In this
mode the agent:

- reads only that folder and the skill;
- runs only the skill's own scripts;
- has no web access, and never sees DisProt's existing annotations;
- returns its result, which code then checks again (quotes, residue numbers, terms) and compares
  with DisProt.

To run without being signed in interactively (for example on a server), create a token with
`claude setup-token` and put it in `.env` as `CLAUDE_CODE_OAUTH_TOKEN`. Keep it to yourself: it
is your account.

In the [trials](reports/harness-trials.md) Opus took from under a minute to about three minutes
a paper. On a subscription a paper costs no money, but it uses part of your plan's usage limits;
at API prices the same tokens would have cost $0.40 to $1.70 a paper.

## Cheaper models

The same skill can run on DeepSeek or GLM (Z.ai) through their Anthropic-compatible endpoints:

    disprot-curation agent-run --run-id ds-test --provider deepseek --model deepseek-v4-pro --pmid 12345678

These runs use the provider's API key from `.env`, never your Claude login, and only papers that
are open access are sent to them.

They cost money. In the [trials](reports/harness-trials.md) a paper cost about $0.02 with
DeepSeek V4 Flash, $0.05 with GLM 5.3 Flash and $0.07 with DeepSeek V4 Pro. DeepSeek charges
double from 01:00 to 04:00 and from 06:00 to 10:00 UTC on weekdays. A run stops between papers
once it has cost $2; set another limit with `--max-usd`.

## What a run leaves behind

| File | What it is |
|---|---|
| `main.txt`, `paper.json`, `paper.pdf` | the paper text the agent read, its metadata, the PDF if any |
| `output.json` | the agent's answer |
| `checks.json` | the code's checks on that answer |
| `drafts.jsonl` | one draft annotation per line, for the review app |
| `run.json` | model, time, turns, tokens and cost |

# Rules for agents and contributors

This repository is **public**. It works beside DisProt and must never change DisProt.

## 1. DisProt's database is read-only, and only through one door

- Never rely on the database server's own permissions to keep this project read-only. So:
  - never import or install a MongoDB driver (pymongo, motor, mongoengine, ...);
  - never run any MongoDB program except `mongoexport`, and only through
    `src/disprot_curation/snapshot/export_moros.py`, whose collection list is fixed in
    `src/disprot_curation/safety.py`;
  - never connect to any other database on that server (APICURON, DOME, PED, the DisProt dev copy).
- Everything else reads the local snapshot files through `snapshot/reader.py`, which opens them
  read-only.
- Do not run the export more than needed (it reads ~40 MB from a production server). Use the
  existing snapshot in `data/snapshot/`.
- Hand-off to DisProt is an export **file** (`handoff/`). There is no code that sends data to
  DisProt, and none may be added without the DisProt developer's agreement and an allowlisted
  **dev** URL.

`tests/test_safety.py` enforces most of this. Never weaken or skip it.

## 2. Nothing private in git

Never commit: `data/` (snapshots, papers, PDFs, runs), `private/`, `.env`, the lab server
address, curator names, ORCIDs or emails, anything derived from **unreleased** DisProt regions
(the curator snapshot), the lead curator's datasets, or meeting notes. Public benchmark files
use only the public release (`data/snapshot/public.sqlite`).

## 3. Models and money

- Paid model calls (DeepSeek, Z.ai/GLM, Anthropic API) need a cost estimate and a hard cap
  (`triage/budget.py`). Abstracts may go to any provider; full text that is not open access goes
  only to the curator's own Claude session, never to DeepSeek or Z.ai.
- The app never offers a "log in with Claude" button and never shares one person's Claude
  credentials. Each curator runs Claude Code under their own login (`claude setup-token` for
  scripts).

## 4. Curation integrity

- Every statement is a verbatim quote from the saved paper text, checked by code.
- Residue numbers are mapped to UniProt by code (`coords/`), never shifted silently. Missing
  residues come from SIFTS, not from the model.
- No disorder predictor or AlphaFold confidence is used to set or suggest boundaries (CAID uses
  DisProt as ground truth).
- The agent never sees DisProt's existing annotations while drafting (that would leak the
  benchmark answer). Novelty is computed afterwards by code.
- Nothing is applied to DisProt automatically. The review-existing mode only suggests.

## 5. Working

- Python 3.10+, package in `src/disprot_curation`, tests with `pytest` (network tests are marked
  `network` and skipped unless `DISPROT_CURATION_NETWORK_TESTS=1`).
- Public APIs only (see `safety.PUBLIC_HOSTS`), with `config.USER_AGENT`, polite rates, no
  personal details in requests.
- Write plain, short documentation for curators; keep one copy of each fact.

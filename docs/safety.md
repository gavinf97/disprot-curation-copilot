# How this project keeps DisProt safe

This project works beside DisProt. It must never change DisProt's data, leak anything private,
or let an AI suggestion into DisProt without a curator's decision. Each rule below is enforced
by code or by a test, not only by good intentions.

## 1. DisProt's database is only ever read, and only through one door

| Rule | How it is enforced |
|---|---|
| No database driver anywhere in the project | `tests/test_safety.py` fails if any file imports `pymongo`, `motor`, `mongoengine`, `bson` or `mongomock`, or if one is declared as a dependency |
| The only program that touches the server is `mongoexport`, which can only read | Called only from `snapshot/export_moros.py`; the test fails if code names any other MongoDB program |
| Only a fixed list of collections and fields is exported | `safety.EXPORT_PLAN`; accounts and keys (`users`, `api_keys`, ...) are refused even if asked for |
| Only the live DisProt database is read, never the dev copy or other projects on the same server | `safety.check_uri` refuses any other database name |
| Nothing runs by accident | The export prints its plan and stops unless given `--run`; a test checks that no program starts without it |
| The server address never appears in output or in git | The connection string lives in the git-ignored `.env`; output masks it; a test searches every tracked file for the host |

Everything else (triage, the curation agent, the review app, the benchmarks) reads a **local
SQLite snapshot**, opened read-only. Curators never need the lab network.

There are two snapshots with the same layout:

- **public**: built from the public DisProt API by anyone
  (`python -m disprot_curation.snapshot.public_api`, then `snapshot.build public`). All
  benchmarks and all published numbers use only this one.
- **curator**: built from the read-only export by a DisProt maintainer. It includes unreleased
  work, so it stays on that machine and nothing derived from it is committed.

## 2. Nothing private goes into git

`.gitignore` keeps out `data/` (snapshots, papers, PDFs, model runs), `private/`, `.env` and key
files. The tests also fail if git tracks any PDF, any file under `data/` or `private/`, or any
private network address.

## 3. Hand-off is a file, and a curator decides

- The review app and the export only write files on the curator's machine. There is no code that
  sends anything to DisProt. Adding one needs the DisProt developer's agreement and a dev-only URL.
- A draft can be accepted only after the curator has opened its supporting quote, and only when
  no blocking check is left unresolved (unchecked residue numbering, a quote not found in the
  paper, a term not on the curation interface).
- Every exported record carries its AI provenance (tool, model, run, quote and coordinate checks,
  reviewing curator), so DisProt and CAID can tell AI-assisted annotations apart.
- Review-existing mode only suggests. Each suggestion is pinned to a hash of the human annotation
  it targets, so it goes stale if that annotation changes.

## 4. Models, money and copyright

- Paid model calls need an estimate first, a hard spending cap and an explicit `--confirm`
  (`triage/budget.py`). Every call is logged.
- Abstracts and open-access full text may go to any model provider. Full text that is not open
  access goes only to the curator's own Claude session, never to DeepSeek or Z.ai.
- Papers that are not open access are added one at a time by the curator, from their own library
  access, into a local inbox. The project does not bulk-download from publishers.
- The app never offers a "log in with Claude" button and never shares anyone's Claude
  credentials. Each curator runs Claude Code under their own login.

## 5. Honest benchmarks

- The curation agent never sees DisProt's existing annotations while drafting; comparison with
  DisProt happens afterwards, in code.
- Benchmark splits are frozen files of public PMIDs with a manifest (source release, seed,
  checksums). See [benchmarking.md](benchmarking.md).

## Checking it yourself

```bash
.venv/bin/python -m pytest -q tests/test_safety.py
```

Run it after `git add`: the checks on tracked files look at what git is about to publish.

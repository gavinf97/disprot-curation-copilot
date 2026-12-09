# Architecture

The copilot is a set of small steps that pass JSON files and local SQLite databases to each
other. No step holds a database connection to DisProt; all of them read a local snapshot.

## Pipeline

| Step | Module | Reads | Writes |
|---|---|---|---|
| 0. Snapshot | `snapshot/` | public DisProt API, or a read-only export (maintainers) | `data/snapshot/{public,curator}.sqlite` |
| 1. Intake | `intake/` | DisTriage weekly JSON (`triage.sibils.org`), PMID lists, Europe PMC | `data/queue/queue.sqlite` (table `papers`) |
| 2. LLM triage | `triage/` | title, journal, year, abstract; `criteria/TRIAGE_CRITERIA.md` | labels in the queue; append-only event log |
| 3. Paper text | `papers/`, skill `scripts/fetch_paper.py` | Europe PMC full-text XML (open access) or `data/papers/inbox/<PMID>.pdf` | `main.txt` with section or page marks |
| 4. Curation agent | `skill/disprot-curate/`, `agent/` | the paper text, UniProt, SIFTS, the vocabulary | `drafts.jsonl` per paper |
| 5. Checks | `agent/postprocess.py`, `coords/` | the agent's output | quote, coordinate and term checks; novelty against the snapshot |
| 6. Review | `review/` | drafts, the snapshot, the paper | append-only decisions in `data/review/review.sqlite` |
| 7. Hand-off | `handoff/` | accepted and edited drafts | `data/exports/<time>/external_submissions.jsonl`, a TSV and a manifest |
| Review-existing | `audit/` | human regions + blind agent drafts for the same paper | `suggestions.jsonl` |
| Benchmarks | `bench/`, `triage/benchmark.py`, `coords/validate.py`, `audit/history.py` | frozen splits in `benchmarks/splits/`, public snapshot | `benchmarks/results/` |

## Data contracts

JSON Schemas in `skill/disprot-curate/references/`:

- `skill_output.schema.json`: what the agent returns for one paper (verdict, proteins,
  annotations as the paper states them, quotes).
- `draft.schema.json`: one draft annotation after the code checks, with DisProt's own field names
  in `region`, plus `provenance`, `checks`, `novelty` and `review`.
- `suggestion.schema.json`: one review-existing suggestion, pinned to the human region it targets
  by a hash.
- `handoff/external_submission.schema.json`: one exported record, in the shape of DisProt's
  existing external-submission intake, with an added `ai_provenance` object.

## The curation agent

The agent is a Claude Code skill (`skill/disprot-curate/SKILL.md`). It reads one paper and
returns annotations; small scripts do everything that must be exact:

| Script | Job |
|---|---|
| `fetch_paper.py` | Save the paper text with section or page marks |
| `resolve_protein.py` | UniProt candidates for a protein name (Swiss-Prot first) |
| `map_coordinates.py` | Residue numbers from the paper's frame to UniProt, checked against named residues |
| `pdb_missing.py` | Unobserved residues of a PDB entry in UniProt numbering (SIFTS) |
| `search_terms.py` | IDPO, ECO and GO terms from DisProt's curation vocabulary |
| `check_quotes.py` | Every statement must appear word for word in the saved text |
| `validate_output.py` | Schema, lengths, vocabulary and quotes, before the agent finishes |

The agent never sees DisProt's existing annotations. After it finishes, `agent/postprocess.py`
re-runs every check itself (it does not trust the agent's own report), maps coordinates, and
labels each draft against the snapshot: new protein, new region, new term on an existing
region, new evidence, duplicate or conflict.

It runs three ways, all with the same skill:

1. interactively in Claude Code: `/disprot-curate <PMID>`;
2. unattended: `agent/run.py` calls `claude -p` in a per-paper folder, with tools limited to
   reading files and running the skill's scripts, under the curator's own Claude login;
3. on a cheaper model through the same harness, by pointing Claude Code at DeepSeek's or Z.ai's
   Anthropic-compatible endpoint (only for open-access text).

## Folders

```
src/disprot_curation/   Python package (one sub-package per step above)
skill/disprot-curate/   the Claude Code skill: SKILL.md, references/, scripts/
.claude/skills/         link to the skill so Claude Code finds it in this folder
criteria/               triage criteria (agreed with the DisProt curators)
benchmarks/             frozen splits and results (public data only)
docs/                   documentation and reports
data/                   git-ignored: snapshots, queue, papers, runs, review log, exports
private/                git-ignored: anything not for publication
```

# DisProt curation copilot

AI-assisted curation for [DisProt](https://disprot.org), the database of intrinsically
disordered proteins. It takes the papers that the SIBiLS DisTriage service flags each week, sorts
them again with a cheap language model, lets a Claude agent draft DisProt annotations from each
paper, and gives a curator a simple page to check, fix and approve them. Approved annotations
leave as a file in DisProt's own submission format; a DisProt curator imports and validates
them in the usual way.

A second mode reads annotations that community curators have already made and suggests
additions and fixes, each backed by a quote from the paper. It never changes the human work.

> **Status: early development.** Nothing here writes to DisProt. See [docs/safety.md](docs/safety.md).

## How it fits together

```
DisTriage weekly list (SIBiLS) ─▶ intake ─▶ LLM triage (abstract only, DeepSeek or GLM)
                                            + structure signal (PDBe and SIFTS, in code)
                                                  │
                         paper text: Europe PMC open-access XML (NCBI PMC's copy if Europe
                         PMC fails), or a PDF the curator adds
                                                  │
                                                  ▼
                         curation agent (Claude Code skill, curator's own login)
                         protein, region, IDPO/GO term, ECO evidence, verbatim statement
                         residue numbers mapped to UniProt by code, quotes checked by code
                                                  │
                                                  ▼
                         review app (paper beside the draft annotations; accept, edit, reject)
                                                  │
                                                  ▼
                         export file in DisProt's external-submission format ─▶ DisProt curator
```

Every step reads a local, read-only copy of DisProt (the *snapshot*), never the live database.

## Quick start

Needs Python 3.10 or later. For the curation agent, also [Claude Code](https://claude.com/claude-code)
signed in with your own account.

```bash
python -m venv .venv && .venv/bin/pip install -e '.[dev]'

# A local copy of the current public DisProt release, and the ontologies
.venv/bin/python -m disprot_curation.snapshot.public_api
.venv/bin/python -m disprot_curation.snapshot.build public --raw data/snapshot/raw/public-current
.venv/bin/python -m disprot_curation.ontology

.venv/bin/python -m pytest -q
```

Then:

| Task | Command |
|---|---|
| Pull this week's DisTriage list | `disprot-curation intake-distriage --weeks latest` |
| Re-triage it with a cheap model (asks for a spending cap) | `disprot-curation triage --help` |
| Draft annotations for one paper, interactively | in Claude Code, in this folder: `/disprot-curate 12345678` |
| Draft annotations for a list of papers, unattended | `disprot-curation agent-run --help` |
| Open the review app | `disprot-curation review` (or `docker compose up --build`), then <http://127.0.0.1:8765> |
| Export approved annotations | `disprot-curation export` |
| Find public regions left in a paper's numbering | `disprot-curation statement-residues` |

`disprot-curation --help` lists every command.

## Documentation

- [docs/architecture.md](docs/architecture.md): components, data formats and folders
- [docs/safety.md](docs/safety.md): how DisProt and private data are protected
- [docs/triage.md](docs/triage.md): intake, the LLM triage layer and the structure signal
- [docs/running-the-agent.md](docs/running-the-agent.md): running the curation agent, with Claude
  or a cheaper model
- [docs/review-app.md](docs/review-app.md): the review app and the export
- [docs/benchmarking.md](docs/benchmarking.md): how triage, residue mapping, curation and
  review-existing mode are measured
- [skill/disprot-curate/SKILL.md](skill/disprot-curate/SKILL.md): what the curation agent does,
  step by step
- [docs/reports/](docs/reports/README.md): literature access and licensing, questions for the
  DisProt team, the triage benchmark, the curation trials and development-split runs, and checks
  of the public release
- [AGENTS.md](AGENTS.md): rules for anyone (person or AI agent) changing this repository

## Licence

Code: MIT. DisProt data are [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The full
snapshot is built locally from the public API and never committed; the benchmark files in
`benchmarks/` hold small extracts of the public release (PMIDs, region ids, coordinates and terms),
credited to DisProt (Aspromonte et al., *Nucleic Acids Research* 2024,
[doi:10.1093/nar/gkad928](https://doi.org/10.1093/nar/gkad928)). The agent follows DisProt's published curation guidelines:
Quaglia et al., "Best practices for the manual curation of intrinsically disordered proteins in
DisProt", *Database* 2024, [doi:10.1093/database/baae009](https://doi.org/10.1093/database/baae009).

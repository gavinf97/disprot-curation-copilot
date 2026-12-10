# Reports

| Report | What it answers |
|---|---|
| [literature-access.md](literature-access.md) | How many of DisProt's papers the agent can read, and the routes for the rest |
| [disprot-questions.md](disprot-questions.md) | Questions and suggested fixes for the DisProt team |
| [distriage-crossref.md](distriage-crossref.md) | DisTriage's weekly lists compared with the public DisProt release |
| [triage-benchmark.md](triage-benchmark.md) | DisTriage alone vs DisTriage plus a cheap-model second triage layer |
| [coordinate-validation.md](coordinate-validation.md) | How often SIFTS reproduces DisProt's missing-residue regions |
| [harness-trials.md](harness-trials.md) | First runs of the curation skill, unattended, on DeepSeek, GLM and Claude Opus |
| [curation-dev.md](curation-dev.md) | The curation agent on the 40-paper development split: scores, errors, how much two identical runs differ, questions for curators |
| [uniprot-inactive-accessions.csv](uniprot-inactive-accessions.csv) | Public DisProt entries filed under UniProt accessions that are no longer active |
| [statement-residue-check.csv](statement-residue-check.csv) | Public regions whose boundaries look like a paper's numbering on a sequence that starts elsewhere |

All figures come from public data (the public DisProt release, Europe PMC, UniProt, PDBe,
DisTriage's public files). The way each benchmark is run is in [../benchmarking.md](../benchmarking.md).

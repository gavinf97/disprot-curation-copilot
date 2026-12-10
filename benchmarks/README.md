# benchmarks/

Frozen benchmark inputs and their results. Public data only: everything here comes from the
public DisProt release, Europe PMC and DisTriage's public files, never from the curator snapshot.
How each benchmark works, and the rules for reporting its numbers: [docs/benchmarking.md](../docs/benchmarking.md).

## splits/

Each set has a manifest recording its sources, dates, seed and the sha256 of every file. Scoring
refuses files that no longer match. Do not edit these files: rebuilding one makes a new benchmark
version whose numbers cannot be compared with the old one.

| Files | Benchmark | Built by |
|---|---|---|
| `triage_distriage_test.csv`, `.manifest.json` | triage: DisTriage's held-out test split | `python -m disprot_curation.triage.benchmark build-split` |
| `curation_test.csv`, `curation_dev.csv`, `curation_recent.csv`, `curation_negatives.csv`, `curation_gold.csv`, `curation_manifest.json` | curation: papers, strata and gold regions | `python -m disprot_curation.bench.splits build` |
| `audit_corrections.csv`, `audit_obsoleted.csv`, `audit_manifest.json` | review-existing mode: corrections curators made | `python -m disprot_curation.audit.history build` |

`python -m disprot_curation.bench.splits check` verifies the curation files.

Columns of the curation files: `pmid`, `pmcid`, `doi`, `year`, `journal`, `licence` (Europe PMC),
the strata (`evidence_family`, `n_regions_band`, `has_function`, `year_band`, `recent`,
`new_in_release`) and `n_gold_regions`; negatives add DisTriage's `litsuggest_score` and `review`
(a review article). The gold file keeps only what scoring needs: accession, DisProt and region ids,
range, term, ECO code, `validated`, `has_statement` and the release; no curator names or statements.

Columns of the audit files: the paper, protein and region, `old_region_sha256` (the region's
version before the change), `kind` and `detail` of the change, `targetable`, the range, short
`before` and `after` texts (a range, term, ECO code, statement or the curator's obsoletion reason,
at most 300 characters) and the paper's open-access status.

## results/

One JSON file per scoring run, written by the benchmark's own command, with its settings and
per-item scores:

- `triage_*.json`: `python -m disprot_curation.triage.benchmark`
- `coords_missing_residues_<date>.json`: `python -m disprot_curation.coords.validate`
- `curation_<split>_<runs>.json`: `python -m disprot_curation.bench.report`
- `audit_<set>_<run>.json`: `python -m disprot_curation.audit.history score`

Results of private sets (`private/bench/`) and of anything made from the curator snapshot never go
here.

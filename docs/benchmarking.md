# Benchmarking

How each part of the copilot is measured. Four benchmarks, all on public data:

| Benchmark | Question | Code | Frozen input | Write-up |
|---|---|---|---|---|
| Triage | Does a cheap model, reading abstracts, improve DisTriage's ranking? | `triage/benchmark.py` | `benchmarks/splits/triage_distriage_test.csv` | [reports/triage-benchmark.md](reports/triage-benchmark.md) |
| Residue mapping | Does SIFTS reproduce DisProt's missing-residue regions? | `coords/validate.py` | seeded sample, listed in its results file | [reports/coordinate-validation.md](reports/coordinate-validation.md) |
| Curation | Reading a paper blind, does the agent draft what DisProt's curators annotated? | `bench/` | `benchmarks/splits/curation_*` | results in `benchmarks/results/` |
| Review existing | Does the agent flag the regions curators later corrected? | `audit/` | `benchmarks/splits/audit_*` | results in `benchmarks/results/` |

Rules shared by all four:

- **Public data only.** The public snapshot (`data/snapshot/public.sqlite`, built from
  disprot.org's public API), Europe PMC, PDBe, UniProt and DisTriage's public files. Never the
  curator snapshot: it holds unreleased work.
- **Frozen inputs.** Each benchmark's items are files with a manifest (sources, dates, seed,
  sha256 of each file). Scoring refuses files that no longer match their checksum.
- **Blind drafting.** The agent never sees DisProt's annotations; code compares afterwards
  ([decision 0002](decisions/0002-agent-drafts-blind.md)).
- **Results keep their settings.** Each results JSON holds the seed, resample count, file
  checksums and per-item scores, so any table can be recomputed from it.

Triage and residue mapping are described in their write-ups; the rest of this page covers
curation and review-existing mode. Its `python -m disprot_curation.<module>` commands also run as
`disprot-curation bench-gold` (bench.splits), `bench-report`, `bench-adjudicate`, `audit`
(audit.compare) and `audit-history`.

## 1. Curation benchmark

### Gold

A paper is in the gold set when the public release has at least one region citing its PMID that
is not obsolete (nor in an obsolete entry), is validated and has a statement: a curator checked it
against the paper. Its gold is then every non-obsolete region citing the PMID in a non-obsolete
entry, validated or not, because together they are DisProt's public answer for that paper. The 8
legacy "Interaction partner" regions are left out (the agent cannot produce that namespace).

Release 2026_06 has 2,535 such papers. Only the 661 whose full text is in Europe PMC's open-access
subset (`isOpenAccess=Y`, `inEPMC=Y`, a PMCID) are used: unattended runs need the full text, any
model provider may read open-access text (see [safety.md](safety.md)), and anyone can re-run the
benchmark. Another 781 papers have full text in Europe PMC outside that subset; they are left out.

### Splits

Built once by `python -m disprot_curation.bench.splits build` (seed 20261209) and frozen:

| File | Papers | Chosen how | Used for |
|---|---|---|---|
| `curation_test.csv` | 150 | stratified sample of the 658 (below) | every reported number |
| `curation_dev.csv` | 40 | same allocation, from papers not in test, sharing no protein with test, neither recent nor new in the release | developing the skill; never reported as a result |
| `curation_recent.csv` | 55 | every one of the 658 published in 2025 or later (15), or cited by no region of release 2025_12 (52); 12 are both | leakage check (§ Leakage) |
| `curation_negatives.csv` | 30 | seeded draw from DisTriage's curated negatives (sheet "Negative pmid": 515 PMIDs, 43 marked borderline dropped), keeping those with open-access full text and cited by no region in either release (197) | the right answer is "nothing to draft" |
| `curation_gold.csv` | 233 papers, 867 regions | gold of every positive paper above | scoring |
| `curation_manifest.json` | | snapshot release and dates, Europe PMC query dates, DisTriage file checksum, seed, counts per stratum, sha256 of each file, overlaps | provenance |

Dev and test share no paper and no protein; 12 test papers are also in the recent split.

**Development papers.** The three papers of the harness trials (PMIDs 22281744, 24086265 and
40109298, [harness-trials.md](reports/harness-trials.md)) were used to develop the skill, so they
are in no split (`DEVELOPMENT_PMIDS` in `bench/splits.py`; the population below is the 661 minus
these three). Any paper looked at closely while changing the skill joins that list, and the
splits are rebuilt before anything is scored on them.

**Strata** (a paper's columns in the split files):

- `evidence_family`: the most common method family among the paper's structural-state and
  transition gold regions (all its regions if it has none): missing residues (X-ray or cryo-EM),
  NMR, CD, SAXS, other. Families come from ECO ancestors (table in `bench/terms.py`).
- `n_regions_band`: 1, 2-3 or 4+ gold regions. `has_function`: any Disorder function or GO region.
- `year_band`: ≤2012, 2013-2018, 2019-2024, ≥2025. `recent`: published in 2025 or later.
  `new_in_release`: cited by no region of release 2025_12.

The test sample is allocated in proportion to the population, nested in the order evidence family >
region band > function > year band, by the largest-remainder method, then drawn at random with the
seed. Test (population of 658 in brackets):

| Stratum | Counts |
|---|---|
| evidence family | missing residues 70 (309), NMR 41 (180), other 28 (122), CD 10 (43), SAXS 1 (4) |
| gold regions | 1: 47 (205), 2-3: 52 (228), 4+: 51 (225) |
| function | yes 76 (327), no 74 (331) |
| year | ≤2012: 23 (106), 2013-2018: 60 (258), 2019-2024: 63 (279), ≥2025: 4 (15) |
| new in release | 12 (52) |

`python -m disprot_curation.bench.splits check` verifies the checksums. Rebuilding (`build
--force`) makes a new benchmark version whose numbers cannot be compared with the old one.

### Running the agent

Only unattended runs count; an interactive session starts at the repository root, where the agent
could open `benchmarks/` or the snapshot.

    disprot-curation agent-run --run-id opus-test-1 --pmids-file benchmarks/splits/curation_test.csv --confirm
    disprot-curation agent-run --run-id opus-test-1 --pmids-file benchmarks/splits/curation_negatives.csv --confirm

The closed-book baseline is the same two commands with `--closed-book` and its own run id (e.g.
`opus-closed-1`). Each paper's `run.json` records the provider, model, harness, mode (normal or
closed_book), the skill's sha256, cost, time and turns.

### Scoring

    python -m disprot_curation.bench.report --split test,negatives --runs opus-test-1 opus-closed-1

writes `benchmarks/results/curation_test+negatives_<runs>.json` and prints a markdown table. The
report refuses: split files that differ from the manifest; a run with papers outside the split
(`--allow-extra` ignores and lists them); a run with none of the split's papers; unknown split
names. A split paper missing from a run, or whose run failed (an `exit_status` other than `ok`),
is scored as a paper with no drafts and listed: it is never dropped.

Gold is the frozen file. `--gold snapshot` rescores against the current public snapshot (after a
new DisProt release) and lists the papers whose gold changed.

### Metrics

| Metric | Definition | Why |
|---|---|---|
| verdict accuracy | positive paper: at least one draft; negative paper: none | first decision a curator makes |
| protein P / R / F1 | predicted vs gold UniProt accessions, isoform suffix removed | wrong protein makes everything else wrong |
| residue P / R / F1 | residues in disorder-type structural-state regions (disorder, molten globule, pre-molten globule, random coil), per paper and protein; micro over residues, macro over (paper, protein) | coverage, whatever way the regions are split |
| region P / R / F1 | one-to-one greedy matching at Jaccard ≥ 0.5 within the same protein and DisProt group (structural state, structural transition, disorder function with GO) | the unit curators review |
| boundary errors | on matched pairs: \|Δstart\|, \|Δend\| (median, quartiles, share within 0, 3, 5 residues), mean signed error | how much editing a matched draft needs |
| term agreement | on matched pairs: exact, ancestor (draft more general), descendant, sibling, unrelated; IDPO and GO apart | a matched range with the wrong term is still wrong |
| evidence agreement | on matched pairs: same ECO code, same method family, different | ECO codes are often close variants |
| function P / R / F1 | (protein, term) pairs of function and GO regions that share a residue; also with ancestor credit (draft term an ancestor of the gold term, roots excluded) | function terms form deep hierarchies, so a too-general term should be told apart from a wrong one |
| adjudicated precision | (matched + curator-valid) / drafts; see § Adjudication | DisProt is incomplete |
| novelty | unmatched drafts: new protein, new region, overlapping gold without matching, invalid | what the unmatched drafts are |
| integrity | drafts whose quotes were all found in the paper; with blocking problems; coordinate check ok/mapped vs ambiguous/failed | trust in what the curator sees |
| cost | USD, time and turns per paper; USD per correct region | whether it is worth running |

Every line of `drafts.jsonl` is a prediction, blocked drafts included: curators see them.

**Primary metrics**, fixed before any run: region F1 on test (positive papers) and verdict accuracy
on the negatives. Everything else is descriptive.

### Statistics

- The paper is the unit. Intervals are 95% percentile bootstraps over papers: 2,000 resamples
  (at least 1,000), seed 20261209.
- Every headline number is a ratio of sums of per-paper counts (micro average), so a resample
  re-sums per-paper vectors. Macro residue scores average (paper, protein) units.
- Two runs are compared with a paired bootstrap (the same resampled papers for both). The p-value
  is 2 × (1 + resamples on the smaller side of zero) / (resamples + 1); it cannot go below
  2 / (resamples + 1).
- Strata and subsets are shown with intervals; cells under 10 papers (SAXS, ≥2025) are not
  interpreted.
- Two runs of one set-up differ. On the development split two identical DeepSeek V4 Flash runs
  agreed to within 0.01 on every headline measure, but the drafts of 14 of 37 papers differed,
  and the paired 95% interval of the difference in region recall or F1 reached about ±0.035
  ([curation-dev.md](reports/curation-dev.md)). A smaller difference between two single runs on
  dev is not evidence of a change; a change expected to be small is run twice.
  `python -m disprot_curation.bench.repeat` measures this for any two runs: on the papers both
  finished, the paired differences, what changed in the drafts, and how often regions drawn by
  both runs or by one run only match DisProt.

### What counts as a regression

A new skill version or model is compared with the last accepted run on test + negatives, by the
paired bootstrap. It is a regression if any of these holds:

1. region F1 on positives, residue F1 on positives or verdict accuracy on negatives is lower and the
   95% interval of the difference lies entirely below zero;
2. more papers are missing or failed;
3. a smaller share of drafts has all quotes found, or a larger share has blocking problems;
4. cost per paper rises by more than half with no significant gain in a primary metric.

A difference whose interval contains zero is reported as "no detectable change". Day-to-day
development uses dev; test is run only for versions that are candidates for release.

### Leakage

Models may have read the papers, and DisProt's pages, during training.

- **Blind drafting, enforced by the sandbox.** In `agent-run` the agent reads only its paper folder
  and the skill, has no web tools, and runs only the skill's scripts. Those call Europe PMC, PDBe
  and UniProt (none calls disprot.org) and read only DisProt's term list from the snapshot, never
  its regions. The agent cannot open `benchmarks/` or `data/snapshot/`.
- **Closed-book baseline.** `--closed-book` gives the model the PMID, title, journal and year, no
  text and no tools. Its score measures what the model remembers. Where it comes close to the
  normal run's score, that score is inflated by memory.
- **Recent and newly released papers.** The report gives scores on `recent` (published 2025 or
  later), `new_in_release` (first annotated in release 2026_06) and the rest. A clearly lower score
  on the first two points to memorisation, or to papers of another kind: the closed-book run tells
  which. Dev contains none of them, so skill development never sees them.

### Adjudication

A draft that matches no gold region is not necessarily wrong: DisProt does not annotate everything
a paper supports.

    python -m disprot_curation.bench.adjudicate export --run opus-test-1 --split test,negatives
    python -m disprot_curation.bench.adjudicate status --run opus-test-1

`export` writes `data/bench/<run>/adjudication.csv`, one row per unmatched draft with its
statement, whether its quotes were found, its novelty, the nearest gold region and a link to the
paper. A curator fills `decision` with `valid` (the paper supports it under the DisProt
guidelines), `invalid` or `unsure`. Exporting again keeps decisions already made, and copies
decisions made in other runs for an identical prediction (same paper, protein, range, term and ECO
code), noting where they came from.

The report then gives raw precision, adjudicated precision ((matched + valid) / drafts), an upper
bound (unsure and undecided counted as valid) and coverage (share of unmatched drafts decided).
Report adjudicated precision only with its coverage. The files stay in `data/`: they hold paper
quotes and curators' judgements.

## 2. Review-existing benchmark

### What the mode does

    python -m disprot_curation.audit.compare --run RUN --snapshot public     # or curator

compares a blind run's drafts with the human regions citing the same papers, and writes
suggestions (`skill/disprot-curate/references/suggestion.schema.json`) to
`data/audit/<run>/suggestions.jsonl`. It applies nothing. The kinds (confirm, boundary, term,
evidence, missing statement, missing cross-reference, possible error, missing region), the rules
that raise them and their severities are in the docstring of `audit/compare.py`. Drafts with
blocking problems are never used. Each suggestion records the region's `region_sha256` (sha256 of
the region's JSON with sorted keys, no spaces, UTF-8), so a suggestion on a region that has changed
since can be recognised.

With `--snapshot curator` the output comes from unreleased work: it stays in `data/`.

### A check that needs no model

    disprot-curation statement-residues

tests the residues each statement names (Ser270, L65) against the sequence DisProt stores, one
entry and paper at a time, and finds the shift that fits most. Where few fit as numbered, one
shift fits most, and the region boundaries are the numbers the statements use, the paper's
numbering was probably copied onto a sequence that starts elsewhere. It reads the public snapshot
only and writes `docs/reports/statement-residue-check.csv`. On release 2026_06 it judged 436
entry-paper pairs: 348 fit as numbered, 13 had been moved correctly, 9 (34 regions) look left in
the paper's numbering, 16 are unclear and 50 show no clear shift. The cases are in
[disprot-questions.md](reports/disprot-questions.md). The check cannot see a shift when the
paper's strain differs at the named residues; the agent found one such case (DP03391).

### Data

Both sets come from public releases only (2025_12 and the current 2026_06), built once by
`python -m disprot_curation.audit.history build`:

- `audit_corrections.csv`: every change between the two releases to a region that was public in
  2025_12, plus regions added to papers that already had some: 151 events in 35 papers. Only 2 of
  these papers have both a change the mode could anticipate ("targetable") and open-access text
  (10 events), too few to measure anything yet. It grows with each release.
- `audit_obsoleted.csv`: every region the current release keeps as obsolete with a curator's reason
  (automatic obsoletions left out), in entries that are not obsolete: 3,152 regions in 1,089
  papers. The reason text is sorted into boundary, evidence, term, protein, duplicate or unsupported
  by keywords. 206 papers have open-access text and targetable events (533: boundary 54,
  evidence 98, protein 32, term 12, unsupported 337), leaving out the development papers. This is
  the set that measures the mode today.
- `audit_manifest.json`: both releases, the Europe PMC query, the keyword rules, counts and sha256.

What each change is, and which are targetable, is in the docstring of `audit/history.py`.

### Running and scoring

    python -m disprot_curation.audit.history pmids --set obsoleted > data/audit_obsoleted_pmids.txt
    disprot-curation agent-run --run-id opus-audit-1 --pmids-file data/audit_obsoleted_pmids.txt --confirm
    python -m disprot_curation.audit.history score --run opus-audit-1 --set obsoleted

Scoring rebuilds the state before each correction (`corrections`: the 2025_12 regions;
`obsoleted`: the current regions with the curator-obsoleted ones made active again), runs the
comparison on it, and matches suggestions to corrections by region id and `region_sha256`. It
writes `benchmarks/results/audit_<set>_<run>.json`.

### Metrics

- **recall (expected kind)**, primary: share of targetable corrections that got a suggestion of the
  kind that anticipates them (e.g. a boundary suggestion for a region obsoleted for wrong
  boundaries, a possible error for one obsoleted as unsupported, a missing region at Jaccard ≥ 0.5
  for an added region).
- **recall (questioned)**: share whose region got any suggestion that it may be wrong (boundary,
  term, evidence or possible error).
- **confirmed by agent**: corrected regions the agent called correct.
- **noise rate**: share of those questioning suggestions that fall on regions curators did not
  change; **unchanged flag rate**: share of unchanged regions questioned at least once.
- Missing statement, cross-reference and region suggestions say something is absent, not wrong:
  they are counted apart and are not noise.

All are given per kind of correction.

### Caveats

- Noise is an upper bound: some flagged regions may be real errors nobody has corrected yet.
- The rebuilt "before" state of the obsoleted set is today's regions plus the obsoleted ones, not
  the entry as it was when the curator acted.
- Reason categories come from keyword rules on free text; most reasons ("wrong annotation", "not
  assessed") fall under unsupported.

## 3. Private sets of the lead curator

Sets made from the lead curator's own records, or from unreleased work, stay in `private/`
(git-ignored) and are scored apart:

1. Make `private/bench/<name>/` with the split files under the public names (`curation_test.csv`,
   optionally `curation_negatives.csv`; a `pmid` column is enough, strata columns are optional)
   and `curation_gold.csv` with at least `pmid, acc, start, end, term_id, term_namespace, ec_id`.
2. Freeze it: `python -m disprot_curation.bench.splits freeze --dir private/bench/<name>`.
3. Run the agent on its PMIDs as above, then
   `python -m disprot_curation.bench.report --split test --runs RUN --split-dir private/bench/<name>`.
   Results go to `private/bench/<name>/results/`, never to `benchmarks/`.

## 4. Reporting

- Publish only numbers computed on the frozen public splits, from a results file in
  `benchmarks/results/`. Name the split, the run ids, model, harness, mode and skill sha256 (all in
  the results file and `run.json`).
- Always give: intervals, missing and failed papers, positives and negatives apart, raw and
  adjudicated precision with coverage, the recent and new-in-release subsets, and the closed-book
  baseline.
- Never publish numbers, PMIDs, regions or examples from private sets, the curator snapshot, or
  review-existing output made on it.
- Never tune the skill on test.

## 5. Caveats

- DisProt is incomplete, so raw precision understates; adjudication corrects for it only as far as
  curators have judged.
- Gold is one release; later releases change some papers (`--gold snapshot` lists them).
- Open-access papers (26% of the gold papers) are more recent than the rest: median publication
  year 2018, against 2012 for the other papers with full text in Europe PMC and 2007 for those
  without. Their mix of evidence families is similar. Numbers say nothing about papers the agent
  reads as PDFs.
- Some cells are tiny: SAXS has 1 test paper and ≥2025 has 4; the recent split has only 16 papers
  by year.
- Jaccard ≥ 0.5 is a convention; the boundary errors show what it hides. Region matching ignores
  statements.
- ECO method families are this project's grouping (`bench/terms.py`), not an official ECO slim.
- Costs of runs under a Claude login are Claude Code's API-price equivalent; other providers' runs
  use their list price.

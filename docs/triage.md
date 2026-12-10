# Intake and triage

How new papers reach the curators: DisTriage's weekly lists (or any PMID list) go into a local
queue; a cheap language model reads each title and abstract against
[`criteria/TRIAGE_CRITERIA.md`](../criteria/TRIAGE_CRITERIA.md) and labels it; curators start with
the best candidates. Nothing here writes to DisProt.

```
DisTriage weekly JSON ─┐
                       ├─> data/queue/queue.sqlite (papers) ─> triage (DeepSeek / GLM) ─> review app
PMID list + Europe PMC ┘
```

## 1. Intake

```
python -m disprot_curation.intake.distriage --weeks latest          # or: all, or week ids, comma-separated
python -m disprot_curation.intake.distriage --weeks latest --limit 200 --epmc-fill
python -m disprot_curation.intake.pmids my_pmids.txt                # text or CSV (column 'pmid')
```

**DisTriage** (SIBiLS, BiTeM group, HES-SO Geneva) scores each week's new MEDLINE records with a
fine-tuned PubMedBERT and publishes the top ~1,000 at
`https://triage.sibils.org/distriage_results/week/<week>.json` (week ids in `ids.txt`, e.g.
`2026-11-30_2026-12-06`). A week means *entered PubMed that week*. Each record has `_id` (PMID),
`score`, `document` (title, abstract, journal, pubyear, pmcid, doi, ...), `annotations` and a
`fulltext` flag. The ~47 MB files are cached slimmed (annotations dropped) under
`data/cache/distriage/weeks/`. About half of every list has no abstract, mostly near the bottom.

**Invalid scores.** From 3 Aug to 26 Oct 2026 DisTriage ran a generic sentiment model by mistake
and every score was capped at 0.5 (DisTriage-api `api/README.md`). A week's scores are marked
invalid (`score_valid = 0`) when they show that symptom: no score above 0.5 (or one value
throughout). This is checked on the scores rather than the dates, because the dates mislead: eight
weeks (2026-08-17 to 2026-10-11) are capped; the three weeks from 2026-10-12 overlap the window but
were re-scored on 7-8 Nov; the 2026-07-27 file was written on 22 Sep yet is not capped. Ranks are
kept for every week; only scores are distrusted. Details: `intake/distriage.py`.

**PMID lists** get title, abstract, journal, year, PMCID, DOI and the open-access flag from
Europe PMC (batched search, cached under `data/cache/epmc/`). Unknown PMIDs are still queued.

## 2. The queue (`data/queue/queue.sqlite`)

The review app and later steps read the `papers` table **read-only**
(`sqlite3.connect("file:data/queue/queue.sqlite?mode=ro", uri=True)`). The schema is a contract
(`meta.schema_version` = 1): columns may be added, never renamed, removed or redefined without a
new version. The full SQL is in `src/disprot_curation/intake/queue.py`.

| Column | Meaning |
|---|---|
| `pmid` | primary key, digits only |
| `title`, `abstract`, `journal`, `year`, `pmcid`, `doi` | metadata; `abstract` may be empty |
| `is_open_access` | 1/0 from Europe PMC, NULL if not checked. Only open-access full text may go to DeepSeek or Z.ai |
| `source` | how the paper first arrived: `distriage` or `pmid_list` |
| `first_seen_week` | first DisTriage week that listed it |
| `distriage_score`, `distriage_rank` | best valid score and its rank in that week (1 = top); if the paper was only in invalid weeks, the best invalid ones |
| `distriage_weeks` | JSON list of every listing: `{week, score, rank, score_valid}` |
| `score_valid` | 1: the score comes from a valid week; 0: only invalid weeks; NULL: not from DisTriage. Sort on `distriage_score` only where this is 1 |
| `stage` | `new` → `triaged` → `needs_pdf` → `ready` → `drafted` → `reviewed` → `exported`. Intake sets `new`; triage moves `new` to `triaged`; no step moves a paper back |
| `llm_label` | `curatable_experimental`, `structure_only_missing_residues`, `prediction_only`, `not_relevant` or `undeterminable` |
| `llm_reason`, `llm_protein_hint`, `llm_organism_hint`, `llm_method_hint` | the model's one-line rationale and hints |
| `llm_model`, `llm_prompt_version`, `llm_criteria_sha256`, `llm_triaged_at` | which model, prompt and criteria gave the label, and when |
| `added_at`, `updated_at` | UTC timestamps |

The `imports` table records every import (week or file, counts, score validity, file date).
Whether DisProt already cites a paper is deliberately **not** stored: novelty is computed by code
when needed, so nothing downstream reads it by accident.

## 3. Triage

```
python -m disprot_curation.triage.runner --model deepseek-v4-flash --limit 200 --estimate
python -m disprot_curation.triage.runner --model deepseek-v4-flash --limit 200 --max-usd 0.50 --confirm
```

Models: `deepseek-v4-flash`, `deepseek-v4-pro` (`DEEPSEEK_API_KEY`, https://api.deepseek.com) and
`glm-5.3-flash`, `glm-5.3` (`ZAI_API_KEY`, Z.ai pay-as-you-go https://api.z.ai/api/paas/v4). Keys
come from the environment or the repository's `.env`.

**The prompt.** System message: a short preamble, the criteria file word for word, and the output
rules (one JSON object: `classification`, a one-line `rationale`, `protein_hint`,
`organism_hint`, `method_hint`). User message: **title, journal, year and abstract only**. The
PMID, DOI, DisTriage score or rank, and whether DisProt already has the paper are never sent:
DisTriage's positives *are* DisProt PMIDs, so any of these would leak the benchmark answer, and a
score would anchor the model on another system's opinion. `tests/test_triage.py` checks this.

**Money.** `--estimate` prints the number of calls and a cost estimate and calls nothing. A paid
run needs `--max-usd` (a hard cap for that run) and `--confirm`, and is refused if the estimate is
above the cap. During the run each call reserves its worst case (prompt plus `--max-tokens` of
output) and no call is made that could pass the cap. Prices come from the DOME project's
`pricing/pricing.yaml` (as of 2026-09-15, providers' pages); the estimate uses DeepSeek's peak
rate, no cache discount and generous token counts, so it errs high. A model without a listed
price needs `--price-in` and `--price-out` (USD per 1M tokens). Every paid run appends a
`started` and a final row to `data/triage/spend_log.csv`. The provider's dashboard is the real
figure.

**Resume.** Each answer is one line in `data/triage/events.jsonl`, keyed by
(PMID, model, prompt version, criteria sha256), with tokens, list-price cost, served model and the
raw reply. Re-running the same command calls only what is missing; `parse_error` and provider
errors are retried. Editing the criteria changes the sha256, so old answers are never mixed with
new ones. One run at a time per events file (a lock).

**The structure signal** (`triage/structure.py`, free, no model). The LLM reads only the
abstract, and the abstract of a crystal or cryo-EM paper rarely mentions disorder. Yet 41% of the
DisProt papers in DisTriage's test split are curated only from residues missing in such a
structure, and the first LLM run rejected 91% of them. So code checks the structure itself:
PDBe's search index lists the PDB entries whose primary citation is the paper, and SIFTS gives
each entry's residues without coordinates in UniProt numbering, without tags or linkers. A paper
with a stretch of at least 10 such residues (DisProt's minimum for a structural-state region) is
labelled `structure_only_missing_residues` when the LLM rejected it.

On the benchmark split the signal makes no false positives, but none of the split's negatives
deposits a structure. In DisTriage's real weekly lists it fires much more often: in the top 50 of
57 weeks, 53% of the papers deposit a structure and 35% have such a stretch, about 17 papers a
week, almost none of them in DisProt yet. Nearly every new structure has some long unmodelled
stretch. So the signal finds DisProt-style missing-residue papers reliably, but whether they all
belong in the curation queue, and in what order, is a decision for the DisProt team; the
`structure_only_missing_residues` label keeps them separable from `curatable_experimental`.

```
python -m disprot_curation.triage.structure pmid 22281744     # one paper, as JSON
python -m disprot_curation.triage.structure bench             # the benchmark split (cached after the first run)
python -m disprot_curation.triage.structure weekly --top 50   # the real weekly lists
```

## 4. Benchmark against DisTriage

```
python -m disprot_curation.triage.benchmark baseline                           # free
python -m disprot_curation.triage.benchmark run --model deepseek-v4-flash --estimate
python -m disprot_curation.triage.benchmark run --model deepseek-v4-flash --max-usd 3 --confirm
python -m disprot_curation.triage.benchmark run --model glm-5.3-flash --max-usd 3 --confirm
python -m disprot_curation.triage.benchmark report
```

- **Split**: DisTriage's own held-out test split (GitHub `bitem-heg-geneve/DisTriage-api`, pinned
  commit), frozen in `benchmarks/splits/triage_distriage_test.csv` with a manifest of file sha256s:
  1,163 PMIDs, 662 positives (DisProt PMIDs), 70 curated hard negatives, 431 random MEDLINE
  far-negatives. PMIDs and public labels only; abstracts come from Europe PMC at run time. Three
  split PMIDs (all negatives) have no Europe PMC record and are not sent; they count as unanswered.
  Eight more have a title but no abstract and are sent as they are.
- **Metrics**: confusion matrix, precision, recall, specificity, F1, MCC, Cohen's kappa with 95%
  bootstrap intervals (1,000 resamples, fixed seed); McNemar's exact paired test against DisTriage
  at 0.5 on the same items; average precision and P@10/20/50/100 for DisTriage's ranking. Lenient
  positive = `curatable_experimental` or `structure_only_missing_residues`; strict =
  `curatable_experimental` only.
- **Second layer**: DisTriage's order with the LLM's `not_relevant` and `prediction_only` papers
  removed (strict: also `structure_only_missing_residues`): precision@k gained, recall given up.
- **Contexts**: all items; positives vs hard negatives; positives vs far-negatives; published 2025
  or later.
- **Leakage**: positives are DisProt papers the models may have read in training; the post-2025
  subset is the least exposed (16 items). The weekly lists (2025-08 onward) give a real-world check
  with weak labels (DisProt already cites the paper), reported as weak evidence.

Results: `benchmarks/results/triage_<model>_<date>.json` (with per-item labels) and
[`docs/reports/triage-benchmark.md`](reports/triage-benchmark.md). The cross-reference of the
weekly lists with public DisProt is [`docs/reports/distriage-crossref.md`](reports/distriage-crossref.md)
(`python -m disprot_curation.intake.xref`).

## Provenance

The clients, prompt builder, parser, budget gate and runner are adapted from the same author's
[dome-ml-observatory-triage](https://github.com/BioComputingUP/dome-ml-observatory-triage)
(`src/dome_triage/llm_classify/`, `ingest/epmc_client.py`, MIT), where
DeepSeek flash reached Cohen's kappa 0.81 against human curators at about $0.20 per 1,000
abstracts. That figure is for a different task and prompt; this one must earn its own.

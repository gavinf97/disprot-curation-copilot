# DisTriage weekly lists and the public DisProt release

Generated 2026-12-10 by `python -m disprot_curation.intake.xref` from public data only: the DisTriage weekly lists at https://triage.sibils.org/distriage_results/week/, the public DisProt release (snapshot of disprot.org/api built 2026-12-09, latest region release `2026_06`) and Europe PMC. For the DisProt curation team and the DisTriage group (SIBiLS).

## In short

- DisTriage has published **65 weekly lists**, from 2025-08-11_2025-08-17 to 2026-11-30_2026-12-06. Each holds the top ~1,000 new MEDLINE records of a week, ranked by score. 4 weeks in that span have no list (weeks starting 2025-10-13, 2026-01-05, 2026-08-03, 2026-08-10).
- The lists hold **64,653 listings of 64,653 distinct PMIDs**: no PMID appears in two weeks. Every listing's PubMed entry date falls inside its week, so a week means "entered PubMed that week".
- **8 weeks have unusable scores**: 2026-08-17_2026-08-23, 2026-08-24_2026-08-30, 2026-08-31_2026-09-06, 2026-09-07_2026-09-13, 2026-09-14_2026-09-20, 2026-09-21_2026-09-27, 2026-09-28_2026-10-04, 2026-10-05_2026-10-11. No score in them is above 0.5, the symptom the DisTriage README describes for 3 Aug to 26 Oct 2026, when a generic sentiment model ran instead of DisTriage. Their order is not DisTriage's either.
- 4 weeks are marked valid although their dates touch that period, because their scores go up to 0.998: 2026-07-27_2026-08-02 (file written 2026-09-22, inside 2026-08-03..2026-10-26, but scores reach 0.998, which the capped model cannot produce); 2026-10-12_2026-10-18 (week overlaps 2026-08-03..2026-10-26, but the file was written 2026-11-08 and scores reach 0.998); 2026-10-19_2026-10-25 (week overlaps 2026-08-03..2026-10-26, but the file was written 2026-11-08 and scores reach 0.998); 2026-10-26_2026-11-01 (week overlaps 2026-08-03..2026-10-26, but the file was written 2026-11-07 and scores reach 0.998).
- About half of every list has no abstract (27,825 of 64,653 listings, 43.0%), mostly near the bottom of the ranking; only 20 of the top-100 listings of valid weeks lack one.
- **7 listed PMIDs are already cited by the public DisProt release** (7 of them in weeks with valid scores). The public release is `2026_06`, so papers that entered PubMed in the last months cannot be in it yet: this is a floor, not a recall estimate.
- Of the 20 public DisProt PMIDs above 40,000,000, **8 entered PubMed inside the covered period** (by Europe PMC's dateOfCreation, approximate) and **1 of those never appears in a list**.

## Scores

| Weeks | Listings | p10 | p25 | median | p75 | p90 | max | share >= 0.5 | share >= 0.9 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| valid (57) | 56,667 | 0.238 | 0.288 | 0.456 | 0.917 | 0.993 | 0.998 | 46.5% | 26.3% |
| invalid (capped) (8) | 7,986 | 0.399 | 0.418 | 0.445 | 0.473 | 0.489 | 0.500 | 0.0% | 0.0% |

The typical weekly median score was 0.42 before August 2026 and 0.66 in the 4 weeks from 2026-11-09, so scores are not comparable across that change; ranks within a week are. A single value, 0.4232, recurs in most valid weeks and is given almost only to records without an abstract.

## Listed papers that DisProt already cites

Rank 1 is the top of its week. Weeks with invalid scores are marked; their ranks are not DisTriage's.

| PMID | Week | Rank | Score | Valid | Year | Title |
|---|---|---:|---:|---|---:|---|
| 41043210 | 2025-09-29_2025-10-05 | 12 of 1000 | 0.998 | yes | 2025 | Structure and function of the keratin 17 tail domain associated with keratin intermediate  |
| 41053219 | 2025-10-06_2025-10-12 | 4 of 1000 | 0.998 | yes | 2025 | Conformational plasticity of disordered regions enables sequence-diverse DNA recognition b |
| 41326388 | 2025-12-01_2025-12-07 | 4 of 1000 | 0.998 | yes | 2025 | Molecular basis of prostaglandin E2 reuptake by organic anion transporter PGT. |
| 41337480 | 2025-12-01_2025-12-07 | 5 of 1000 | 0.998 | yes | 2025 | RAD51AP1 is a versatile RAD51 modulator. |
| 41338164 | 2025-12-01_2025-12-07 | 8 of 1000 | 0.997 | yes | 2025 | The methyltransferase NmbA methylates the low-molecular weight thiol bacillithiol, and dis |
| 41347450 | 2025-12-01_2025-12-07 | 21 of 1000 | 0.997 | yes | 2025 | Zinc-mediated multimerization of the N-terminal CCHC zinc finger domain of BCL11B: a key t |
| 41858172 | 2026-03-16_2026-03-22 | 3 of 999 | 0.998 | yes | 2026 | The R203W substitution drives PACS-1 syndrome by disrupting intramolecular regulation. |

Of the 7 in valid weeks: 5 within the top 10, 7 within the top 50, 7 within the top 100, 7 within the top 250, 7 within the top 500, 7 within the top 1000.

## DisProt papers from the covered period that are in no list (approximate)

Public DisProt PMIDs from 40,000,000 up were looked up in Europe PMC; lower PMIDs entered PubMed before the first list. A paper counts as in the period when its Europe PMC dateOfCreation is between 2025-08-11 and 2026-12-06. That date usually equals PubMed's entry date but can differ by a day or more, so the week shown is an estimate.

| PMID | Entered (EPMC) | Week | Listed | First published | Title |
|---|---|---|---|---|---|
| 41043210 | 2025-10-03 | 2025-09-29_2025-10-05 | yes, rank 12 | 2025-09-26 | Structure and function of the keratin 17 tail domain associated with keratin int |
| 41053219 | 2025-10-06 | 2025-10-06_2025-10-12 | yes, rank 4 | 2025-10-06 | Conformational plasticity of disordered regions enables sequence-diverse DNA rec |
| 41326388 | 2025-12-01 | 2025-12-01_2025-12-07 | yes, rank 4 | 2025-12-01 | Molecular basis of prostaglandin E2 reuptake by organic anion transporter PGT. |
| 41337480 | 2025-12-03 | 2025-12-01_2025-12-07 | yes, rank 5 | 2025-12-03 | RAD51AP1 is a versatile RAD51 modulator. |
| 41338164 | 2025-12-03 | 2025-12-01_2025-12-07 | yes, rank 8 | 2025-11-17 | The methyltransferase NmbA methylates the low-molecular weight thiol bacillithio |
| 41347450 | 2025-12-05 | 2025-12-01_2025-12-07 | yes, rank 21 | 2026-01-07 | Zinc-mediated multimerization of the N-terminal CCHC zinc finger domain of BCL11 |
| 41495890 | 2026-01-07 | 2026-01-05 (no list) | no (week has no list) | 2026-01-01 | Beyond DNA binding: single C2H2 zinc fingers with adjacent β-strands mediate dim |
| 41858172 | 2026-03-20 | 2026-03-16_2026-03-22 | yes, rank 3 | 2026-03-20 | The R203W substitution drives PACS-1 syndrome by disrupting intramolecular regul |

A DisProt paper can be missing from the lists because it ranked below the week's top ~1,000, because DisTriage did not score it (no text), or because its week has no list; public data cannot tell the first two apart. 

## Weak-label view of the ranking (valid weeks)

Treating "DisProt already cites it" as a positive label is weak evidence: DisProt is incomplete and its public release lags, so a paper it does not cite may still be curatable. The numbers below are floors on precision and say nothing about recall.

- 57 valid weeks, 56,667 listings, 7 weak positives in 4 weeks.
- Weak positives within the top k of their week: top 10: 5 (71.4%), top 20: 6 (85.7%), top 50: 7 (100.0%), top 100: 7 (100.0%).
- Mean precision@k over valid weeks (weak): P@10 = 0.0088, P@20 = 0.0053, P@50 = 0.0025, P@100 = 0.0012.

## How this was made

- Week files are cached under `data/cache/distriage/weeks/` (slimmed: annotations dropped). Score validity is decided in `src/disprot_curation/intake/distriage.py` (`week_validity`), from the scores themselves; the file's Last-Modified date is kept as a note.
- DisProt membership uses the public snapshot only (non-obsolete regions with a PMID reference).
- Regenerate: `python -m disprot_curation.intake.xref` (add `--offline` to use only cached files).

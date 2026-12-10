# The curation agent on the development split

10 December 2026. The curation skill ran unattended on the 40 papers of the development split
with DeepSeek V4 Flash, beside a closed-book baseline. It then ran a second time with two fixes
that came out of the first run's errors, and a third time, unchanged, to measure how much two runs
of the same set-up differ. The development split is the one the skill may be tuned on; the
150-paper test split has not been run. How the splits were built and scored is in
[benchmarking.md](../benchmarking.md).

## Set-up

- **Papers**: `benchmarks/splits/curation_dev.csv`, 40 open-access papers frozen with the other
  splits. **Gold**: their 147 regions in the public DisProt release 2026_06 (validated, with a
  statement). A predicted region matches a DisProt region when they overlap with Jaccard at
  least 0.5, in the same protein and DisProt group (structural state, transition, function).
- **Agent**: DeepSeek V4 Flash in the same harness as the [trials](harness-trials.md): headless,
  one folder per paper, no web access, never shown DisProt's annotations. Each run used one skill
  version for all its papers: `ac631bd5` in the first run, `a5fbb8c6` in the second and third.
  Five papers of the first run had first run on the version before; they were run again so that
  the whole run uses one version, and their first outputs are kept aside.
- **The two fixes** in the second run: when Europe PMC fails to serve a paper's full text, NCBI
  PMC's copy of the same article is used; and `paper.json` lists the PDB entries that PDBe links
  to the paper, so the agent can find missing residues even when the text never names the
  entries. Nothing else changed: the 38 papers with text in both runs had byte-identical text.
- **Closed-book baseline**: the same model given only the PMID, title, journal and year, with
  no paper and no tools, to measure what it reproduces from memory.
- **Failures**: Europe PMC returns HTTP 500 for the full text of two papers (23263184 and
  25232683). In the first run and the closed-book run they count as failures, as every
  unfinished paper does. The second run read NCBI PMC's copy and finished all 40. The closed-book
  run lost them only because the runner fetched the full text before setting it aside; it now
  fetches only the citation (the closed-book run has not been repeated). The third run lost
  three papers when the DeepSeek account ran out of credit (below).

## Results

All runs use DeepSeek V4 Flash. The third run, a repeat of the second, is compared with it in
its own section below. 95% bootstrap intervals over papers in brackets.

| | First run | Second run (two fixes) | Closed book |
|---|---:|---:|---:|
| Papers finished | 38 of 40 | 40 of 40 | 38 of 40 |
| Verdict correct (curatable or not) | 0.80 (0.68-0.93) | 0.88 (0.78-0.98) | 0.00 |
| Protein F1 | 0.73 (0.60-0.85) | 0.81 (0.71-0.89) | 0.00 |
| Residue F1 | 0.66 (0.50-0.83) | 0.68 (0.52-0.84) | 0.00 |
| Region precision | 0.55 (0.42-0.73) | 0.57 (0.46-0.72) | - |
| Region recall | 0.47 (0.34-0.62) | 0.54 (0.43-0.69) | 0.00 |
| Region F1 | 0.51 (0.39-0.64) | 0.56 (0.46-0.67) | 0.00 |
| Function region F1 | 0.36 (0.14-0.54) | 0.35 (0.16-0.51) | 0.00 |
| Cost per paper | $0.038 | $0.042 | $0.003 |

- **What the agent writes is sound.** In both runs every quote of every draft (125 and 140
  drafts) was found word for word in the paper, and code confirmed the residue numbers of all of
  them; one draft in each run was blocked by the checks. In matched regions both boundaries were
  exact in 71% and 75%, and within 3 residues in 90% and 94%. IDPO terms were exact in every
  matched IDPO region (56 and 67), GO terms in 9 and 7 of 13, and the evidence (ECO) term in 78%
  and 76% (9 to 11% the same family, 13% different).
- **It does not curate from memory.** Without the paper, the model declined
  (`needs_full_text`) for 37 of 38 papers and drafted nothing. The scores come from reading.
- **By kind of evidence** (region F1, first and second run): far-UV CD 0.74 and 0.76 (3 papers),
  NMR 0.66 and 0.65 (10), residues missing from a structure 0.46 and 0.57 (20), other 0.31 and
  0.34 (7).
- **Cost and time**: $1.45 for the 38 papers of the first run and $1.67 for the 40 of the second.
  Nearly all ran in DeepSeek's peak hours at double price; at the off-peak price the runs would
  cost about $0.74 and $0.83, two cents a paper. The third run, off-peak, cost $0.69 for 37
  papers and one cut short. A paper took about 2 minutes and 31 to 34 turns on average.

## What the two fixes changed

Paired by paper, second run minus first (95% bootstrap intervals):

| Measure | Difference | p |
|---|---:|---:|
| Region recall | +0.075 (+0.007 to +0.157) | 0.04 |
| Region precision | +0.019 (-0.056 to +0.086) | 0.67 |
| Region F1 | +0.050 (-0.011 to +0.118) | 0.12 |
| Protein F1 | +0.082 (0.000 to +0.170) | 0.06 |
| Verdict correct | +0.075 (-0.025 to +0.175) | 0.24 |

The second run found 80 of DisProt's 147 regions, against 69. Five papers account for 9 of the
11 gained, and the fixes explain all of them. All 9 have DisProt's term; 7 have exact boundaries
and 2 end one and two residues early:

| Paper | What the fix supplied | DisProt regions found |
|---|---|---|
| 23263184 | the full text, from NCBI PMC | 2 of 2 (first run: failed) |
| 25232683 | the full text, from NCBI PMC; its PDB entries, which the text does not name | 1 of 4 (failed) |
| 31522117 | PDB entry 6IQE, not named in the text | 1 of 1 (none) |
| 34731008 | PDB entry 7FH1, not named in the text | 4 of 4 (none) |
| 33568731 | PDB entry 7KZF, not named in the text | 1 of 2 (none) |

**Two runs of the same model differ.** In the other 35 papers neither fix applied: the text was
identical in both runs, and the one paper among them with PDB entries its text does not name
gave the same result. Still, 17 of the 35 gave different drafts: 7 DisProt regions were found
only by the second run, and 5 only by the first. A difference of a few regions between two runs
is therefore within the noise, and the paired intervals above include it. A third run,
unchanged, measured that noise directly (next section): the fixes' gain in recall is about
twice the largest difference that two runs of one set-up are likely to show.

## How much two runs of the same set-up differ

The third run repeated the second exactly: the same skill version, model, papers and text. It
ran off-peak and finished 37 papers. The other three stopped when the DeepSeek account ran out
of credit (HTTP 402, *Insufficient Balance*), one after 39 turns and two at their first request.
By the protocol they count as failures, which gives the third run a region recall of 0.46
(0.32-0.62) and a region F1 of 0.51 (0.40-0.64). They will be run once the account is topped
up.

To measure the model rather than the account, the comparison below leaves those three papers
out of both runs. On the other 37:

| Measure | Second run | Third run | Difference, paired (95% interval) |
|---|---:|---:|---:|
| Verdict correct | 0.86 | 0.86 | 0.000 |
| Protein F1 | 0.82 | 0.82 | -0.004 (-0.079 to +0.071) |
| Residue F1 | 0.72 | 0.72 | -0.004 (-0.030 to +0.016) |
| Region precision | 0.58 | 0.59 | -0.005 (-0.057 to +0.043) |
| Region recall | 0.54 | 0.54 | 0.000 (-0.034 to +0.030) |
| Region F1 | 0.56 | 0.56 | -0.002 (-0.037 to +0.031) |
| Function region F1 | 0.32 | 0.32 | -0.009 (-0.190 to +0.187) |

- **The totals agree; the drafts do not.** Each run found 67 of the 124 DisProt regions of
  these papers, 64 of them the same. Yet the drafts of 14 of the 37 papers differ in at least
  one region's protein, boundaries, term or evidence, as 17 of the 35 papers with unchanged text
  did between the first and second runs. The number of regions changed in 11 papers, by one or
  two, and the DisProt regions found in 5 (3 found only by the second run, 3 only by the third).
  Of the 64 regions both runs found, 8 differ in a boundary, the term or the evidence. No
  verdict changed.
- **What it means for comparisons.** Between two single runs of the same set-up, the paired 95%
  interval of the difference in region recall or F1 reaches about ±0.035. A smaller difference
  between two set-ups on this split could be chance. The fixes' +0.075 is about twice that, and
  its own interval excludes zero. A change to the skill expected to have a small effect needs
  repeated runs, or the larger test split.
- **A cheap confidence signal.** Regions that both runs drew match DisProt far more often than
  regions only one run drew: 127 of 198 (0.64) against 7 of 31 (0.23). The difference, 0.42,
  has a 95% interval of 0.18 to 0.62 over papers (the 31 come from 13 papers). Between the
  first and second runs, on the 35 papers with unchanged text, the gap points the same way but
  is less certain: 0.60 against 0.31, a difference of 0.30 (-0.01 to 0.54). Running each paper
  twice, two cents more with Flash off-peak, and marking the regions only one run drew would
  point a curator to the drafts that most need checking. Pooling the two runs would add little:
  recall 0.56 against 0.54.

## Where it goes wrong

DisProt has 147 regions from these papers. The first run found 69 and missed 78; the second
found 80 and missed 67:

| Why a DisProt region was missed | First run | Second run |
|---|---:|---:|
| The protein was annotated, but not this region | 38 (26 function) | 40 (28 function) |
| The protein was not annotated | 24 | 18 |
| The agent judged the paper not curatable | 10 (6 papers) | 9 (5 papers) |
| The paper could not be fetched | 6 (2 papers) | 0 |

Of the first run's 125 drafts, 69 match DisProt; of the second run's 140, 80. Of the others (56
and 60), 39 and 34 are for proteins DisProt does not have, 11 and 16 are new regions of DisProt
proteins, and 6 and 10 overlap a DisProt region with another term or evidence. All are counted
wrong until a curator judges them.

The causes, largest first, with the second run's figures where they differ:

1. **Partner chains in complexes (25 extra drafts in 3 papers; second run 23 in 5).** In
   structures of complexes the agent annotated the missing residues of every chain: the other
   PRC2 subunits beside EZH1 (15 drafts; 10 in the second run), the dynein heavy chain beside
   LIS1 (8), and NSD3 beside NSD2 (2). DisProt annotated one protein in each. The second run
   added two papers that the fixes opened up: NaV1.5 beside NaV1.2 (2 drafts), and the whole
   of HPV16's minor capsid protein L2 (473 residues), which the cryo-EM map of the capsid does
   not resolve (1). The skill says to annotate every unobserved segment of 10 or more residues in the
   paper's own structures, without saying which chains. The titles do not decide it: the dynein
   paper names both dynein and LIS1. **This needs a curation rule.**
2. **Function regions (26 misses; 28).** The agent finds structural states well but adds few
   function annotations (GO terms such as *protein binding* or *molecular function regulator*,
   and IDPO disorder functions): function recall 0.26 in both runs, precision 0.56 and 0.53.
3. **Accession choices (3 papers: 13 extras and the matching misses; second run 9 extras).**
   For Leishmania fructose-1,6-bisphosphatase, DisProt's accession O97193 has been deleted from
   UniProt, so no current accession can match. For trypanosome glutaredoxin 1 and Ross River
   virus nsP4 the first run chose the same protein from another strain: Q2UZM9 (*T. brucei
   brucei*) where DisProt has C9ZXG5 (*T. b. gambiense*), and P13888 (strain T48, which the
   paper names) where DisProt has P13887 (strain NB5092). The agent's residue numbers were
   checked against its own accession, so these may be right; each still counts as one miss and
   one extra per region. In the second run the agent made the same choice for nsP4, chose
   DisProt's accession for glutaredoxin 1, which exposed a numbering problem in DisProt, and
   declined the bisphosphatase paper for want of an accession (both below). A curator should
   decide, and the scorer could add a lenient match by sequence.
4. **PDB entries missing from the text (2 papers, 5 misses). Fixed.** The text of the PHB2
   crystal structure and of the Meckelin cryo-EM structure never names its PDB entry, so in the
   first run the agent concluded there was no disorder evidence. PDBe lists the entries by PMID
   (6IQE and 7FH1). With them in `paper.json`, the second run gave exactly DisProt's five
   regions.
5. **Rules the agent applied more strictly than DisProt (4 papers, 5 regions, in both runs).**
   The skill asks for experimental evidence in the paper itself. DisProt annotated:
   - R-spondin-1 131-146 as a disorder-to-order transition from the bound crystal structure, with
     the unbound state's flexibility cited from another paper (24349440);
   - a GO function for a region of a barley NAC transcription factor whose disorder is only
     predicted, from mutant phenotypes (27436280);
   - the SARS-CoV-2 spike furin site as a limited-proteolysis site, from a sequence analysis
     (32057769);
   - a 10-residue disordered tail from the NMR assignment of a folded protein, nsp7 (33219414).
6. **The wrong partner in a peptide complex (1 paper).** For a crystal of ERK2 with a bound
   RSK1 peptide (23519423), DisProt annotated the peptide's region of RSK1 as a binding region;
   the agent annotated ERK2's own unmodelled N-terminus, and in the second run also ERK2 179-189.

## What the second run found

1. **A DisProt entry that looks misnumbered (DP03391).** For trypanosome glutaredoxin 1
   (30209332) the second run used DisProt's accession, C9ZXG5 (*T. b. gambiense*, 212
   residues), and shifted the paper's residue numbers by 28 to fit it: the paper's disordered
   N-terminal extension, 42-76, became 70-104. The shift is right. Of 47 residue names in the
   paper (such as L65 and M77), 32 match C9ZXG5 shifted by 28 and 2 unshifted, while 34 match
   Q2UZM9 (*T. brucei*, 184 residues) unshifted: the paper numbers the shorter protein. DisProt's
   five regions from this paper (42-75, 42-76 and 65-76) use the paper's numbers on C9ZXG5's
   sequence, which DisProt stores and which has not changed in UniProt. On that sequence 42-76
   is a different stretch from the one the paper studied. If a curator agrees, the regions
   should move by 28 residues, or move to Q2UZM9. Until then the benchmark counts the agent's
   regions here as wrong.
2. **Fibroblast growth factor chains and isoforms (25232683).** The paper's two crystal
   structures each hold the C-terminal domain of a sodium channel (NaV1.2 or NaV1.5), calmodulin
   and a fibroblast growth factor homologous factor (FGF13 or FGF12). DisProt annotated NaV1.2
   and the unmodelled 34-residue C-terminal tail of each FGF, on isoform 2 of each (P61328-2 and
   Q92913-2) and in isoform numbering. The agent annotated NaV1.2, exactly, and NaV1.5, and wrote
   that the FGF chains have no disorder evidence. Its own skill says otherwise: SIFTS shows both
   tails unmodelled (FGF12 210-243 and FGF13 212-245 in canonical numbering). Had it annotated
   them, it would have used the canonical entries, which the scorer does not match to isoforms.
3. **A protein with no UniProt entry (28882541).** For Leishmania major fructose-1,6-
   bisphosphatase the first run used another species' entry (*L. infantum*, A4HSB4). The second
   searched UniProt, found no *L. major* entry, and declined to annotate. Its notes say that the
   paper does show disorder and that the accession may have been deleted, as it was (O97193,
   the one DisProt uses). That caution is right, but the only verdict it could give, *not
   curatable*, says the paper has no evidence, and a curator sorting by verdict would drop it. A
   fourth verdict, *protein not resolved*, would send such papers to a curator instead.

## Questions for the curators

1. In a structure of a complex, which chains should be annotated: only the protein the paper is
   about, or every chain with a long unmodelled stretch?
2. May a function be annotated on a region whose disorder is predicted, or shown in another
   paper?
3. May a transition be annotated from a bound-state structure when the unbound state is
   described in another paper?
4. When the paper's strain differs from the DisProt entry's, which accession wins?
5. Should DisProt entries with accessions deleted from UniProt (O97193) be remapped?
6. Should the regions of DP03391 move by 28 residues on C9ZXG5, or move to Q2UZM9, whose
   numbering is the paper's?
7. When a paper studies an isoform (FGF12B and FGF13U in 25232683), should the region go on the
   isoform's accession, as DisProt did, or on the canonical entry the structure maps to?

## Next

- Top up the DeepSeek account and run the third run's command again: only its three unfinished
  papers will run.
- Settle the questions above with Victoria and change the skill: which chains of a complex to
  annotate, when to add function regions, and a *protein not resolved* verdict. Then run the
  development split again, paired with the second run, twice if the expected change is small.
- Try the confidence signal: run each paper twice, and mark in the review app the regions only
  one run drew. Check on the test split that the gap in precision holds.
- Only then run the test split (150 papers), the negatives (30) and the 2025+ papers (55), with
  Opus beside the cheap models.

## Reproduce

    disprot-curation agent-run --run-id dev-deepseek-flash-1 --provider deepseek --model deepseek-v4-flash \
        --pmids-file benchmarks/splits/curation_dev.csv --confirm
    disprot-curation agent-run --run-id dev-deepseek-flash-closed --provider deepseek --model deepseek-v4-flash \
        --closed-book --pmids-file benchmarks/splits/curation_dev.csv --confirm
    disprot-curation agent-run --run-id dev-deepseek-flash-2 --provider deepseek --model deepseek-v4-flash \
        --pmids-file benchmarks/splits/curation_dev.csv --confirm
    disprot-curation agent-run --run-id dev-deepseek-flash-3 --provider deepseek --model deepseek-v4-flash \
        --pmids-file benchmarks/splits/curation_dev.csv --confirm
    python -m disprot_curation.bench.report --split dev --runs dev-deepseek-flash-1 dev-deepseek-flash-closed
    python -m disprot_curation.bench.report --split dev --runs dev-deepseek-flash-1 dev-deepseek-flash-2
    python -m disprot_curation.bench.report --split dev --runs dev-deepseek-flash-2 dev-deepseek-flash-3

The third run went as two processes of 20 papers each, which gives the same result: every paper
runs on its own. A run stops once it has cost $2 unless `--max-usd` says otherwise; at
DeepSeek's peak price the 40 papers cost about $1.70. It also stops when the provider refuses
the account (no credit, key refused, rate limit), and the same command run again does only the
unfinished papers. Scored results:
[first run and closed book](../../benchmarks/results/curation_dev_dev-deepseek-flash-1__dev-deepseek-flash-closed.json),
[first and second run](../../benchmarks/results/curation_dev_dev-deepseek-flash-1__dev-deepseek-flash-2.json),
[second and third run](../../benchmarks/results/curation_dev_dev-deepseek-flash-2__dev-deepseek-flash-3.json).
The comparison on the 37 papers both of the last two runs finished, and the agreement signal,
come from those per-paper scores and the runs' drafts:

    python -m disprot_curation.bench.repeat \
        benchmarks/results/curation_dev_dev-deepseek-flash-2__dev-deepseek-flash-3.json \
        dev-deepseek-flash-2 dev-deepseek-flash-3
    python -m disprot_curation.bench.repeat \
        benchmarks/results/curation_dev_dev-deepseek-flash-1__dev-deepseek-flash-2.json \
        dev-deepseek-flash-1 dev-deepseek-flash-2 --leave-out 23263184 25232683 31522117 34731008 33568731

The second command leaves out the five papers the fixes changed, which gives the figures for the
35 papers with unchanged text.

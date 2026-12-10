# The curation agent on the development split

10 December 2026. The curation skill ran unattended on the 40 papers of the development split
with DeepSeek V4 Flash, beside a closed-book baseline. The development split is the one the skill
may be tuned on; the 150-paper test split has not been run. How the splits were built and scored
is in [benchmarking.md](../benchmarking.md).

## Set-up

- **Papers**: `benchmarks/splits/curation_dev.csv`, 40 open-access papers frozen with the other
  splits. **Gold**: their 147 regions in the public DisProt release 2026_06 (validated, with a
  statement). A predicted region matches a DisProt region when they overlap with Jaccard at
  least 0.5, in the same protein and DisProt group (structural state, transition, function).
- **Agent**: DeepSeek V4 Flash in the same harness as the [trials](harness-trials.md): headless,
  one folder per paper, no web access, never shown DisProt's annotations. Every finished paper ran
  on one skill version (`ac631bd5`). Five papers first ran on the version before; they were run
  again so that the whole run uses one version, and their first outputs are kept aside.
- **Closed-book baseline**: the same model given only the PMID, title, journal and year, with
  no paper and no tools, to measure what it reproduces from memory.
- **Failures**: Europe PMC returns HTTP 500 for the full text of two papers (23263184 and
  25232683). They count as failures, as every unfinished paper does. A fallback to NCBI PMC's copy
  of the same article has been added since.

## Results

95% bootstrap intervals over papers in brackets.

| | DeepSeek V4 Flash | Closed book |
|---|---:|---:|
| Papers finished | 38 of 40 | 38 of 40 |
| Verdict correct (curatable or not) | 0.80 (0.68-0.93) | 0.00 |
| Protein F1 | 0.73 (0.60-0.85) | 0.00 |
| Residue F1 | 0.66 (0.50-0.83) | 0.00 |
| Region precision | 0.55 (0.42-0.73) | - |
| Region recall | 0.47 (0.34-0.62) | 0.00 |
| Region F1 | 0.51 (0.39-0.64) | 0.00 |
| Function region F1 | 0.36 (0.14-0.54) | 0.00 |
| Cost per paper | $0.038 | $0.003 |

- **What the agent writes is sound.** All 125 drafts had every quote found word for word in the
  paper, and code confirmed the residue numbers of all of them; one draft was blocked by the
  checks. In matched regions both boundaries were exact in 71% and within 3 residues in 90%. IDPO
  terms were exact in all 56 matched IDPO regions, GO terms in 9 of 13 (2 more were more specific
  terms), and the evidence (ECO) term in 78% (9% the same family, 13% different).
- **It does not curate from memory.** Without the paper, the model declined
  (`needs_full_text`) for 37 of 38 papers and drafted nothing. The scores come from reading.
- **By kind of evidence** (region F1): far-UV CD 0.74 (3 papers), NMR 0.66 (10), residues
  missing from a structure 0.46 (20), other 0.31 (7).
- **Cost and time**: $1.45 for the 38 papers. 36 of them ran in DeepSeek's peak hours at double
  price; at the off-peak price the run would cost about $0.74, two cents a paper. A paper took
  1.9 minutes and 31 turns on average.

## Where it goes wrong

DisProt has 147 regions from these papers; the agent found 69 and missed 78:

| Why a DisProt region was missed | Regions |
|---|---:|
| The protein was annotated, but not this region | 38, of which 26 are function regions |
| The protein was not annotated | 24 |
| The agent judged the paper not curatable | 10 (6 papers) |
| The paper could not be fetched | 6 (2 papers) |

Of the agent's 125 drafts, 69 match DisProt. Of the other 56, 39 are for proteins DisProt does not
have, 11 are new regions of DisProt proteins, and 6 overlap a DisProt region with another term or
evidence. All 56 are counted wrong until a curator judges them.

The causes, largest first:

1. **Partner chains in complexes (25 extra drafts, 3 papers).** In cryo-EM structures of
   complexes the agent annotated the missing residues of every chain: the other PRC2 subunits
   beside EZH1 (15 drafts), the dynein heavy chain beside LIS1 (8), and NSD3 beside NSD2 (2). DisProt
   annotated one protein in each. The skill says to annotate every unobserved segment of 10 or more
   residues in the paper's own structures, without saying which chains. The titles do not decide
   it: the dynein paper names both dynein and LIS1. **This needs a curation rule.**
2. **Function regions (26 misses).** The agent finds structural states well but adds few function
   annotations (GO terms such as *protein binding* or *molecular function regulator*, and IDPO
   disorder functions): function recall 0.27, precision 0.56.
3. **Accession choices (3 papers: 13 extras and the matching misses).** For Leishmania
   fructose-1,6-bisphosphatase, DisProt's accession O97193 has been deleted from UniProt, so no
   current accession can match. For trypanosome glutaredoxin 1 and Ross River virus nsP4 the agent
   chose the same protein from another strain: Q2UZM9 (*T. brucei brucei*) where DisProt has
   C9ZXG5 (*T. b. gambiense*), and P13888 (strain T48, which the paper names) where DisProt has
   P13887 (strain NB5092). The agent's residue numbers were checked against its own accession, so
   these may be right; each still counts as one miss and one extra per region. A curator should
   decide, and the scorer could add a lenient match by sequence.
4. **PDB entries missing from the text (2 papers, 5 misses).** The text of the PHB2 crystal
   structure and of the Meckelin cryo-EM structure never names its PDB entry, so the agent
   concluded there was no disorder evidence. PDBe lists the entries by PMID (6IQE and 7FH1), and
   SIFTS gives exactly DisProt's five regions from them. `paper.json` now lists the paper's PDBe
   entries, so the agent sees them whatever the text says.
5. **Rules the agent applied more strictly than DisProt (4 papers, 5 regions).** The skill asks
   for experimental evidence in the paper itself. DisProt annotated:
   - R-spondin-1 131-146 as a disorder-to-order transition from the bound crystal structure, with
     the unbound state's flexibility cited from another paper (24349440);
   - a GO function for a region of a barley NAC transcription factor whose disorder is only
     predicted, from mutant phenotypes (27436280);
   - the SARS-CoV-2 spike furin site as a limited-proteolysis site, from a sequence analysis
     (32057769);
   - a 10-residue disordered tail from the NMR assignment of a folded protein, nsp7 (33219414).
6. **The wrong partner in a peptide complex (1 paper).** For a crystal of ERK2 with a bound
   RSK1 peptide (23519423), DisProt annotated the peptide's region of RSK1 as a binding region;
   the agent annotated ERK2's own unmodelled N-terminus.

## Questions for the curators

1. In a structure of a complex, which chains should be annotated: only the protein the paper is
   about, or every chain with a long unmodelled stretch?
2. May a function be annotated on a region whose disorder is predicted, or shown in another
   paper?
3. May a transition be annotated from a bound-state structure when the unbound state is
   described in another paper?
4. When the paper's strain differs from the DisProt entry's, which accession wins?
5. Should DisProt entries with accessions deleted from UniProt (O97193) be remapped?

## Next

- Run the development split again with the two fixes made since (the PDBe entries and the NCBI
  fallback), and compare the runs paired by paper.
- Settle the questions above with Victoria, change the skill, and run the development split again.
- Only then run the test split (150 papers), the negatives (30) and the 2025+ papers (55), with
  Opus beside the cheap models.

## Reproduce

    disprot-curation agent-run --run-id dev-deepseek-flash-1 --provider deepseek --model deepseek-v4-flash \
        --pmids-file benchmarks/splits/curation_dev.csv --confirm
    disprot-curation agent-run --run-id dev-deepseek-flash-closed --provider deepseek --model deepseek-v4-flash \
        --closed-book --pmids-file benchmarks/splits/curation_dev.csv --confirm
    python -m disprot_curation.bench.report --split dev --runs dev-deepseek-flash-1 dev-deepseek-flash-closed

Scored results: [curation_dev_dev-deepseek-flash-1__dev-deepseek-flash-closed.json](../../benchmarks/results/curation_dev_dev-deepseek-flash-1__dev-deepseek-flash-closed.json).

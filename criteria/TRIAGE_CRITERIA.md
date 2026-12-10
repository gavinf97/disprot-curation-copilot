# DisProt literature triage criteria

Status: **draft 0.1, to be agreed with the DisProt lead curator.** Written from the curation team's
meeting. This file is given word for word to the triage model, and its sha256 is stored with every
answer, so any edit starts a new, separately counted version.

## The question

Does the paper report **its own experimental evidence** about the disorder of a **specific region
of a specific protein** (or of a whole protein), or about a function or structural transition
carried by such a region? That is what DisProt annotates: a structural state (disorder, molten
globule, pre-molten globule), a structural transition (disorder to order on binding, order to
disorder) or a disorder function (binding, flexible linker, entropic chain, display site for a
modification, condensate scaffold, self-inhibition, ...), each backed by an experiment.

Judge from the title and abstract only. Do not assume experiments the abstract does not mention.

## Classes (choose exactly one)

1. **`curatable_experimental`**: the authors' own experiments show that a named protein or a
   region of it is disordered, or show a disorder-related function or transition of that region.
   Typical methods: NMR, circular dichroism (CD), SAXS, smFRET or FRET, hydrogen-deuterium
   exchange (HDX-MS, NMR HDX), limited proteolysis, size-exclusion chromatography or gel
   filtration (anomalous size), fluorescence, EPR/DEER, analytical ultracentrifugation, X-ray or
   cryo-EM when the missing or fuzzy density is analysed or discussed as disorder, and
   mutagenesis or deletion that links a disordered region to its function. Experiments that use
   these methods but do not address disorder (for example NMR of a folded domain only) do not count.
2. **`structure_only_missing_residues`**: the only sign of disorder is residues missing from a
   deposited X-ray or cryo-EM model, with no other experiment on those residues and no analysis
   of them. DisProt accepts this evidence (ECO:0006220, ECO:0006224) but it yields less, so it is
   kept apart to be prioritised separately. A structure abstract that does not mention
   unmodelled, flexible or disordered parts is `not_relevant`.
3. **`prediction_only`**: disorder is discussed, but the evidence is only computational:
   disorder predictors (IUPred, PONDR, metapredict, MobiDB-lite, ...), AlphaFold confidence
   (pLDDT), sequence analysis, molecular dynamics or other simulation, or proteome-wide surveys.
4. **`not_relevant`**: no evidence about protein disorder: clinical, epidemiological or cell
   biology studies without region-level structural evidence, folded-domain structures, reviews,
   editorials, errata, retractions, and papers about disorder in non-proteins (RNA, polymers,
   materials).
5. **`undeterminable`**: the abstract is missing or too short to decide (a title alone, a
   one-line conference abstract). Not for ordinary judgement calls: decide those.

## Rules of thumb

- Experiments win: a paper with predictions **and** an experiment on disorder is `curatable_experimental`.
- The protein must be identifiable (a name, gene or clear description). A region is helpful but
  not required: a whole protein shown to be disordered counts.
- Calling a protein "intrinsically disordered" in the background is not evidence. The
  experiments reported in the paper must concern the disordered region or its function.
- Any organism counts, including viral proteins. Synthetic fragments of natural proteins count.
- A structure with missing residues **plus** an experiment on that region (mutagenesis, NMR,
  binding assay) or an analysis of the disorder is `curatable_experimental`.

## Invented examples (not real papers)

| Abstract says | Class |
|---|---|
| NMR and CD show that residues 1-80 of transcription factor Abc1 are disordered and fold into a helix on binding its partner. | `curatable_experimental` |
| smFRET shows the linker between the two domains of kinase Xyz behaves as an expanded chain; shortening it abolishes activity. | `curatable_experimental` |
| HDX-MS finds a rapidly exchanging C-terminal tail in enzyme Qrs2; deleting the tail stops membrane binding. | `curatable_experimental` |
| The phase-separating protein Lmn4 forms droplets in vitro; deleting its low-complexity N-terminal region (1-120) abolishes them. | `curatable_experimental` |
| Crystal structure of dehydrogenase Def at 1.9 Å; residues 1-35 and loop 210-224 were not modelled. | `structure_only_missing_residues` |
| AlphaFold and IUPred predict long disordered regions in 40% of the parasite's secreted proteins. | `prediction_only` |
| Molecular dynamics of the disordered repeat region of a microtubule-binding protein. | `prediction_only` |
| A randomised trial of drug X in heart failure. | `not_relevant` |
| Review of intrinsically disordered proteins in signalling. | `not_relevant` |
| Title "Disorder in protein Ghi7" and no abstract. | `undeterminable` |

## Open questions for the lead curator

Each has a provisional answer, which the triage model follows until the curator decides.

1. **Whole-protein IDPs.** Is a paper that shows a whole protein is disordered (for example by
   CD alone) curatable as a full-length region? *Provisional: yes, `curatable_experimental`.*
2. **Condensates.** When does a phase-separation paper count? *Provisional: only when an
   experiment ties condensate formation to a named disordered region (deletion, mutation,
   isolated region); localisation in condensates alone is `not_relevant`.*
3. **Reviews.** Should reviews get their own class, to mine for primary papers?
   *Provisional: `not_relevant`.*
4. **Brief discussion of missing density.** Is one sentence calling the unmodelled residues
   "flexible" enough to make a structure paper `curatable_experimental`?
   *Provisional: no, `structure_only_missing_residues` unless another experiment or a real
   analysis of the region is reported.*
5. **Evidence of order.** DisProt annotates order and transitions. Is a paper showing that a
   region predicted to be disordered is in fact folded curatable?
   *Provisional: yes, `curatable_experimental`, when the experiment addresses the predicted
   disorder.*
6. **Designed or de novo disordered sequences** that do not come from a natural protein.
   *Provisional: `not_relevant`.*
7. **Modification sites.** Are phosphorylation or other modification sites mapped in a
   disordered region, without structural evidence, enough? *Provisional: only if the abstract
   links the site to the region's disorder or to a disorder function; otherwise `not_relevant`.*

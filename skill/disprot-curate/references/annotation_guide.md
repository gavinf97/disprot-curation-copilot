# DisProt annotation rules, short version

From Quaglia F. et al., "Best practices for the manual curation of intrinsically disordered
proteins in DisProt", *Database* 2024, doi:10.1093/database/baae009, and the MIADE guidelines
(Mészáros B. et al., "MIADE metadata guidelines: Minimum Information About a Disorder
Experiment", bioRxiv 2022.07.12.495092). Where this file and those papers disagree, they win.

## What an annotation is

Each piece of evidence in DisProt has:

- **a protein**: a UniProt accession, Swiss-Prot preferred, canonical isoform;
- **a region**: start and end in the numbering of that UniProt canonical sequence;
- **a term**: from IDPO (structural state, structural transition, disorder function) or GO
  (molecular function, biological process, cellular component);
- **the experimental method**: an ECO term, the most specific one available;
- **the reference**: the paper (PMID);
- **statements**: sentences copied unmodified from the paper (publication statements), each with
  the section it comes from; a curator may add a curator statement in their own words;
- optionally **cross-references** (PDB, BMRB, EMDB, SASBDB, PCDDB, PhasePro, AmyPro, ELM),
  **interaction partners**, **sequence construct** changes, **experimental conditions** and
  **sample components** (MIADE).

One method gives one piece of evidence. In the guideline's example, the N-terminal region of ATI2
(residues 1-193) was shown disordered by SDS-PAGE, size-exclusion chromatography, far-UV CD, NMR
and temperature-induced unfolding: that is **five** annotations of the same region, each with its
own ECO term and statement.

## Structural states (IDPO)

- **disorder** (IDPO:0000002): lacks a stable 3D structure in isolation. Most annotations.
- **pre-molten globule** (IDPO:0000004): condensed but not compact, residual secondary structure.
- **molten globule** (IDPO:0000003): compact, native-like secondary structure, no fixed tertiary
  structure.
- **order** (IDPO:0000006): compact, stable 3D structure. Used when the paper shows a region of an
  IDP is ordered.

**Minimum length: 10 residues.** A shorter disordered stretch is not annotated as a state.

## Structural transitions (IDPO)

To a more ordered state (disorder to order, disorder to molten globule, molten globule to order,
...) or a more disordered one (order to disorder, ...). Typical case: an IDR folds on binding a
partner (disorder to order, IDPO:0000011), shown for example by NMR or a complex structure.

## Functions

- **IDPO disorder functions** arise from the disorder itself: entropic chain and its children
  (flexible linker/spacer IDPO:0000033, flexible N-terminal tail, flexible C-terminal tail),
  molecular recognition display sites (phosphorylation, glycosylation, acetylation, ...,
  limited proteolysis display site), self-regulatory activity (self-inhibition, self-activation),
  self-assembly.
- **GO**: the most specific child term. A binding function names the partner by its UniProt
  accession (interaction partner).
- **Minimum length: 5 residues.** In the guideline's example an ATG8-interacting motif at
  residues 14-17 of ATI2 was annotated as 13-18. Report the stated range; code widens it.

## Residue numbering

Papers often number residues differently from UniProt. The guideline's example: human
lymphotactin (P47992) residues "69-93" in the paper are numbered from the **mature** protein,
after a 21-residue signal peptide, so the DisProt region is shifted by 21. Check the UniProt
features (signal peptide, propeptide, initiator methionine) and the construct described in the
methods. In this project scripts do the mapping, and named residues (e.g. Tyr34) check it.

## Missing residues in structures

X-ray (ECO:0006220) and cryo-EM (ECO:0006224) structures where residues are not modelled are
evidence of disorder. The segment is computed from the deposited structure (SIFTS), in UniProt
numbering, without expression tags. The PDB id is added as a cross-reference.

## Statements

Copy and paste, unmodified, the sentences that best support the evidence for that region and
method, with their section (Results, Abstract, Discussion, Figure legend, Methods, ...). For
example, from the lymphotactin paper (Results): "No long-range NOEs were observed for the 9
N-terminal and 26 C-terminal residues."

## Sequence construct, conditions and components (MIADE)

When the construct differs from the UniProt sequence (tags and labels, mutations in HGVS form
such as p.M133L, post-translational modifications, non-standard residues), or the experiment's
conditions (pH, temperature, ionic strength, ...) or components (partner protein, nucleic acid,
lipid, small molecule, in-cell) matter for the result, mention them in the annotation's `note`
with the paper's words. The curator records them in DisProt's MIADE fields.

## Ambiguity flags

DisProt marks uncertain evidence with `AMBSEQ` (the sequence or numbering of the construct is
uncertain), `AMBLIT` (the authors are not definite) and `AMBEXP` (the experiment is ambiguous).

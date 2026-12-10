# Can SIFTS set missing-residue boundaries? Validation against DisProt

Results file: `benchmarks/results/coords_missing_residues_2026-12-10.json` (every sampled region with its
outcome, the summary, the seed and the snapshot it came from). Public release only.

## What was tested

About a third of DisProt's evidence is "residues missing from a structure": ECO:0006220 (X-ray,
missing residue coordinates; 3,663 public regions) and ECO:0006224 (cryo-EM; 625). The copilot does not
read these boundaries from the paper. It computes them from SIFTS, the PDBe residue-level mapping between
PDB entries and UniProt (`skill/disprot-curate/scripts/pdb_missing.py`, code in
`src/disprot_curation/coords/sifts.py`). This test asks: for regions DisProt already has, does SIFTS give
the same boundaries the curator chose?

## Method

- **Regions.** Public snapshot (`data/snapshot/public.sqlite`, built 2026-12-09): non-obsolete regions of
  non-obsolete entries with evidence ECO:0006220 or ECO:0006224 that cite at least one PDB entry: 3,142 X-ray
  and 605 cryo-EM regions. A random sample of 400, split in proportion (335 X-ray, 65 cryo-EM), seed 2026.
- **SIFTS.** For each PDB entry the region cites (up to 5), the per-entry file
  `https://www.ebi.ac.uk/pdbe/files/sifts/<pdb>.xml.gz` (works as documented; all 468 entries were found,
  files dated 2026-12-06). Residues annotated `Not_Observed` and mapped to the region's accession are joined
  into segments in UniProt numbering. Residues with no UniProt mapping (tags, linkers) are left out.
- **Combining chains.** An entry often has several chains of the protein. Four rules:
  - *best chain*: each chain on its own, keeping the one that matches DisProt best. An upper bound, since it
    uses the answer to pick the chain;
  - *first chain*: the first chain mapped to the protein;
  - *all chains*: residues observed in no chain (unobserved in every chain that contains them);
  - *any chain*: residues unobserved in at least one chain.
- **Scoring.** A region counts as *exact* if a segment has the same start and end, *within 3* if both ends are
  within 3 residues of one segment, and *Jaccard ≥ 0.5* if one segment shares at least half of the two
  ranges' combined residues. A region citing several entries keeps its best entry. Rates are out of every
  sampled region in the group, failures included, with 95% Wilson intervals.

## Results

| sample | rule | exact | both ends within 3 | Jaccard ≥ 0.5 |
|---|---|---|---|---|
| all 400 | best chain | **72.2%** (67.7–76.4) | **83.8%** (79.8–87.0) | **87.5%** (83.9–90.4) |
| | all chains | 67.2% (62.5–71.7) | 81.8% (77.7–85.2) | 86.2% (82.5–89.3) |
| | first chain | 66.8% (62.0–71.2) | 81.2% (77.1–84.8) | 86.5% (82.8–89.5) |
| | any chain | 61.0% (56.1–65.6) | 79.2% (75.0–82.9) | 86.5% (82.8–89.5) |
| X-ray, ECO:0006220 (335) | best chain | 69.6% (64.4–74.2) | 82.1% (77.6–85.8) | 86.6% (82.5–89.8) |
| | all chains | 64.2% (58.9–69.1) | 80.3% (75.7–84.2) | 85.4% (81.2–88.8) |
| cryo-EM, ECO:0006224 (65) | best chain | 86.2% (75.7–92.5) | 92.3% (83.2–96.7) | 92.3% (83.2–96.7) |
| | all chains | 83.1% (72.2–90.3) | 89.2% (79.4–94.7) | 90.8% (81.3–95.7) |

Where the chains of the cited entries agree, and where they do not (both groups only count regions whose
entry SIFTS maps to the region's accession):

| sample | best chain | all chains | first chain | any chain |
|---|---|---|---|---|
| chains agree, or one chain (238), exact | 76.1% (70.2–81.0) | 76.1% | 76.1% | 76.1% |
| chains agree, within 3 / Jaccard ≥ 0.5 | 88.7% / 92.0% | same | same | same |
| chains differ (141), exact | 76.6% (69.0–82.8) | 62.4% (54.2–70.0) | 61.0% (52.8–68.7) | 44.7% (36.7–52.9) |
| chains agree and the term is a structural state (219), exact | 78.1% (72.1–83.0) | same | same | same |
| the same 219, within 3 / Jaccard ≥ 0.5 | 90.9% (86.3–94.0) / 93.2% (89.0–95.8) | same | same | same |

By kind of term (best chain, exact): structural state 74.8% (70.0–79.0) of 357; function and transition
terms 51.2% (36.8–65.4) of 43.

What happened to the 111 regions that were not exact (best chain): 46 within 3 residues, 13 overlapping with
Jaccard ≥ 0.5, 2 spanning several segments, 9 inside a much longer segment or around a much shorter one,
3 other partial overlaps, 12 with no unobserved residue in the region, 5 in entries where every residue of the
protein is observed, 21 whose PDB entry SIFTS does not map to the region's accession. No SIFTS file was
missing and nothing failed.

The other direction: in the 440 entry-protein pairs, SIFTS finds 1,557 segments observed in no chain. 617 of
them (40%) are shorter than 10 residues. Of the 940 that are at least 10 long, 91.4% (89.4–93.0) overlap a
DisProt region of that protein with Jaccard ≥ 0.5. In entries DisProt cites, curators annotate nearly every
long missing segment.

## How curators set these boundaries

What SIFTS reports is what is missing from the model; the differences above are curator choices, and they
follow a few patterns.

- **One residue more or less at one end.** 35 of the 46 near misses differ at one end only. In 23 the DisProt
  region is the larger one. There is no single direction to correct for.
- **Met1 added.** When the construct starts at residue 2, the region sometimes starts at 1 (3 of 48 regions
  starting at 1).
- **Nine residues made ten.** Unobserved segments of 9 residues appear in DisProt as 10-residue regions
  (2 regions in the sample), just reaching the minimum length (below).
- **Chain choice.** When chains differ, DisProt usually follows one chain exactly (77%), but no rule that does
  not know the answer finds it: the all-chains rule reaches 62%, first chain 61%, any chain 45%.
- **Function and transition terms** are cut by function or by comparing structures, not at the
  missing-residue boundary.
- **Residues that are not in the entry at all.** 7 regions lie entirely outside the deposited sequence and 12
  partly: truncated constructs, or depositions that list only the modelled part. SIFTS cannot see these.
- **Another accession.** 21 regions cite an entry SIFTS maps to a different accession: 8 are DisProt isoform
  accessions (SIFTS maps the canonical one), the rest are orthologs, other strains or entries with no UniProt
  mapping.

### Examples (public regions)

| region | DisProt | SIFTS | what happened |
|---|---|---|---|
| DP01249r001 | P61073 1–26 | 2–26 in 3ODU, 3OE8 (constructs start at 2) | Met1 added |
| DP03293r003 | O43791 169–178 | 169–177 in both chains of 4J8Z | 9 residues made 10 (also DP04371r001: P40296 220–229, SIFTS 220–228 in 3UEP) |
| DP03271r004 | P21580 213–227 | 2VFJ: 213–227 in chains A–C, 215–227 in chain D | follows chains A–C; the all-chains rule gives 215–227 |
| DP00974r001 | P42866 1–51 | 4DKL's deposited sequence starts at 52 | not in the entry (also DP00633r002: Q09472 1–1045, cryo-EM 6K4N, sequence 1046–1664 only) |
| DP03885r008, DP03885r009 | P49902 489–510, 537–553 | one segment 489–561 in 6DE2; parts observed in 6DDO | structural transition, split by comparing entries |
| DP04078r004 | P35790-2 131–140 | 2CKP maps to canonical P35790 | isoform numbering |
| DP01564r001 | Q12905 362–390 (human) | 4AT7 is the mouse protein (Q9CXY6, Q9Z1X4) | ortholog structure |
| DP02759r002 | Q14181 79–156 (disorder function) | 1–156 in 4Y97 | part of a segment, cut by function |
| DP00179r013 | P01094 2–32 (molecular function) | residue 2 and 32–34 in 1DPJ | the whole peptide, spanning two segments |
| DP00687r001 | P08067 81–92 | every residue observed in 1EZV | evidence not in this entry; check the paper |

## The minimum length

None of the 3,332 structural-state regions in the population is shorter than 10 residues (7 of 415
function and transition regions are). `pdb_missing.py` therefore marks segments under 10 residues
`short: true` (change it with `--min-length`). It does not lengthen or merge them: that is a curator decision.

## What this means for the agent

SIFTS can set the boundaries of a drafted missing-residue region, still shown to a curator like every draft,
when all of these hold:

1. `pdb_missing.py` says `status: ok` (SIFTS maps the entry to the paper's accession);
2. `chains_agree: true` (or the paper names the chain);
3. the segment is at least 10 residues long;
4. the claim is a structural state (disorder), not a function or transition.

For the 219 sampled regions where 1, 2 and 4 held, DisProt's boundaries were exact
in 78% (72–83), within 3 residues in 91% and overlapping by half or more in 93%. The rest are mostly
one-residue choices a curator may make, and the agent must not imitate them by shifting or stretching a
segment.

A curator must check when:

- **the chains differ.** Show each chain's segments and the all-chains segment, which is the best automatic
  guess (62% exact) and not good enough to apply;
- **SIFTS does not map the entry to the accession** (isoform, ortholog, other strain). Do not transfer numbers
  between accessions;
- **the paper claims disorder for residues that are not in the deposited sequence.** SIFTS cannot support it,
  so the region needs another source;
- **a segment is shorter than 10 residues**, or the term is a function or transition.

## Coordinates from the paper's text

Ranges the paper states in its own numbering go through `map_coordinates.py` (`coords/mapping.py`): the
UniProt, mature, construct, PDB author and unknown frames, residues the paper names (Tyr34) checked against
the UniProt sequence, and the statuses ok, mapped, ambiguous and failed. Every result says how it was obtained.
For PDB author numbering, note that SIFTS gives no author number for unobserved residues, which are the ones
papers usually cite ("residues 1–20 were not visible"); those numbers come from the PDBe API residue listing
(`https://www.ebi.ac.uk/pdbe/api/pdb/entry/residue_listing/<pdb>`), never from interpolation.
The unit tests in `tests/test_coords.py` cover each frame, the small shifts tried when named residues fail
(initiator methionine, signal peptide, propeptide), ambiguity and bounds. They have not yet been measured on
real papers: that needs the paper texts and is left to the end-to-end benchmark.

## Reproduce

    python -m disprot_curation.coords.validate --n 400 --seed 2026

The first run downloads the SIFTS files (468 files, 49 MB, at most 2 requests per second) into
`data/cache/sifts/`. Later runs read the cache; `DISPROT_CURATION_OFFLINE=1` makes sure nothing is downloaded.

## Questions for the DisProt team

1. Should Met1 be added when the construct starts at residue 2?
2. Is stretching a 9-residue segment to 10 accepted practice, or should such segments be left out?
3. When chains differ, which chain should be used: chain A, the longest segment, or the one the paper
   discusses?
4. Residues absent from the deposited sequence: is the missing-residue evidence code right for them?
5. Structures of an isoform or ortholog: should the copilot transfer boundaries by sequence alignment, or
   always leave them to a curator?

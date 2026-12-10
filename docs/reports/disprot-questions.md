# Questions and suggested fixes for the DisProt team

*Written for the DisProt curators and developers. Figures come from the public DisProt release
(snapshot downloaded 9 December 2026) unless stated otherwise. Items that concern the
infrastructure are shared with the team directly, not here.*

## 1. Hand-off of AI-assisted annotations

1. Is the external-submission intake (`/api/v2/external-submission`) still in use, and could it
   receive AI-drafted regions after a curator has reviewed them here? What payload does it accept
   today?
2. Where should AI provenance live on a region (tool, model, run, reviewing curator), so that it
   survives validation and CAID can filter or stratify on it? The export
   ([review-app.md](../review-app.md)) currently adds a top-level `ai_provenance` block and a
   `user` block for the reviewing curator to each submission, and an `ext_submit_id` made from
   the draft id. Would the intake accept these, or should they go elsewhere?
3. Could the project get a dev instance URL and an API key limited to dev, to test a round trip
   before anything goes near production?
4. For the review-existing mode: when a curator accepts a suggestion, should it reach DisProt as
   an amendment through the same intake, or does the curator apply it in the DisProt interface?

## 2. Curation rules the agent needs pinned down

1. **Missing residues in structures (ECO:0006220, ECO:0006224).** Is there a minimum resolution
   or segment length beyond the 10-residue rule? Must the authors say the segment is disordered,
   or is absence from the model enough? With several chains, is a segment annotated when it is
   missing in one chain, or only in all of them?
2. **Statements.** Which statement types may be used, and is a statement from a figure legend or
   table acceptable on its own? Is there a maximum length?
3. **Isoforms.** When a paper studies a non-canonical isoform, is the annotation mapped to the
   canonical sequence or to the isoform accession? For the canonical sequence itself, the public
   release uses both forms: 11 entries are filed under `P12345-1` and the rest under `P12345`
   (for example, the current Nogo entry DP01855 is `Q9NQC3-1`, while the obsolete DP00524 was
   `Q9NQC3`). Our tools treat the two forms as one protein. Which form should new annotations use?
   On the development split, DisProt filed the unmodelled tails of FGF12 and FGF13 from PMID
   25232683 under isoform 2 of each (`P61328-2`, `Q92913-2`) in isoform numbering, while SIFTS
   maps the structures to the canonical entries.
4. **Function regions shorter than 5 residues.** The guidelines widen them (an ATG8-interacting
   motif at 14-17 became 13-18). Is there a preferred way to widen: one residue on each side, or
   only up to 5?
5. **Reviews and papers that re-analyse published data.** Curatable or not?
6. **Complexes.** In a structure of a complex, which chains are annotated: only the protein the
   paper is about, or every chain with a long unmodelled stretch? On the development split the
   agent annotated every chain, and DisProt had annotated one protein per paper (for example
   EZH1, not the other PRC2 subunits).
7. **Evidence from other papers.** May a function be annotated on a region whose disorder is only
   predicted, or shown in another paper (a barley NAC transcription factor, PMID 27436280)? May
   a disorder-to-order transition be annotated from a bound-state structure when the unbound
   state is described elsewhere (R-spondin-1, PMID 24349440)?
8. **Strains.** When the paper's strain differs from the DisProt entry's (Ross River virus nsP4:
   the paper names strain T48, the entry is strain NB5092), which accession should be used?

The development-split report, [curation-dev.md](curation-dev.md), gives the cases in full.

## 3. Vocabulary

1. DisProt lists IDPO:0000061 to IDPO:0000065 (condensate assembler, driver, co-driver,
   regulator, client) as available on the curation interface, but the IDPO release of
   2026-11-03 marks them obsolete. No public region uses them yet. Which source is authoritative
   for new annotations?
2. 61 non-obsolete public regions use legacy term ids without the `IDPO:` prefix (for example
   `00076`, "Disorder"), and 61 use legacy evidence ids without the `ECO:` prefix (for example
   `00120`, "Nuclear magnetic resonance"). Could they be remapped to current ids?
3. The legacy "Interaction partner" namespace still holds 8 public regions. Is it retired?

## 4. Data in the public release

| Observation | Count |
|---|---:|
| Non-obsolete regions | 14,234 |
| of which not validated | 6,768 |
| of which without a statement | 1,811 |
| Region ids used by two regions | 132 ids (264 regions) |
| Regions whose reference source is `mobidb` / `doi` | 20 / 3 |

Cross-reference database names are not uniform: `PDB` and `pdb`; `imex`, `imex ` and ` imex`
(with spaces); `uniprot`; `undefined`; and identifiers in the database field (`PMC2756293`,
`PMID`, `PMCID`). A fixed list of database names would make cross-references easier to use and
to check.

The duplicated region ids matter for anyone joining on `region_id`: this project keys regions
by entry and position instead.

**Accessions UniProt no longer has.** 48 non-obsolete public entries, with 145 regions, are filed
under a UniProt accession that UniProt has since deleted (47) or demerged (1). An example is the
Leishmania fructose-1,6-bisphosphatase entry DP03801 (O97193). 32 more such entries are already
obsolete in DisProt (21 deleted, 9 merged, 2 demerged). The list is in
[uniprot-inactive-accessions.csv](uniprot-inactive-accessions.csv), and
`disprot-curation uniprot-status` repeats the check (UniProt, 10 December 2026). Deleted
sequences stay in UniParc, so each entry can be checked for a current accession with the same
sequence. Until then, an annotation made under a current accession does not match the entry (this
cost the agent one paper on the development split).

**Regions that look misnumbered.** A statement is quoted from the paper, so the residues it names
are in the paper's numbering. Where a paper numbers a protein differently from UniProt (a mature
protein without its signal peptide, a shorter isoform, a construct), the region should move to
UniProt's numbering while the statement stays as written. In 9 entry-paper pairs of the public
release (34 regions), the region boundaries are still the paper's numbers, and the residues the
statements name fit the stored sequence only after a shift:

| Entry | PMID | Shift | What does not fit |
|---|---|---:|---|
| DP00033, growth hormone receptor (P10912) | 25846210 | +18 | The constructs Ser270-Ser370 and Val361-Pro620 start at Ile270 and Asp361 of the stored sequence; after the signal peptide, at Ser288 and Val379 |
| DP01106, prolactin receptor (P16471) | 25846210 | +24 | 11 of 12 named residues fit after the signal peptide, none before |
| DP03659, FKBP8 (Q14318) | 20707607, 24145868 | +57 | The papers number FKBP38, which starts at Met58 of the canonical sequence: every named residue fits at +57 (16 of 16, and 11 of 11) |
| DP02711, tripeptidyl peptidase II (Q9V6K1) | 20676100 | +87 | Loop L1, Glu408-Gly417, is Met408 to Asp417 in the stored sequence |
| DP00023, 17-beta-hydroxysteroid dehydrogenase 1 (P14061) | 9525918 | +1 | Phe192, Met193 and Lys195 of the 191-199 loop each sit one residue on: the paper does not count the initiator Met |

The full list is in [statement-residue-check.csv](statement-residue-check.csv), with 16 more
pairs where the statements show a shift but do not give the boundaries, so the check cannot tell
whether the regions were moved. `disprot-curation statement-residues` repeats the check on the
public snapshot, with no network. Every row needs a curator's look before anything changes. Three
of the unclear regions (DP03653, PMID 31004454) are in this project's frozen test split; its
adjudication step will check them.

The curation agent found a case the check cannot see, because the paper's strain differs at some
of the named residues. DP03391 (C9ZXG5, trypanosome glutaredoxin 1, *T. b. gambiense*, 212
residues) has five regions from PMID 30209332 at 42-75, 42-76 and 65-76. These are the paper's
numbers for the 184-residue *T. brucei* protein (Q2UZM9), which starts 28 residues later: of 47
residue names in the paper, 32 match C9ZXG5 shifted by 28 and 2 unshifted. The sequence DisProt
stores for DP03391 is C9ZXG5's, unchanged in UniProt, so on it 42-76 is a different stretch from
the paper's disordered N-terminal extension (70-104). See [curation-dev.md](curation-dev.md).

## 5. Public API and downloads

1. `https://disprot.org/api` returns an error (HTTP 500), although the routes under it work.
2. The OpenAPI file is not valid JSON, and its list of releases stops at 2022_03.
3. `/list_ids` returns 2,023 ids, fewer than the entries in the current release.
4. The GAF export carries a fixed 2022 date.
5. The 2026_06 release notes give two different sets of counts.

## 6. DisTriage (SIBiLS)

1. The DisTriage page says the prototype "should be delivered in 2027", while DisProt's notes
   describe it as released. Which is current?
2. DisTriage's own README says that from 3 August to 26 October 2026 the service ran the wrong
   model and every score was capped at 0.5. Were papers from those weeks used for curation, and
   will they be re-scored?
3. Can the job API (score a given list of PMIDs) be reached from outside the SIB network?

## 7. Access for this project

1. This project reads DisProt only through a local snapshot and never writes. A read-only
   database user, or a nightly dump of the needed collections, would make that guarantee
   independent of our code. Which do you prefer?
2. Are changes planned to curator login (Google, ORCID), or to merging the curator and public
   interfaces, that would affect a hand-off?

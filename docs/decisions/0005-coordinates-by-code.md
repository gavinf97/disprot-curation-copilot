# 5. Residue numbers and missing residues are computed by code

**Date:** 2026-12-09. **Status:** accepted.

**Context.** Wrong residue numbering is the costliest curation error. Papers number residues in
the construct, the PDB entry, the mature protein or UniProt, often without saying which.

**Decision.** The agent reports the range exactly as the paper states it, the numbering frame it
believes applies, and any residues the paper names. Code maps to UniProt and checks the named
residues; if nothing anchors the mapping, the draft is marked AMBSEQ and cannot be accepted
until a curator confirms it. Missing residues in a structure come from SIFTS, not from the
model. No disorder predictor or AlphaFold confidence is used anywhere, because CAID uses DisProt
as ground truth.

**Consequences.** Some drafts need a curator's numbering check; none is shifted silently.

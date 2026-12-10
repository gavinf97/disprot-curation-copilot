"""Residue numbers by code, never by the model.

uniprot   UniProtKB entries (sequence, processing features, merged or deleted accessions) and search
sifts     PDB to UniProt residue mapping from SIFTS: unobserved (missing) residues per chain
mapping   map_range: a paper's residue range in its own numbering -> UniProt numbering, with a status
resolve   UniProt candidates for a protein, with the DisProt id if one exists (no annotations)
validate  benchmark: how well SIFTS reproduces DisProt's missing-residue regions (public data only)
net, cli  polite cached downloads; JSON output for the skill's scripts
"""

#!/usr/bin/env python3
"""Residues of a protein missing from a PDB model (no coordinates), from SIFTS. Prints one JSON object.

    pdb_missing.py --pdb 5EFM --acc Q14457 [--chain A] [--min-length 10]

For each chain mapped to the accession: the UniProt range the construct covers, and the observed and
unobserved segments in UniProt numbering. `all_chains` gives the residues observed in no chain.
Residues with no UniProt mapping (expression tags, linkers) are left out. Each unobserved segment
says where it lies in the construct, and `short: true` flags segments under --min-length (default
10): DisProt structural-state regions are at least 10 residues long. Use these numbers for
missing-residue evidence instead of reading them from the paper.

Exit 0 when SIFTS maps the entry to the accession, 1 otherwise.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from disprot_curation.coords import cli, sifts  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = cli.Parser(description="Unobserved residues of a protein in a PDB entry, from SIFTS (JSON on stdout).")
    parser.add_argument("--pdb", required=True, help="PDB id, e.g. 5EFM")
    parser.add_argument("--acc", required=True, help="UniProt accession")
    parser.add_argument("--chain", help="author chain id (default: every chain mapped to the accession)")
    parser.add_argument("--min-length", type=int, default=10, help="flag shorter segments (default 10)")
    args = parser.parse_args(argv)
    return cli.run(lambda: sifts.missing_residues(args.pdb, args.acc.strip().upper(), args.chain, args.min_length),
                   lambda result: result["status"] == "ok")


if __name__ == "__main__":
    raise SystemExit(main())

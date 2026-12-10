#!/usr/bin/env python3
"""Residues of a protein missing from a PDB model (no coordinates), from SIFTS. Prints one JSON object.

    pdb_missing.py --pdb 5EFM --acc Q14457 [--chain A] [--min-length 10]
    pdb_missing.py --pdb 4A14 2XT3 --acc Q2M1P5      # several entries of the same paper

For each chain mapped to the accession: the UniProt range the construct covers, and the observed and
unobserved segments in UniProt numbering. `all_chains` gives the residues observed in no chain.
Residues with no UniProt mapping (expression tags, linkers) are left out. Each unobserved segment
says where it lies in the construct, and `short: true` flags segments under --min-length (default
10): DisProt structural-state regions are at least 10 residues long. Use these numbers for
missing-residue evidence instead of reading them from the paper.

With several entries, `entries` holds each entry's result and `merged` groups the stretches that
overlap across entries: `common` is the run of residues missing in all of them, and `use` is `common`
when it is at least --min-length long (otherwise null: take the segment of the entry the paper
describes). DisProt makes one region per stretch and cross-references every entry.

Exit 0 when SIFTS maps the entry (any entry) to the accession, 1 otherwise.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from disprot_curation.coords import cli, sifts  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = cli.Parser(description="Unobserved residues of a protein in a PDB entry, from SIFTS (JSON on stdout).")
    parser.add_argument("--pdb", required=True, nargs="+", help="PDB id(s), e.g. 5EFM, or several of the same paper")
    parser.add_argument("--acc", required=True, help="UniProt accession")
    parser.add_argument("--chain", help="author chain id (default: every chain mapped to the accession)")
    parser.add_argument("--min-length", type=int, default=10, help="flag shorter segments (default 10)")
    args = parser.parse_args(argv)
    acc = args.acc.strip().upper()
    if len(args.pdb) == 1:
        return cli.run(lambda: sifts.missing_residues(args.pdb[0], acc, args.chain, args.min_length),
                       lambda result: result["status"] == "ok")

    def several() -> dict:
        results = [sifts.missing_residues(pdb, acc, args.chain, args.min_length) for pdb in args.pdb]
        return {"acc": acc, "entries": results, "merged": sifts.merge_entries(results, args.min_length),
                "status": "ok" if any(r["status"] == "ok" for r in results) else "not_mapped",
                "min_length": args.min_length}

    return cli.run(several, lambda result: result["status"] == "ok")


if __name__ == "__main__":
    raise SystemExit(main())

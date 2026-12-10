#!/usr/bin/env python3
"""UniProt candidates for the paper's protein, and whether DisProt has an entry. Prints one JSON object.

    resolve_protein.py --query "Beclin 1" --organism "Homo sapiens"
    resolve_protein.py --acc Q14457

Reviewed (Swiss-Prot) entries come first; prefer them. An accession is checked: a merged or
secondary accession is followed to its current entry and a note says so; deleted or split entries
are reported. `disprot_id` is set when DisProt's public release already has an entry for the
accession. Its annotations are deliberately not shown.

Exit 0 when at least one candidate is found, 1 otherwise.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from disprot_curation.coords import cli  # noqa: E402
from disprot_curation.coords.resolve import resolve_protein  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = cli.Parser(description="UniProt candidates for a protein (JSON on stdout).")
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument("--query", help="protein or gene name as the paper gives it")
    what.add_argument("--acc", help="a UniProt accession to check")
    parser.add_argument("--organism", help='scientific name ("Homo sapiens") or NCBI taxon id ("9606")')
    parser.add_argument("--limit", type=int, default=10, help="most candidates to list (default 10)")
    args = parser.parse_args(argv)
    return cli.run(lambda: resolve_protein(query=args.query, organism=args.organism, acc=args.acc, limit=args.limit),
                   lambda result: bool(result["candidates"]))


if __name__ == "__main__":
    raise SystemExit(main())

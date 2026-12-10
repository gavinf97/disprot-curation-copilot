#!/usr/bin/env python3
"""Map a residue range from a paper to UniProt numbering. Prints one JSON object.

Frames: uniprot, mature (after signal or transit peptide and propeptide), construct, pdb_author,
unknown. Name residues the paper gives in the same numbering (--residue Y34 --residue Tyr40), with
the wild-type amino acid (for a Y34F mutant give Y34): they are checked against the UniProt sequence
and decide between possible shifts.

    map_coordinates.py --acc Q14457 --start 141 --end 156 --frame uniprot --residue T141
    map_coordinates.py --acc P01308 --start 1 --end 30 --frame mature
    map_coordinates.py --acc Q14457 --start 1 --end 16 --frame construct --offset 140
    map_coordinates.py --acc Q14457 --start 1 --end 16 --frame construct --construct-seq MHHHHHHTDTLLDQ...
    map_coordinates.py --acc Q14457 --start 1 --end 16 --frame construct --fragment 1:TDTLLDQLDTQLNVTE
    map_coordinates.py --acc Q14457 --start 141 --end 156 --frame pdb_author --pdb 5EFM [--chain A]

Status: ok (UniProt numbering, named residues match), mapped (converted by `method`), ambiguous
(`candidates` lists the possibilities), failed. Exit 0 for ok or mapped, 1 otherwise. Use start and
end only when the status is ok or mapped, copy method and notes into the draft, and never adjust
the numbers by hand.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from disprot_curation.coords import cli  # noqa: E402
from disprot_curation.coords.mapping import FRAMES, map_range  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = cli.Parser(description="Map a residue range from a paper to UniProt numbering (JSON on stdout).")
    parser.add_argument("--acc", required=True, help="UniProt accession")
    parser.add_argument("--start", type=int, required=True, help="first residue, as the paper numbers it")
    parser.add_argument("--end", type=int, required=True, help="last residue, as the paper numbers it")
    parser.add_argument("--frame", required=True, choices=FRAMES, help="which numbering the paper uses")
    parser.add_argument("--residue", action="append", default=[], metavar="Y34",
                        help="a wild-type residue the paper names, in the same numbering (repeat for more)")
    parser.add_argument("--offset", type=int, help="construct frame: UniProt position minus paper position")
    parser.add_argument("--construct-seq", help="construct frame: the construct's full sequence (residue 1 first)")
    parser.add_argument("--fragment", action="append", default=[], metavar="[N:]SEQ",
                        help="construct frame: a sequence from the paper starting at paper residue N "
                             "(default: --start); repeat for more")
    parser.add_argument("--pdb", help="pdb_author frame: PDB id")
    parser.add_argument("--chain", help="pdb_author frame: author chain id (default: every chain of the protein)")
    args = parser.parse_args(argv)
    return cli.run(
        lambda: map_range(args.acc, args.start, args.end, args.frame, named_residues=args.residue,
                          offset=args.offset, construct_sequence=args.construct_seq, fragments=args.fragment,
                          pdb_id=args.pdb, chain=args.chain),
        lambda result: result["status"] in ("ok", "mapped"))


if __name__ == "__main__":
    raise SystemExit(main())

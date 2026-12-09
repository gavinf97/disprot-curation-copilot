#!/usr/bin/env python3
"""Check your output for one paper before you finish. Fix every blocking problem and run again.

    scripts/run validate_output output.json [--text main.txt]

Checks the JSON schema; that every term is in DisProt's vocabulary and in the right namespace;
that every statement is found word for word in main.txt; residue ranges (mapped to UniProt,
inside the sequence, at least 10 residues for a structural state); and the verdict.
Prints {ok, blocking, warnings}. Exit 1 if anything is blocking.
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import emit  # noqa: E402

from disprot_curation.agent.checks import check_output  # noqa: E402


def protein_lengths(accs):
    """UniProt sequence lengths, when the coordinates module and network are available."""
    try:
        from disprot_curation.coords.uniprot import fetch_entry
    except ImportError:
        return {}
    out = {}
    for acc in accs:
        try:
            entry = fetch_entry(acc)
            out[acc] = entry.get("length") if isinstance(entry, dict) else getattr(entry, "length", None)
        except Exception:  # noqa: BLE001 - a missing length only skips one check
            continue
    return {k: v for k, v in out.items() if v}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("output")
    parser.add_argument("--text", default="main.txt")
    args = parser.parse_args(argv)
    try:
        output = json.loads(Path(args.output).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return emit({"ok": False, "blocking": [f"Cannot read {args.output}: {exc}"], "warnings": []}, 1)
    text_path = Path(args.text)
    text = text_path.read_text(encoding="utf-8") if text_path.exists() else None
    paper = Path(args.text).with_name("paper.json")
    pmid = json.loads(paper.read_text()).get("pmid") if paper.exists() else None
    accs = {a.get("acc") for a in output.get("annotations", []) if isinstance(a, dict)}
    report = check_output(output, text, lengths=protein_lengths(accs), pmid=pmid)
    if text is None:
        report["warnings"].insert(0, f"{args.text} not found: statements were not checked")
    return emit({"ok": report["ok"], "blocking": report["blocking"], "warnings": report["warnings"]},
                0 if report["ok"] else 1)


if __name__ == "__main__":
    sys.exit(main())

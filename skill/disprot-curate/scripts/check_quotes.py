#!/usr/bin/env python3
"""Check that statements appear word for word in the paper text.

    scripts/run check_quotes --text main.txt --quote "Residues 1-50 gave no long-range NOEs"
    scripts/run check_quotes --text main.txt output.json     # every statement and protein quote

Spaces, line breaks, ligatures, quote marks and dashes are ignored when comparing; nothing else
is. Each result names the section (or page) where the quote was found, so you can give the
statement its DisProt type. Exit 1 if any quote was not found.
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import emit  # noqa: E402

from disprot_curation.papers.text import Quotes  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("output", nargs="?", help="The output JSON to check (all statements)")
    parser.add_argument("--text", default="main.txt", help="Paper text (default: main.txt)")
    parser.add_argument("--quote", action="append", default=[], help="A quote to check (repeatable)")
    args = parser.parse_args(argv)
    try:
        quotes = Quotes(Path(args.text).read_text(encoding="utf-8"))
    except OSError as exc:
        return emit({"error": f"Cannot read the paper text: {exc}"}, 1)

    items = [{"where": f"--quote {i + 1}", "text": q} for i, q in enumerate(args.quote)]
    if args.output:
        try:
            data = json.loads(Path(args.output).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return emit({"error": f"Cannot read {args.output}: {exc}"}, 1)
        for i, p in enumerate(data.get("proteins", [])):
            items.append({"where": f"proteins[{i}].evidence_quote", "text": p.get("evidence_quote", "")})
        for i, a in enumerate(data.get("annotations", [])):
            for j, s in enumerate(a.get("statement", [])):
                if s.get("type") != "Curator statement":
                    items.append({"where": f"annotations[{i}].statement[{j}]", "text": s.get("text", ""), "type": s.get("type")})
    if not items:
        return emit({"error": "Nothing to check: give --quote or an output file."}, 1)

    results = []
    for item in items:
        found = quotes.find(item["text"])
        row = {**item, "text": item["text"][:120], "found": found["found"], "section": found["label"]}
        if found["found"] and item.get("type") and found["type"] and found["type"] not in (item["type"], "Article"):
            row["type_note"] = f"typed {item['type']} but found in {found['type']}"
        if not found["found"]:
            row["reason"] = found["reason"]
        results.append(row)
    missing = sum(not r["found"] for r in results)
    return emit({"checked": len(results), "not_found": missing, "results": results}, 1 if missing else 0)


if __name__ == "__main__":
    sys.exit(main())

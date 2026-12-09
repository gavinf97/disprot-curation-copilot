#!/usr/bin/env python3
"""Find IDPO, ECO and GO terms that DisProt annotations may use.

    scripts/run search_terms --ontology ECO --q "circular dichroism"
    scripts/run search_terms --ontology IDPO --namespace "Disorder function" --q linker
    scripts/run search_terms --ontology GO --namespace "Molecular function" --q "protein binding"
    scripts/run search_terms --id GO:0005515 --neighbours 1    # broader and narrower terms
    scripts/run search_terms --id ECO:0006165                  # one term's details

IDPO and ECO results are limited to DisProt's curation interface. GO covers all of GO (DisProt
usage is shown, so prefer a term DisProt already uses when it fits equally well). Results are
sorted: exact name first, then most used in DisProt.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import emit  # noqa: E402

from disprot_curation.agent.vocabulary import AGENT_NAMESPACES, Vocabulary  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--q", help="Words to search for in term names and synonyms")
    parser.add_argument("--ontology", choices=["IDPO", "ECO", "GO"])
    parser.add_argument("--namespace", choices=AGENT_NAMESPACES)
    parser.add_argument("--id", help="Show one term (with --neighbours: its broader and narrower terms)")
    parser.add_argument("--neighbours", type=int, default=0, choices=[0, 1, 2])
    parser.add_argument("--limit", type=int, default=15)
    args = parser.parse_args(argv)
    vocab = Vocabulary()
    if args.id:
        info = vocab.info(args.id)
        if info is None:
            return emit({"error": f"Unknown term {args.id}"}, 1)
        out = {"term": info}
        if args.neighbours:
            out["neighbours"] = vocab.neighbours(args.id, args.neighbours)[: max(args.limit, 30)]
        return emit(out)
    if not (args.q and args.ontology):
        return emit({"error": "Give --q and --ontology, or --id."}, 1)
    hits = vocab.search(args.q, args.ontology, args.namespace, args.limit)
    keep = ("id", "name", "namespace", "used_in_disprot", "obsolete_in_ontology", "definition")
    return emit({"query": args.q, "ontology": args.ontology, "namespace": args.namespace,
                 "results": [{k: h[k] for k in keep} for h in hits]})


if __name__ == "__main__":
    sys.exit(main())

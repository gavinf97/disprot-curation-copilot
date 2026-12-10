"""One entry point, `disprot-curation <command> [options]`, for the module command lines.

Each command runs a module exactly as `python -m <module>` would, so `--help` after a command
shows that module's own options.
"""

from __future__ import annotations

import importlib.util
import runpy
import sys

# command: (module, one-line description). Grouped in pipeline order.
COMMANDS: dict[str, tuple[str, str]] = {
    # Local copies of DisProt and the ontologies
    "snapshot-public": ("disprot_curation.snapshot.public_api", "Download a public DisProt release (disprot.org API)"),
    "snapshot-build": ("disprot_curation.snapshot.build", "Build a local read-only SQLite snapshot from downloaded files"),
    "snapshot-export": ("disprot_curation.snapshot.export_moros", "Maintainers only: read-only export of curator data (dry run unless --run)"),
    "uniprot-status": ("disprot_curation.snapshot.uniprot_status", "List public DisProt entries whose UniProt accession is no longer active"),
    "ontologies": ("disprot_curation.ontology", "Download the IDPO, ECO and GO ontology files"),
    # Intake and triage
    "intake-distriage": ("disprot_curation.intake.distriage", "Add DisTriage weekly lists to the local paper queue"),
    "intake-pmids": ("disprot_curation.intake.pmids", "Add a list of PMIDs to the local paper queue"),
    "distriage-xref": ("disprot_curation.intake.xref", "Compare DisTriage weekly lists with the public DisProt release"),
    "triage": ("disprot_curation.triage.runner", "Second triage layer with a cheap model (needs a spending cap)"),
    "triage-bench": ("disprot_curation.triage.benchmark", "Score triage against the frozen DisTriage test split"),
    # Papers, coordinates and the curation agent
    "fetch-paper": ("disprot_curation.papers.fetch", "Save a paper's text (Europe PMC open access, or a PDF in the inbox)"),
    "coords-validate": ("disprot_curation.coords.validate", "Check SIFTS missing-residue mapping against public DisProt regions"),
    "agent-run": ("disprot_curation.agent.run", "Run the curation skill headless on one or more papers"),
    # Review and hand-off
    "review": ("disprot_curation.review.app", "Open the review app on 127.0.0.1"),
    "review-demo": ("disprot_curation.review.demo", "Create demo drafts from public data to try the review app"),
    "export": ("disprot_curation.handoff.export", "Export approved annotations in DisProt's submission format"),
    # Review-existing mode
    "audit": ("disprot_curation.audit.compare", "Compare human annotations with blind agent drafts; write suggestions"),
    "audit-history": ("disprot_curation.audit.history", "Find corrections between two public releases (audit benchmark)"),
    "statement-residues": ("disprot_curation.audit.statement_residues", "Find public regions left in a paper's numbering on another sequence"),
    # Benchmarks and reports
    "bench-gold": ("disprot_curation.bench.splits", "Build the frozen curation benchmark splits from public data"),
    "bench-report": ("disprot_curation.bench.report", "Score curation runs against a frozen split"),
    "bench-repeat": ("disprot_curation.bench.repeat", "Compare two runs of one set-up: run-to-run variation, and drafts both runs made"),
    "bench-adjudicate": ("disprot_curation.bench.adjudicate", "Export or import curator judgements on unmatched predictions"),
    "report-licensing": ("disprot_curation.reports.licensing", "Literature access and licensing of the papers behind DisProt"),
}


def usage() -> str:
    width = max(len(c) for c in COMMANDS)
    lines = ["usage: disprot-curation <command> [options]", "", "commands:"]
    for name, (module, text) in COMMANDS.items():
        missing = "" if importlib.util.find_spec(module) else "  (not installed yet)"
        lines.append(f"  {name.ljust(width)}  {text}{missing}")
    lines += ["", "Run `disprot-curation <command> --help` for a command's options."]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in {"-h", "--help", "help"}:
        print(usage())
        return 0
    name, rest = argv[0], argv[1:]
    if name not in COMMANDS:
        print(f"Unknown command: {name}\n\n{usage()}", file=sys.stderr)
        return 2
    module = COMMANDS[name][0]
    if importlib.util.find_spec(module) is None:
        print(f"{name}: module {module} is not available in this version.", file=sys.stderr)
        return 2
    sys.argv = [f"disprot-curation {name}", *rest]
    try:
        runpy.run_module(module, run_name="__main__", alter_sys=True)
    except SystemExit as exit_:
        code = exit_.code
        return code if isinstance(code, int) else (0 if code is None else 1)
    return 0


if __name__ == "__main__":
    sys.exit(main())

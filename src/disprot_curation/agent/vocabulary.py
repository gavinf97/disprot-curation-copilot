"""DisProt's annotation vocabulary for the agent: IDPO and ECO terms on the curation interface,
and GO terms, with how often DisProt uses each.

Terms come from the snapshot's `terms` table (DisProt's own list) and definitions from the
IDPO, ECO and GO ontology files. Only term usage counts are read, never regions.

    python -m disprot_curation.agent.vocabulary --write   # regenerate references/vocabulary.md
"""

from __future__ import annotations

import argparse
import re
import sys
from functools import cached_property
from pathlib import Path

from disprot_curation import config, ontology
from disprot_curation.snapshot.reader import Snapshot

ID_PATTERN = re.compile(r"^(IDPO|ECO|GO):\d{7}$")
GO_NAMESPACES = {"molecular_function": "Molecular function", "biological_process": "Biological process",
                 "cellular_component": "Cellular component"}
AGENT_NAMESPACES = ("Structural state", "Structural transition", "Disorder function",
                    "Molecular function", "Biological process", "Cellular component")
# Roots that say nothing more than the namespace itself.
TOO_GENERAL = {"IDPO:0000001", "IDPO:0000010", "IDPO:0000029", "GO:0003674", "GO:0008150",
               "GO:0005575", "GO:0005488"}
EXPERIMENTAL_ECO = "ECO:0000006"  # experimental evidence
REFERENCE_MD = config.REPO_ROOT / "skill" / "disprot-curate" / "references" / "vocabulary.md"


def open_snapshot() -> Snapshot:
    """The public snapshot when present (same answers on every machine), else whatever exists."""
    return Snapshot.open("public") if config.public_snapshot_path().exists() else Snapshot.open("best")


class Vocabulary:
    def __init__(self, snapshot: Snapshot | None = None) -> None:
        self.snapshot = snapshot or open_snapshot()

    @cached_property
    def _rows(self) -> dict[str, dict]:
        rows = self.snapshot.conn.execute("SELECT * FROM terms").fetchall()
        return {r["term_id"]: dict(r) for r in rows}

    def ontology(self, name: str) -> ontology.Ontology | None:
        try:
            return ontology.load(name)
        except FileNotFoundError:
            return None

    def info(self, term_id: str) -> dict | None:
        """What is known about a term, or None if it is neither in DisProt's list nor in GO."""
        term_id = term_id.strip()
        row = self._rows.get(term_id)
        prefix = term_id.split(":")[0] if ":" in term_id else ""
        onto = self.ontology(prefix) if prefix in ("IDPO", "ECO", "GO") else None
        term = onto.get(term_id) if onto else None
        if row is None and term is None:
            return None
        namespace = (row or {}).get("term_namespace") or ""
        if prefix == "GO" and term is not None:
            namespace = GO_NAMESPACES.get(term.namespace, namespace)
        if prefix == "ECO":
            namespace = "Evidence code"
        on_interface = bool((row or {}).get("on_curation_interface")) if prefix in ("IDPO", "ECO") else term is not None
        return {
            "id": term_id,
            "name": (row or {}).get("term_name") or (term.name if term else ""),
            "namespace": namespace,
            "ontology": prefix,
            "on_curation_interface": on_interface and bool(ID_PATTERN.match(term_id)),
            "used_in_disprot": int((row or {}).get("n_regions") or 0),
            "obsolete_in_ontology": bool(term.obsolete) if term else None,
            "replaced_by": list(term.replaced_by) if term else [],
            "definition": (term.definition if term else "")[:300],
        }

    def search(self, query: str, ontology_name: str, namespace: str | None = None, limit: int = 15) -> list[dict]:
        """Terms the agent may use, best first: exact name, then most used in DisProt."""
        ontology_name = ontology_name.upper()
        words = [w for w in query.lower().split() if w]
        if ontology_name == "GO":
            onto = self.ontology("GO")
            go_namespace = {v: k for k, v in GO_NAMESPACES.items()}.get(namespace or "")
            hits = [self.info(t.id) for t in (onto.search(query, go_namespace, limit=200) if onto else [])]
            hits = [h for h in hits if h]
        else:
            hits = []
            for term_id in self._rows:
                info = self.info(term_id)
                if not info or info["ontology"] != ontology_name or not info["on_curation_interface"]:
                    continue
                if namespace and info["namespace"] != namespace:
                    continue
                onto = self.ontology(ontology_name)
                term = onto.get(term_id) if onto else None
                hay = " ".join([term_id.lower(), info["name"].lower(), *(s.lower() for s in (term.synonyms if term else []))])
                if all(w in hay for w in words):
                    hits.append(info)
        q = query.lower().strip()
        hits.sort(key=lambda h: (h["name"].lower() != q, -h["used_in_disprot"], len(h["name"])))
        return hits[:limit]

    def neighbours(self, term_id: str, steps: int = 1) -> list[dict]:
        """Parents and children up to `steps` is_a edges away (to move to a more or less specific term)."""
        prefix = term_id.split(":")[0]
        onto = self.ontology(prefix)
        if not onto or not onto.get(term_id):
            return []
        out = []
        for other in sorted(onto.neighbours(term_id, steps)):
            info = self.info(other)
            if info and not info["obsolete_in_ontology"]:
                info["relation"] = onto.related(term_id, other)
                out.append(info)
        return out

    def is_experimental_evidence(self, eco_id: str) -> bool | None:
        onto = self.ontology("ECO")
        if not onto or not onto.get(eco_id):
            return None
        return EXPERIMENTAL_ECO in onto.ancestors(eco_id, include_self=True)

    def write_reference(self, path: Path = REFERENCE_MD, eco_top: int = 60, go_top: int = 25) -> None:
        """A short Markdown list of the vocabulary the agent will need most often."""
        rows = [self.info(t) for t in self._rows]
        rows = [r for r in rows if r and ID_PATTERN.match(r["id"])]
        meta = self.snapshot.meta()
        download = meta.get("download_manifest") or {}
        when = str(download.get("downloaded_at", meta.get("built_at", "")))[:10]
        lines = [
            "# DisProt vocabulary (generated)",
            "",
            f"Generated by `python -m disprot_curation.agent.vocabulary --write` from the {meta.get('kind', '')} "
            f"DisProt snapshot (release '{download.get('release', 'unknown')}', downloaded {when}) and the "
            "IDPO, ECO and GO ontology files. "
            "\"Used\" is the number of DisProt regions with the term. Search for anything else with "
            "`scripts/run search_terms`.",
            "",
        ]
        for namespace in ("Structural state", "Structural transition", "Disorder function"):
            lines += [f"## IDPO: {namespace}", "", "| id | name | used |", "|---|---|---|"]
            chosen = [r for r in rows if r["ontology"] == "IDPO" and r["namespace"] == namespace and r["on_curation_interface"]]
            for r in sorted(chosen, key=lambda r: (-r["used_in_disprot"], r["name"])):
                flag = " (obsolete in IDPO)" if r["obsolete_in_ontology"] else ""
                lines.append(f"| {r['id']} | {r['name']}{flag} | {r['used_in_disprot']} |")
            lines.append("")
        lines += [f"## ECO: the {eco_top} evidence codes DisProt uses most", "", "| id | name | used |", "|---|---|---|"]
        eco = [r for r in rows if r["ontology"] == "ECO" and r["on_curation_interface"] and r["used_in_disprot"]]
        for r in sorted(eco, key=lambda r: -r["used_in_disprot"])[:eco_top]:
            lines.append(f"| {r['id']} | {r['name']} | {r['used_in_disprot']} |")
        lines.append("")
        for namespace in ("Molecular function", "Biological process", "Cellular component"):
            lines += [f"## GO {namespace}: the {go_top} terms DisProt uses most", "", "| id | name | used |", "|---|---|---|"]
            go = [r for r in rows if r["ontology"] == "GO" and r["namespace"] == namespace and r["used_in_disprot"]]
            for r in sorted(go, key=lambda r: -r["used_in_disprot"])[:go_top]:
                lines.append(f"| {r['id']} | {r['name']} | {r['used_in_disprot']} |")
            lines.append("")
        path.write_text("\n".join(lines))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--write", action="store_true", help=f"Write {REFERENCE_MD.relative_to(config.REPO_ROOT)}")
    args = parser.parse_args(argv)
    if args.write:
        Vocabulary().write_reference()
        print(REFERENCE_MD)
    return 0


if __name__ == "__main__":
    sys.exit(main())

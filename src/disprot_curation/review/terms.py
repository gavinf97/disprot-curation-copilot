"""Term pickers: DisProt's vocabulary (IDPO, ECO) and GO terms from the snapshot, wider GO from the
local GO file when it has been downloaded (data/ontologies/go-basic.obo). Never downloads anything.

Synonyms come from the local IDPO and ECO files when present ("NMR" finds the nuclear magnetic
resonance evidence terms), but only terms in DisProt's own vocabulary are offered.
"""

from __future__ import annotations

import logging
import threading

from disprot_curation import ontology
from disprot_curation.snapshot.reader import Snapshot

log = logging.getLogger(__name__)

# Namespaces a region term may come from. DisProt files every GO term under Disorder function.
REGION_NAMESPACES = {
    "IDPO": ("Structural state", "Structural transition", "Disorder function"),
    "GO": ("Molecular function", "Biological process", "Cellular component"),
}
EVIDENCE_NAMESPACE = "Evidence code"
GO_NAMESPACES = {
    "molecular_function": "Molecular function",
    "biological_process": "Biological process",
    "cellular_component": "Cellular component",
}


def disprot_namespace(term: dict) -> str:
    if str(term.get("term_ontology", "")).upper() == "GO":
        return "Disorder function"
    return str(term.get("term_namespace") or "")


def hidden(row: dict) -> bool:
    """DisProt does not offer the term on its curation interface (same rule as Snapshot.search_terms)."""
    if row.get("hidden"):
        return True
    flag = row.get("on_curation_interface")
    if flag is None:
        flag = row.get("accessible_by_curators")
    return flag is not None and not flag


def offered(row: dict | None, ontology_name: str) -> bool:
    """A current term DisProt offers for this use (legacy ids like 00076 and hidden terms are left out)."""
    if not row or ":" not in str(row.get("term_id") or "") or hidden(row):
        return False
    onto = str(row.get("term_ontology") or "").upper()
    if onto != ontology_name:
        return False
    if onto == "ECO":
        return row.get("term_namespace") == EVIDENCE_NAMESPACE
    return row.get("term_namespace") in REGION_NAMESPACES.get(onto, ())


def _public(row: dict, source: str = "DisProt") -> dict:
    keys = ("term_id", "term_name", "term_namespace", "term_ontology", "n_regions", "go_evidence_code")
    return {**{k: row.get(k) for k in keys}, "hidden": hidden(row), "source": source}


class Terms:
    """Term search and lookup for the review app and the export."""

    def __init__(self, snapshot: Snapshot | None) -> None:
        self.snapshot = snapshot
        self._lock = threading.Lock()

    def _obo(self, name: str):
        path = ontology.obo_path(name)
        if not path.is_file():
            return None
        with self._lock:  # The GO file takes a second to read; read it once.
            try:
                return ontology.load(name, str(path))
            except OSError:
                log.warning("the %s file could not be read", name)
                return None

    def go_available(self) -> bool:
        return ontology.obo_path("GO").is_file()

    def _snapshot_term(self, term_id: str) -> dict | None:
        return self.snapshot.term(term_id) if self.snapshot is not None else None

    def search(self, q: str, ontologies: list[str], namespace: str | None = None, limit: int = 20) -> list[dict]:
        q = (q or "").strip()
        if not q:
            return []
        found: dict[str, dict] = {}
        for name in ontologies:
            rows: list[dict] = []
            if self.snapshot is not None:
                rows += self.snapshot.search_terms(q, ontology=name, namespace=namespace or None, limit=limit * 3)
            obo = self._obo(name) if name in ("IDPO", "ECO") else None
            if obo is not None:
                rows += [r for t in obo.search(q, limit=limit * 3) if (r := self._snapshot_term(t.id))]
            for row in rows:
                if offered(row, name) and (not namespace or row.get("term_namespace") == namespace):
                    found.setdefault(row["term_id"], _public(row))
        if "GO" in ontologies and len(found) < limit and len(q) >= 3:
            go = self._obo("GO")
            wanted = {v: k for k, v in GO_NAMESPACES.items()}.get(namespace or "")
            if go is not None and (not namespace or wanted):
                for term in go.search(q, namespace=wanted, limit=limit):
                    if term.id not in found and term.namespace in GO_NAMESPACES:
                        found[term.id] = {"term_id": term.id, "term_name": term.name,
                                          "term_namespace": GO_NAMESPACES[term.namespace], "term_ontology": "GO",
                                          "n_regions": 0, "go_evidence_code": None, "source": "GO"}
        out = sorted(found.values(),
                     key=lambda t: (t["term_name"].lower() != q.lower(), -(t.get("n_regions") or 0), len(t["term_name"])))
        return out[:limit]

    def get(self, term_id: str) -> dict | None:
        """A term by id: the snapshot first, then the local GO file."""
        if not term_id:
            return None
        row = self._snapshot_term(term_id)
        if row:
            return _public(row)
        if term_id.startswith("GO:"):
            go = self._obo("GO")
            term = go.get(term_id) if go is not None else None
            if term is not None and not term.obsolete and term.namespace in GO_NAMESPACES:
                return {"term_id": term.id, "term_name": term.name, "term_namespace": GO_NAMESPACES[term.namespace],
                        "term_ontology": "GO", "n_regions": 0, "go_evidence_code": None, "source": "GO"}
        return None

    def region_term(self, term_id: str) -> dict:
        """The term for a region (IDPO structural state, transition or function, or GO), else ValueError."""
        term = self.get(term_id)
        onto = str((term or {}).get("term_ontology") or "").upper()
        if term is None or not offered(term, onto) or onto not in REGION_NAMESPACES:
            raise ValueError(f"{term_id} is not a region term DisProt offers. Pick one from the list.")
        return {**term, "disprot_namespace": disprot_namespace(term)}

    def evidence(self, ec_id: str) -> dict:
        """An ECO evidence term from DisProt's list, else ValueError."""
        term = self.get(ec_id)
        if not offered(term, "ECO"):
            raise ValueError(f"{ec_id} is not an ECO evidence term DisProt offers. Pick one from the list.")
        return term

    def details(self, term_id: str, ontology_name: str) -> dict:
        """Definition and obsolete flag from the local OBO file, when present (for the export)."""
        name = str(ontology_name or "").upper()
        obo = self._obo(name) if name in ("IDPO", "GO", "ECO") else None
        term = obo.get(term_id) if obo is not None else None
        if term is None:
            return {}
        return {"definition": term.definition or None, "obsolete": term.obsolete}

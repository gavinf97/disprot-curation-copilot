"""IDPO, ECO and GO graphs from their OBO releases, for term search, neighbours and scoring.

Files are downloaded once into data/ontologies/ (or passed explicitly). Only `is_a` edges are
followed for ancestry; `part_of` is kept separately because GO scoring by ancestry should not
silently cross relation types.

    from disprot_curation.ontology import load
    eco = load("ECO")
    eco.ancestors("ECO:0006220")
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import requests

from disprot_curation import config

SOURCES = {
    "IDPO": "http://purl.obolibrary.org/obo/idpo.obo",
    "ECO": "http://purl.obolibrary.org/obo/eco.obo",
    "GO": "http://purl.obolibrary.org/obo/go/go-basic.obo",
}


@dataclass
class Term:
    id: str
    name: str = ""
    namespace: str = ""
    definition: str = ""
    is_a: list[str] = field(default_factory=list)
    part_of: list[str] = field(default_factory=list)
    synonyms: list[str] = field(default_factory=list)
    obsolete: bool = False
    replaced_by: list[str] = field(default_factory=list)
    alt_ids: list[str] = field(default_factory=list)


@dataclass
class Ontology:
    name: str
    version: str
    terms: dict[str, Term]
    children: dict[str, list[str]]

    def get(self, term_id: str) -> Term | None:
        if term_id in self.terms:
            return self.terms[term_id]
        return self._alt.get(term_id) if hasattr(self, "_alt") else None

    def ancestors(self, term_id: str, include_self: bool = False, with_part_of: bool = False) -> set[str]:
        seen: set[str] = set()
        queue = deque([term_id])
        while queue:
            cur = queue.popleft()
            term = self.get(cur)
            if term is None:
                continue
            parents = term.is_a + (term.part_of if with_part_of else [])
            for p in parents:
                if p not in seen:
                    seen.add(p)
                    queue.append(p)
        if include_self:
            seen.add(term_id)
        return seen

    def descendants(self, term_id: str, include_self: bool = False) -> set[str]:
        seen: set[str] = set()
        queue = deque([term_id])
        while queue:
            for c in self.children.get(queue.popleft(), []):
                if c not in seen:
                    seen.add(c)
                    queue.append(c)
        if include_self:
            seen.add(term_id)
        return seen

    def depth_to(self, term_id: str, ancestor: str) -> int | None:
        """Number of is_a steps from term up to ancestor, or None."""
        if term_id == ancestor:
            return 0
        queue = deque([(term_id, 0)])
        seen = {term_id}
        while queue:
            cur, d = queue.popleft()
            term = self.get(cur)
            if term is None:
                continue
            for p in term.is_a:
                if p == ancestor:
                    return d + 1
                if p not in seen:
                    seen.add(p)
                    queue.append((p, d + 1))
        return None

    def distance(self, a: str, b: str) -> int | None:
        """Shortest is_a path between two terms through a common ancestor (0 when equal)."""
        if a == b:
            return 0
        up_a = {a: 0}
        queue = deque([a])
        while queue:
            cur = queue.popleft()
            t = self.get(cur)
            for p in (t.is_a if t else []):
                if p not in up_a:
                    up_a[p] = up_a[cur] + 1
                    queue.append(p)
        best = None
        up_b = {b: 0}
        queue = deque([b])
        while queue:
            cur = queue.popleft()
            if cur in up_a:
                total = up_a[cur] + up_b[cur]
                best = total if best is None else min(best, total)
            t = self.get(cur)
            for p in (t.is_a if t else []):
                if p not in up_b:
                    up_b[p] = up_b[cur] + 1
                    queue.append(p)
        return best

    def related(self, a: str, b: str) -> str:
        """exact, ancestor (b is above a), descendant (b is below a), sibling, or unrelated."""
        if a == b:
            return "exact"
        if b in self.ancestors(a):
            return "ancestor"
        if a in self.ancestors(b):
            return "descendant"
        pa = set(self.get(a).is_a) if self.get(a) else set()
        pb = set(self.get(b).is_a) if self.get(b) else set()
        if pa & pb:
            return "sibling"
        return "unrelated"

    def neighbours(self, term_id: str, steps: int = 1) -> set[str]:
        """Terms within `steps` is_a edges, up or down."""
        out: set[str] = set()
        frontier = {term_id}
        for _ in range(steps):
            nxt: set[str] = set()
            for cur in frontier:
                t = self.get(cur)
                if t:
                    nxt.update(t.is_a)
                nxt.update(self.children.get(cur, []))
            nxt -= out | {term_id}
            out |= nxt
            frontier = nxt
        return out

    def search(self, query: str, namespace: str | None = None, limit: int = 20,
               include_obsolete: bool = False) -> list[Term]:
        words = [w for w in query.lower().split() if w]
        hits = []
        for t in self.terms.values():
            if t.obsolete and not include_obsolete:
                continue
            if namespace and t.namespace != namespace:
                continue
            hay = " ".join([t.id.lower(), t.name.lower(), *[s.lower() for s in t.synonyms]])
            if all(w in hay for w in words):
                exact_name = t.name.lower() == query.lower()
                hits.append((0 if exact_name else 1, len(t.name), t))
        hits.sort(key=lambda h: (h[0], h[1]))
        return [h[2] for h in hits[:limit]]


def parse_obo(text: str, name: str) -> Ontology:
    terms: dict[str, Term] = {}
    version = ""
    cur: Term | None = None
    in_term = False
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("data-version:") and not version:
            version = line.split(":", 1)[1].strip()
        if line.startswith("["):
            if cur and in_term:
                terms[cur.id] = cur
            in_term = line == "[Term]"
            cur = Term(id="") if in_term else None
            continue
        if not in_term or cur is None or ":" not in line:
            continue
        key, value = line.split(":", 1)
        value = value.strip()
        if key == "id":
            cur.id = value
        elif key == "name":
            cur.name = value
        elif key == "namespace":
            cur.namespace = value
        elif key == "def":
            cur.definition = value.split('"')[1] if value.count('"') >= 2 else value
        elif key == "is_a":
            cur.is_a.append(value.split("!")[0].strip().split()[0])
        elif key == "relationship" and value.startswith("part_of"):
            cur.part_of.append(value.split()[1])
        elif key == "synonym" and value.count('"') >= 2:
            cur.synonyms.append(value.split('"')[1])
        elif key == "is_obsolete" and value == "true":
            cur.obsolete = True
        elif key == "replaced_by":
            cur.replaced_by.append(value.split()[0])
        elif key == "alt_id":
            cur.alt_ids.append(value.split()[0])
    if cur and in_term:
        terms[cur.id] = cur
    terms = {k: v for k, v in terms.items() if k}
    children: dict[str, list[str]] = {}
    for t in terms.values():
        for p in t.is_a:
            children.setdefault(p, []).append(t.id)
    onto = Ontology(name=name, version=version, terms=terms, children=children)
    onto._alt = {alt: t for t in terms.values() for alt in t.alt_ids}  # type: ignore[attr-defined]
    return onto


def obo_path(name: str) -> Path:
    return config.ontology_dir() / Path(SOURCES[name]).name


def download(name: str, force: bool = False) -> Path:
    path = obo_path(name)
    if path.is_file() and not force:
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(3):
        try:
            r = requests.get(SOURCES[name], timeout=300, headers={"User-Agent": config.USER_AGENT})
            r.raise_for_status()
            tmp = path.with_suffix(".part")
            tmp.write_bytes(r.content)
            tmp.replace(path)
            return path
        except requests.RequestException:
            if attempt == 2:
                raise
            time.sleep(5)
    return path


@lru_cache(maxsize=4)
def load(name: str, path: str | None = None) -> Ontology:
    """IDPO, ECO or GO. Downloads the OBO file on first use unless a path is given."""
    p = Path(path) if path else download(name)
    return parse_obo(p.read_text(encoding="utf-8", errors="replace"), name)


def main(argv: list[str] | None = None) -> int:
    import argparse
    import json

    parser = argparse.ArgumentParser(description="Download the IDPO, ECO and GO OBO files into data/ontologies/.")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    out = {}
    for name in SOURCES:
        path = download(name, force=args.force)
        onto = load(name)
        out[name] = {"path": str(path), "version": onto.version, "terms": len(onto.terms)}
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

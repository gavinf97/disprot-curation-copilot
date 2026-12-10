"""Vocabulary rules shared by the benchmark (bench/) and review-existing mode (audit/).

Scoring and suggestions must agree on what "same group", "related term" and "same kind of
evidence" mean, so those rules live here, once:

* NAMESPACE_GROUP: DisProt's three annotation groups. GO terms count as "Disorder function", as
  they do on disprot.org.
* LEGACY_TERMS, LEGACY_EVIDENCE_FAMILY: ids from DisProt's pre-IDPO/ECO vocabulary that still
  appear on some public regions.
* DISORDER_STATES / ORDER_STATES: which structural-state terms count as disorder and as order.
* ECO_FAMILIES: experimental method families, defined by ECO ancestor terms (see the table).
* Vocab: term relations and ECO families from the IDPO, ECO and GO graphs (ontology.py).
"""

from __future__ import annotations

import re

from disprot_curation import ontology
from disprot_curation.ontology import Ontology

# ── Namespaces ────────────────────────────────────────────────────────────────────────────────

NAMESPACE_GROUP = {
    "Structural state": "Structural state",
    "Structural transition": "Structural transition",
    "Disorder function": "Disorder function",
    "Molecular function": "Disorder function",
    "Biological process": "Disorder function",
    "Cellular component": "Disorder function",
}
FUNCTION_GROUP = "Disorder function"
STATE_GROUP = "Structural state"

# ── Legacy DisProt ids ────────────────────────────────────────────────────────────────────────

# Pre-IDPO DisProt term ids still present on some public regions, mapped to IDPO by meaning.
# Ids not listed (e.g. "00009 Assembler") have no single IDPO equivalent and are compared as-is.
LEGACY_TERMS = {
    "00076": "IDPO:0000002",  # Disorder -> disorder state
    "00077": "IDPO:0000003",  # Molten globule -> molten globule state
    "00050": "IDPO:0000011",  # Disorder to order
    "00056": "IDPO:0000014",  # Order to disorder
    "00001": "IDPO:0000030",  # Entropic chain -> entropic chain function
    "00003": "IDPO:0000030",  # Entropic bristle (a synonym of entropic chain function)
    "00004": "IDPO:0000030",  # Entropic clock (a synonym of entropic chain function)
    "00002": "IDPO:0000033",  # Flexible linker/spacer -> entropic chain function in flexible linker
}

# Disorder-type structural states: IDPO "disorder state" and its children (molten globule,
# pre-molten globule, random coil). tests/test_bench.py checks this against the IDPO file.
DISORDER_STATES = frozenset({"IDPO:0000002", "IDPO:0000003", "IDPO:0000004", "IDPO:0000005"})
ORDER_STATES = frozenset({"IDPO:0000006"})

# ── Evidence (ECO) method families ────────────────────────────────────────────────────────────

# A code belongs to the FIRST family whose anchor is the code itself or one of its is_a ancestors
# in ECO. Order matters: specific families come before the general ones that contain them
# (missing residues before X-ray; SAXS before light scattering; CD before other spectroscopy).
ECO_FAMILIES: tuple[tuple[str, tuple[str, ...], str], ...] = (
    ("xray_missing_residues", ("ECO:0006187",), "X-ray structure with missing residue coordinates"),
    ("cryoem_missing_residues", ("ECO:0006189",), "cryo-EM structure with missing residue coordinates"),
    ("nmr", ("ECO:0001105",), "nuclear magnetic resonance (incl. HSQC, NMR-based H/D exchange)"),
    ("epr", ("ECO:0006253",), "electron paramagnetic resonance"),
    ("cd", ("ECO:0006177",), "circular dichroism (far- and near-UV)"),
    ("saxs_sans", ("ECO:0006182", "ECO:0006184"), "small-angle X-ray or neutron scattering"),
    ("xray", ("ECO:0001034",), "crystallography, other than missing residues"),
    ("em", ("ECO:0005033",), "electron microscopy, other than missing residues"),
    ("fluorescence", ("ECO:0001115", "ECO:0001048"), "fluorescence, incl. FRET and smFRET"),
    ("mass_spectrometry", ("ECO:0001096",), "mass spectrometry, incl. HDX-MS"),
    ("proteolysis", ("ECO:0001547",), "protease sensitivity / protein cleavage assay"),
    ("light_scattering", ("ECO:0007061",), "dynamic or static light scattering"),
    ("chromatography", ("ECO:0000325",), "chromatography, incl. size exclusion"),
    ("hydrodynamics", ("ECO:0006247",), "analytical ultracentrifugation"),
    ("other_spectroscopy", ("ECO:0001126", "ECO:0005504"), "other spectroscopy (FTIR, Raman, ...)"),
    ("mutagenesis", ("ECO:0000015",), "mutant phenotype, incl. site-directed mutagenesis"),
    ("interaction_assay", ("ECO:0000021",), "physical interaction (ITC, SPR, pull-down, co-IP, two-hybrid)"),
    ("microscopy", ("ECO:0001098",), "light or atomic force microscopy"),
    ("inference", ("ECO:0000212", "ECO:0000361"), "author or curator inference, combinatorial evidence"),
)
FAMILY_NAMES = tuple(f for f, _, _ in ECO_FAMILIES) + ("other", "none")

# Pre-ECO DisProt method ids and PSI-MI codes still present on some public regions.
LEGACY_EVIDENCE_FAMILY = {
    "00130": "xray_missing_residues",  # Missing electron density
    "00129": "xray", "00127": "xray",  # High relative B-factor; Crystallography
    "00128": "em", "00108": "em",  # Electron cryomicroscopy; Rotary shadowing EM
    "00106": "microscopy",
    "00120": "nmr", "00121": "nmr", "00113": "nmr",
    "00096": "cd", "00097": "cd",
    "00124": "saxs_sans", "00125": "saxs_sans",
    "00123": "light_scattering",
    "00085": "proteolysis",
    "00087": "chromatography",
    "00082": "hydrodynamics",
    "00099": "fluorescence", "00100": "fluorescence", "00101": "fluorescence",
    "00112": "other_spectroscopy", "00116": "other_spectroscopy",
    "00081": "other", "00086": "other", "00089": "other", "00092": "other",
    # PSI-MI codes
    "0030": "interaction_assay", "0045": "interaction_assay", "0065": "interaction_assay",
    "0107": "interaction_assay", "0413": "interaction_assay", "0892": "interaction_assay",
    "0416": "microscopy", "0943": "mass_spectrometry", "0068": "mass_spectrometry",
    "0074": "mutagenesis", "0363": "inference", "0414": "other", "0997": "other",
}

# The coarse evidence strata of the curation benchmark (benchmarks/splits/curation_*.csv).
STRATUM_OF_FAMILY = {
    "xray_missing_residues": "missing_residues",
    "cryoem_missing_residues": "missing_residues",
    "nmr": "nmr",
    "cd": "cd",
    "saxs_sans": "saxs",
}
EVIDENCE_STRATA = ("missing_residues", "nmr", "cd", "saxs", "other")

# Root terms never earn "ancestor credit": predicting them says nothing.
ROOT_TERMS = frozenset({"GO:0003674", "GO:0008150", "GO:0005575", "IDPO:0000029", "IDPO:0000001",
                        "IDPO:0000010"})

RELATIONS = ("exact", "ancestor", "descendant", "sibling", "unrelated")


def normalise_term(term_id: str | None) -> str:
    """IDPO/GO id with legacy DisProt ids mapped to IDPO. Empty string if missing."""
    term = (term_id or "").strip()
    return LEGACY_TERMS.get(term, term)


def normalise_eco(ec_id: str | None) -> str:
    """ECO id, with the prefix restored when a bare 7-digit number was stored."""
    code = (ec_id or "").strip()
    if re.fullmatch(r"\d{7}", code):
        return f"ECO:{code}"
    return code


def group_of(namespace: str | None) -> str | None:
    """DisProt group of a term namespace, or None for namespaces the benchmark does not score."""
    return NAMESPACE_GROUP.get((namespace or "").strip())


def is_disorder_state(term_id: str | None) -> bool:
    return normalise_term(term_id) in DISORDER_STATES


def is_order_state(term_id: str | None) -> bool:
    return normalise_term(term_id) in ORDER_STATES


def _prefix(term_id: str) -> str:
    return term_id.split(":", 1)[0] if ":" in term_id else ""


class Vocab:
    """IDPO, ECO and GO graphs for term relations and ECO families.

    Ontologies are loaded on first use from data/ontologies/ (ontology.load). Tests pass small
    fake ontologies and `load_missing=False`, so they never read or download the real files.
    """

    def __init__(self, idpo: Ontology | None = None, eco: Ontology | None = None,
                 go: Ontology | None = None, load_missing: bool = True):
        self._onto: dict[str, Ontology | None] = {"IDPO": idpo, "ECO": eco, "GO": go}
        self._load_missing = load_missing
        self._families: dict[str, str] = {}

    def ontology(self, name: str) -> Ontology | None:
        if self._onto.get(name) is None and self._load_missing:
            self._onto[name] = ontology.load(name)
        return self._onto.get(name)

    def versions(self) -> dict[str, str | None]:
        """Versions of the ontologies used so far (for result manifests)."""
        return {k: (v.version if v else None) for k, v in self._onto.items()}

    # ── terms ─────────────────────────────────────────────────────────────────────────────────
    def relation(self, gold_term: str | None, pred_term: str | None) -> str:
        """How the predicted term relates to the gold term.

        exact; ancestor (the prediction is more general than gold); descendant (more specific);
        sibling (they share a parent); unrelated (anything else, incl. different ontologies).
        """
        a, b = normalise_term(gold_term), normalise_term(pred_term)
        if not a or not b:
            return "unrelated"
        if a == b:
            return "exact"
        if _prefix(a) != _prefix(b) or _prefix(a) not in ("IDPO", "GO"):
            return "unrelated"
        onto = self.ontology(_prefix(a))
        if onto is None:
            return "unrelated"
        return onto.related(a, b)

    def is_same_or_ancestor(self, general: str | None, specific: str | None) -> bool:
        """True if `general` equals `specific` or is an is_a ancestor of it (roots excluded)."""
        g, s = normalise_term(general), normalise_term(specific)
        if not g or not s:
            return False
        if g == s:
            return True
        if g in ROOT_TERMS or _prefix(g) != _prefix(s) or _prefix(g) not in ("IDPO", "GO"):
            return False
        onto = self.ontology(_prefix(g))
        return bool(onto) and g in onto.ancestors(s)

    # ── evidence ──────────────────────────────────────────────────────────────────────────────
    def eco_family(self, ec_id: str | None) -> str:
        """Method family of an evidence code (ECO_FAMILIES); 'other' if none fits, 'none' if empty."""
        code = normalise_eco(ec_id)
        if not code:
            return "none"
        if code in LEGACY_EVIDENCE_FAMILY:
            return LEGACY_EVIDENCE_FAMILY[code]
        if code in self._families:
            return self._families[code]
        family = "other"
        if code.startswith("ECO:"):
            eco = self.ontology("ECO")
            lineage = {code} | (eco.ancestors(code) if eco else set())
            for name, anchors, _ in ECO_FAMILIES:
                if lineage.intersection(anchors):
                    family = name
                    break
        self._families[code] = family
        return family

    def same_family(self, a: str | None, b: str | None) -> bool:
        """Same code, or both codes in the same named family ('other' is not a family)."""
        a, b = normalise_eco(a), normalise_eco(b)
        if not a or not b:
            return False
        return a == b or (self.eco_family(a) == self.eco_family(b) and self.eco_family(a) != "other")

    def evidence_agreement(self, gold_ec: str | None, pred_ec: str | None) -> str:
        """exact, family (same method family, different code), different, or missing."""
        a, b = normalise_eco(gold_ec), normalise_eco(pred_ec)
        if not a or not b:
            return "missing"
        if a == b:
            return "exact"
        return "family" if self.same_family(a, b) else "different"

    def evidence_stratum(self, ec_id: str | None) -> str:
        return STRATUM_OF_FAMILY.get(self.eco_family(ec_id), "other")

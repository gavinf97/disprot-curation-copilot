"""Save one paper's text for the curation agent, with marks that tell it where each passage is.

Sources, in order:
  1. Europe PMC full-text XML (open-access subset): split into Title, Abstract, Introduction,
     Methods, Results, Discussion, Conclusion, Figure, Table and Supplementary material chunks,
     the statement types DisProt uses. If Europe PMC fails to serve it (it returns HTTP 500 for
     some articles), NCBI PMC's copy of the same article XML is used instead.
  2. A PDF the curator added (`--pdf`, or data/papers/inbox/<PMID>.pdf): page-marked text with
     hidden text left out. The PDF is also copied beside the text for the review app.
  3. The abstract only, from Europe PMC.

Writes into the output folder: main.txt, paper.json (metadata, licence, text source, checksum,
and the PDB entries PDBe lists for the paper) and paper.pdf when there is one. If main.txt already exists it is kept unless --force.

    python -m disprot_curation.papers.fetch --pmid 12345678 --out data/runs/manual/12345678
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import requests

from disprot_curation import config
from disprot_curation.papers.text import section_marker

EPMC = "https://www.ebi.ac.uk/europepmc/webservices/rest"
NCBI_EFETCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
SKILL_SCRIPTS = config.REPO_ROOT / "skill" / "disprot-curate" / "scripts"

# Section titles -> DisProt statement types. The first rule that matches wins.
SECTION_RULES = (
    (re.compile(r"\bintroduc|\bbackground\b", re.I), "Introduction"),
    (re.compile(r"method|materials|experimental (procedure|section|design)|^experimental$|^procedures?$", re.I), "Methods"),
    (re.compile(r"\bresult", re.I), "Results"),
    (re.compile(r"discussion", re.I), "Discussion"),
    (re.compile(r"conclu|concluding|^summary$", re.I), "Conclusion"),
    (re.compile(r"supplement|supporting information", re.I), "Supplementary material"),
)
SEC_TYPE_RULES = {"intro": "Introduction", "methods": "Methods", "materials": "Methods",
                  "results": "Results", "discussion": "Discussion", "conclusions": "Conclusion",
                  "supplementary-material": "Supplementary material"}
SKIP = {"ref-list", "ack", "fn-group", "glossary", "notes", "funding-group", "author-notes"}
# Sections with nothing to curate.
SKIP_TITLES = re.compile(r"acknowledg|^funding|conflicts? of interest|competing interests?|"
                         r"author(s'|s)? contributions?|^abbreviations?$|^references?$|ethics statement", re.I)
BLOCKS = {"p", "list", "disp-quote", "statement", "boxed-text", "def-list", "disp-formula",
          "preformat", "speech", "verse-group"}
FLOATS = {"fig", "fig-group", "table-wrap", "table-wrap-group", "supplementary-material"}


def _get(url: str, params: dict | None = None, timeout: int = 60, attempts: int = 5) -> requests.Response:
    for attempt in range(attempts):
        try:
            r = requests.get(url, params=params, timeout=timeout, headers={"User-Agent": config.USER_AGENT})
            if r.status_code in (429, 500, 502, 503, 504):
                raise requests.HTTPError(f"HTTP {r.status_code}")
            return r
        except (requests.ConnectionError, requests.Timeout, requests.HTTPError):
            if attempt == attempts - 1:
                raise
            time.sleep(2 ** (attempt + 1))  # 2, 4, 8, 16 s
    raise AssertionError("unreachable")


def _cache(name: str) -> Path:
    path = config.data_dir() / "cache" / "epmc" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def epmc_record(pmid: str) -> dict | None:
    """Europe PMC core record for a PMID (cached), or None if Europe PMC does not know it."""
    cached = _cache(f"{pmid}.json")
    if cached.exists():
        return json.loads(cached.read_text()) or None
    r = _get(f"{EPMC}/search", {"query": f"EXT_ID:{pmid} AND SRC:MED", "resultType": "core",
                                 "format": "json", "pageSize": 1})
    r.raise_for_status()
    results = r.json().get("resultList", {}).get("result", [])
    record = results[0] if results else {}
    cached.write_text(json.dumps(record))
    return record or None


def fulltext_xml(pmcid: str) -> str | None:
    """Europe PMC full-text XML (open-access subset only), cached; None when not available."""
    cached = _cache(f"{pmcid}.xml")
    if cached.exists():
        return cached.read_text() or None
    r = _get(f"{EPMC}/{pmcid}/fullTextXML")
    text = r.text if r.status_code == 200 and "<article" in r.text[:5000] else ""
    cached.write_text(text)
    return text or None


def ncbi_pmc_xml(pmcid: str) -> str | None:
    """NCBI PMC's XML of the same article, cached: used only when Europe PMC fails to serve it.
    None when NCBI gives no body (a publisher can withhold the full XML)."""
    cached = _cache(f"{pmcid}.ncbi.xml")
    if cached.exists():
        return cached.read_text() or None
    r = _get(NCBI_EFETCH, {"db": "pmc", "id": pmcid.upper().removeprefix("PMC"), "tool": "disprot-curation-copilot"})
    text = r.text if r.status_code == 200 and "<body" in r.text else ""
    cached.write_text(text)
    return text or None


# --- JATS XML to marked text -----------------------------------------------------------------

def _local(tag) -> str:
    return tag.split("}")[-1] if isinstance(tag, str) else ""


def _text(el: ET.Element, skip: set[str] = FLOATS) -> str:
    """All text under an element, without floats (figures, tables), with spaces normalised.

    A child's tail is the parent's text that follows it, so it is kept even when the child
    itself (a figure, a table) is skipped."""
    parts: list[str] = []

    def visit(node: ET.Element) -> None:
        if node.text:
            parts.append(node.text)
        for child in node:
            if _local(child.tag) not in skip:
                visit(child)
            if child.tail:
                parts.append(child.tail)

    visit(el)
    return " ".join("".join(parts).split())


def _classify(title: str, sec_type: str | None) -> str | None:
    for key in (sec_type or "").lower().split("|"):
        if key in SEC_TYPE_RULES:
            return SEC_TYPE_RULES[key]
    for pattern, kind in SECTION_RULES:
        if title and pattern.search(title):
            return kind
    return None


def _float_chunk(el: ET.Element) -> tuple[str, str, str]:
    name = _local(el.tag)
    label = next((_text(c) for c in el if _local(c.tag) == "label"), "")
    caption = next((c for c in el if _local(c.tag) == "caption"), None)
    caption_text = _text(caption) if caption is not None else ""
    if name in ("table-wrap", "table-wrap-group"):
        rows = []
        for tr in el.iter():
            if _local(tr.tag) == "tr":
                cells = [_text(td) for td in tr if _local(td.tag) in ("td", "th")]
                rows.append(" | ".join(cells))
        foot = " ".join(_text(c) for c in el.iter() if _local(c.tag) == "table-wrap-foot")
        return "Table", label, "\n".join(x for x in [caption_text, *rows, foot] if x)
    if name == "supplementary-material":
        return "Supplementary material", label, caption_text or _text(el)
    return "Figure", label, caption_text


def jats_to_text(xml: str) -> str:
    """Marked plain text from JATS article XML (Europe PMC's, or NCBI PMC's <pmc-articleset>)."""
    xml = re.sub(r"<!DOCTYPE[^>]*>", "", xml, flags=re.S)
    root = ET.fromstring(xml)
    chunks: list[tuple[str, str, str]] = []

    title = next((e for e in root.iter() if _local(e.tag) == "article-title"), None)
    if title is not None:
        chunks.append(("Title", "", _text(title)))
    for abstract in (e for e in root.iter() if _local(e.tag) == "abstract"):
        if (abstract.get("abstract-type") or "") in {"graphical", "teaser", "toc"}:
            continue
        paragraphs = []
        for node in abstract.iter():
            if _local(node.tag) == "p":
                paragraphs.append(_text(node))
            elif _local(node.tag) == "title" and _text(node).lower() != "abstract":
                paragraphs.append(_text(node) + ":")
        chunks.append(("Abstract", abstract.get("abstract-type") or "", "\n".join(paragraphs)))

    def walk(sec: ET.Element, path: list[str], inherited: str) -> None:
        heading_el = next((c for c in sec if _local(c.tag) == "title"), None)
        heading = _text(heading_el) if heading_el is not None else ""
        if heading and SKIP_TITLES.search(heading):
            return
        kind = _classify(heading, sec.get("sec-type")) or inherited
        here = [*path, heading] if heading else path
        buffer: list[str] = []
        floats: list[ET.Element] = []

        def flush() -> None:
            if buffer:
                chunks.append((kind, " > ".join(here), "\n".join(buffer)))
                buffer.clear()

        for child in sec:
            name = _local(child.tag)
            if name in SKIP or name in ("title", "label"):
                continue
            if name in ("sec", "app"):
                flush()
                walk(child, here, kind)
            elif name in FLOATS:
                floats.append(child)
            elif name in BLOCKS or name == "app-group":
                text = _text(child)
                if text:
                    buffer.append(text)
                floats.extend(c for c in child.iter() if _local(c.tag) in FLOATS and c is not child)
        flush()
        for f in floats:
            kind_f, label, text = _float_chunk(f)
            if text:
                chunks.append((kind_f, label, text))

    for part in ("body", "back"):
        node = next((e for e in root.iter() if _local(e.tag) == part), None)
        if node is not None:
            walk(node, [], "Article")
    # Floats placed outside the body (some journals put them in <floats-group>).
    group = next((e for e in root.iter() if _local(e.tag) == "floats-group"), None)
    if group is not None:
        for f in group:
            if _local(f.tag) in FLOATS:
                kind_f, label, text = _float_chunk(f)
                if text:
                    chunks.append((kind_f, label, text))

    return "\n\n".join(f"{section_marker(kind, heading)}\n{text}" for kind, heading, text in chunks if text.strip()) + "\n"


def abstract_only_text(record: dict) -> str:
    title = re.sub(r"<[^>]+>", "", record.get("title") or "")
    abstract = re.sub(r"<[^>]+>", " ", record.get("abstractText") or "")
    abstract = " ".join(abstract.split())
    parts = [f"{section_marker('Title')}\n{title}"] if title else []
    if abstract:
        parts.append(f"{section_marker('Abstract')}\n{abstract}")
    return "\n\n".join(parts) + "\n"


# --- Putting it together ---------------------------------------------------------------------

def paper_pdb_entries(pmid: str, warnings: list[str]) -> list[str] | None:
    """PDB entries whose primary citation is this paper (PDBe search index, cached); None if
    PDBe failed. They help with missing residues but are not needed, so a failure only warns."""
    from disprot_curation.triage.structure import pdb_ids_for_pmid

    try:
        return pdb_ids_for_pmid(pmid)
    except Exception as exc:
        warnings.append(f"PDBe could not list this paper's structures ({type(exc).__name__}: {exc}).")
        return None


def inbox_pdf(pmid: str) -> Path | None:
    path = config.papers_dir() / "inbox" / f"{pmid}.pdf"
    return path if path.exists() else None


def _bibliographic(pmid: str, record: dict) -> dict:
    """The paper's identifiers and citation, from its Europe PMC record."""
    journal = ((record.get("journalInfo") or {}).get("journal") or {}).get("title")
    return {
        "pmid": str(pmid),
        "pmcid": record.get("pmcid"),
        "doi": record.get("doi"),
        "title": re.sub(r"<[^>]+>", "", record.get("title") or "") or None,
        "journal": journal,
        "year": int(record["pubYear"]) if str(record.get("pubYear", "")).isdigit() else None,
    }


def prepare_closed_book(pmid: str, out: Path) -> dict:
    """Write paper.json for a closed-book run: the citation only, with no text and no PDB entries.

    A closed-book run gives the model the title, journal and year, so it needs nothing else: a
    paper whose full text cannot be served still gets its closed-book run."""
    out.mkdir(parents=True, exist_ok=True)
    record = epmc_record(pmid) or {}
    meta = {
        **_bibliographic(pmid, record),
        "is_open_access": record.get("isOpenAccess") == "Y",
        "license": record.get("license"),
        "text_source": "none",
        "text_file": None,
        "text_sha256": None,
        "characters": 0,
        "pdf_file": None,
        "pdb_entries": None,
        "third_party_models_allowed": True,  # nothing from the paper beyond its citation reaches the model
        "closed_book": True,
        "warnings": [] if record else ["Europe PMC does not know this PMID: the model gets the PMID only."],
        "fetched_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
    }
    (out / "paper.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n")
    return meta


def prepare(pmid: str, out: Path, pdf: Path | None = None, force: bool = False) -> dict:
    """Write main.txt, paper.json (and paper.pdf) into `out`; return the paper.json content."""
    out.mkdir(parents=True, exist_ok=True)
    meta_path, text_path = out / "paper.json", out / "main.txt"
    if meta_path.exists() and text_path.exists() and not force:
        return json.loads(meta_path.read_text())

    record = epmc_record(pmid) or {}
    pmcid = record.get("pmcid")
    is_oa = record.get("isOpenAccess") == "Y"
    warnings: list[str] = []
    pdf = pdf or inbox_pdf(pmid)
    pdf_file = None
    if pdf:
        shutil.copyfile(pdf, out / "paper.pdf")
        pdf_file = "paper.pdf"

    text, source = None, "none"
    xml, xml_source = None, "europepmc_xml"
    if pmcid:
        try:
            xml = fulltext_xml(pmcid)
        except requests.RequestException as exc:  # e.g. HTTP 500 after retries; NCBI failing too stops the paper
            xml, xml_source = ncbi_pmc_xml(pmcid), "ncbi_pmc_xml"
            warnings.append(f"Europe PMC did not serve the full text ({exc}); "
                            + ("this is NCBI PMC's copy of the article." if xml else "NCBI PMC has no full text either."))
    if xml:
        try:
            text, source = jats_to_text(xml), xml_source
        except ET.ParseError as exc:
            warnings.append(f"The full-text XML could not be parsed ({exc}).")
    if text is None and pdf_file:
        result = subprocess.run([sys.executable, str(SKILL_SCRIPTS / "extract_pdf_text.py"),
                                 str(out / "paper.pdf"), "--out", str(text_path)],
                                capture_output=True, text=True)
        info = json.loads(result.stdout or "{}")
        if result.returncode == 0:
            text, source = text_path.read_text(), "pdf"
            warnings.extend(info.get("warnings", []))
        else:
            warnings.append(info.get("error", "The PDF could not be read."))
    if text is None and record:
        text, source = abstract_only_text(record), "abstract_only"
        if not record.get("abstractText"):
            warnings.append("Europe PMC has no abstract for this paper.")
    if text is None:
        text = ""
        warnings.append("No text found: Europe PMC does not know this PMID and no PDF was given.")
    text_path.write_text(text, encoding="utf-8")
    pdb_entries = paper_pdb_entries(pmid, warnings)

    meta = {
        **_bibliographic(pmid, record),
        "is_open_access": is_oa,
        "license": record.get("license"),
        "text_source": source,
        "text_file": "main.txt",
        "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "characters": len(text),
        "pdf_file": pdf_file,
        # The paper's own structures: texts often omit the ids (None: PDBe could not be asked).
        "pdb_entries": pdb_entries,
        # Full text that is not open access may be read only by the curator's own Claude session.
        "third_party_models_allowed": source in ("abstract_only", "none") or is_oa,
        "warnings": warnings,
        "fetched_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
    }
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n")
    return meta


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Save one paper's text and metadata for the curation agent.")
    parser.add_argument("--pmid", required=True)
    parser.add_argument("--out", type=Path, help="Default: data/runs/manual/<PMID>")
    parser.add_argument("--pdf", type=Path, help="A PDF of the paper (default: data/papers/inbox/<PMID>.pdf)")
    parser.add_argument("--force", action="store_true", help="Fetch again even if main.txt exists")
    args = parser.parse_args(argv)
    pmid = args.pmid.strip()
    if not pmid.isdigit():
        print(json.dumps({"error": f"Not a PMID: {pmid}"}))
        return 1
    out = args.out or config.runs_dir() / "manual" / pmid
    try:
        meta = prepare(pmid, out, args.pdf, args.force)
    except requests.RequestException as exc:
        print(json.dumps({"pmid": pmid, "error": f"Europe PMC could not be reached: {exc}"}))
        return 1
    print(json.dumps({**meta, "folder": str(out)}, indent=2, ensure_ascii=False))
    return 0 if meta["text_source"] != "none" else 1


if __name__ == "__main__":
    sys.exit(main())

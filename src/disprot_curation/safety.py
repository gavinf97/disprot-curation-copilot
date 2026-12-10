"""The rules that keep this project from changing DisProt. Read docs/safety.md first.

This project never relies on the database server's own permissions to stay read-only: it never
connects with a database driver at all. The one point of contact is `snapshot/export_moros.py`,
which runs `mongoexport`, a tool that can only read, over a fixed list of collections and fields
defined here.

tests/test_safety.py enforces the rest: no MongoDB driver may be imported or declared, no other
MongoDB program may be named in code, and git may not track data/, private/ or an .env file.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit

# The only database the snapshot may read. Not the dev copy, and none of the other databases on
# the same server (APICURON, DOME, PED, ...).
DISPROT_DATABASE = "disprot8"

# The only external program allowed to touch the server. It has no write path.
EXPORT_TOOL = "mongoexport"


@dataclass(frozen=True)
class ExportSpec:
    collection: str
    fields: tuple[str, ...] | None  # None: every field
    why: str


EXPORT_PLAN: tuple[ExportSpec, ...] = (
    ExportSpec(
        "proteins",
        None,
        "The live curator collection: every entry with its regions, including work not yet "
        "released. Used for novelty checks (do not propose what is already curated) and for "
        "the review-existing mode.",
    ),
    ExportSpec(
        "disprot_cv",
        None,
        "The controlled vocabulary offered on the curation interface (IDPO, ECO, MOD, MI, UO).",
    ),
    ExportSpec(
        "release_manager",
        None,
        "Which collection is public and which is the curator collection.",
    ),
    ExportSpec(
        "curation_audit",
        ("action", "entity", "entity_id", "disprot_id", "revision", "at", "changes", "actor.role"),
        "Before and after values of curator edits and validations, for the review-mode "
        "benchmark. The acting curator's name and id are left out.",
    ),
    ExportSpec(
        "external_submissions",
        ("ext_submit_id", "acc", "region", "creation_date", "comment"),
        "The shape of the existing external intake, for the hand-off format. Submitter details "
        "(name, email, ORCID) are left out.",
    ),
)

# Never exported, whatever is asked: people's accounts, tokens and personal details.
NEVER_EXPORT = frozenset({"users", "user", "api_keys", "depositions", "users_20191205"})

# Hosts the agent and the app may reach. Documented here, enforced by the container's network
# settings (see docker-compose.yml) rather than in Python.
PUBLIC_HOSTS = (
    "www.ebi.ac.uk",  # Europe PMC REST, PDBe, SIFTS
    "eutils.ncbi.nlm.nih.gov",  # NCBI PMC's copy of an open-access article, only when Europe PMC fails
    "rest.uniprot.org",
    "disprot.org",  # public read API only (GET)
    "triage.sibils.org",  # DisTriage weekly lists (GET)
    "biodiversitypmc.sibils.org",
    "purl.obolibrary.org",
    "api.crossref.org",
    "api.openalex.org",  # open-access status for the literature-access report
    "raw.githubusercontent.com",  # public DisTriage gold set (bitem-heg-geneve/DisTriage-api)
    "api.github.com",
    "registry.npmjs.org",  # PDF.js, fetched once and vendored
)


class SafetyError(RuntimeError):
    pass


def export_spec(collection: str) -> ExportSpec:
    if collection in NEVER_EXPORT:
        raise SafetyError(f"{collection} holds personal data or credentials and is never exported.")
    for spec in EXPORT_PLAN:
        if spec.collection == collection:
            return spec
    raise SafetyError(f"{collection} is not in the export plan in safety.py.")


def check_uri(uri: str) -> str:
    """Returns the database to pass to mongoexport. Refuses anything but disprot8.

    A URI that names a database must name disprot8. A URI without one is given disprot8.
    """
    parts = urlsplit(uri)
    if parts.scheme not in ("mongodb", "mongodb+srv"):
        raise SafetyError("The snapshot URI must start with mongodb://")
    named = parts.path.lstrip("/")
    if named and named != DISPROT_DATABASE:
        raise SafetyError(f"The snapshot URI names a database other than {DISPROT_DATABASE}.")
    return DISPROT_DATABASE


def mask_uri(uri: str) -> str:
    """The URI with host and credentials hidden, for logs and manifests."""
    parts = urlsplit(uri)
    return f"{parts.scheme}://<hidden>{parts.path or ''}"

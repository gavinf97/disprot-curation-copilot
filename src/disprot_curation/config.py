"""Paths and settings shared by every part of the project.

All working data lives under data/ (git-ignored). Override the location with DISPROT_CURATION_DATA.
Settings come from the environment, then from a .env file at the repository root (never
committed). No setting here can point the project at a database for writing: there is no
database driver in this project at all (see docs/safety.md).
"""

from __future__ import annotations

import os
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
REPO_ROOT = Path(os.environ.get("DISPROT_CURATION_HOME") or PACKAGE_DIR.parents[1])

# A plain identifying User-Agent for public APIs. No personal details, no email.
USER_AGENT = "disprot-curation-copilot/0.1 (+https://github.com/gavinf97/disprot-curation-copilot)"


def load_env_file(path: Path | None = None) -> None:
    """Adds KEY=VALUE lines from .env to os.environ, without overriding what is already set."""
    path = path or REPO_ROOT / ".env"
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


load_env_file()


def data_dir() -> Path:
    return Path(os.environ.get("DISPROT_CURATION_DATA") or REPO_ROOT / "data")


def snapshot_dir() -> Path:
    return data_dir() / "snapshot"


def public_snapshot_path() -> Path:
    """Built from the public DisProt release through disprot.org/api. Benchmarks use only this."""
    return snapshot_dir() / "public.sqlite"


def curator_snapshot_path() -> Path:
    """Built from a read-only export of the live curator collection (includes unreleased work)."""
    return snapshot_dir() / "curator.sqlite"


def ontology_dir() -> Path:
    return data_dir() / "ontologies"


def papers_dir() -> Path:
    return data_dir() / "papers"


def runs_dir() -> Path:
    return data_dir() / "runs"


def review_db_path() -> Path:
    return data_dir() / "review" / "review.sqlite"


def exports_dir() -> Path:
    return data_dir() / "exports"


def private_dir() -> Path:
    return REPO_ROOT / "private"

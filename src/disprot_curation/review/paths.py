"""Safe paths: every file the review app reads or serves must resolve inside the data folder."""

from __future__ import annotations

import re
from pathlib import Path

from disprot_curation import config

# One folder or file name from a URL: a run id, a PMID, an export stamp. No dots at the start,
# no separators, so `..` and absolute paths can never be formed.
SAFE_PART = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class Unsafe(ValueError):
    """A path that would leave the data folder, or a name that is not a plain name."""


def part(value: object) -> str:
    if not isinstance(value, str) or not SAFE_PART.match(value) or ".." in value:
        raise Unsafe("Not a plain name.")
    return value


def inside(path: Path, root: Path | None = None) -> Path:
    """The resolved path, when it lies inside root (the data folder by default)."""
    base = Path(root or config.data_dir()).resolve()
    resolved = Path(path).resolve()
    if resolved != base and base not in resolved.parents:
        raise Unsafe("Outside the data folder.")
    return resolved


def data_file(*parts: str) -> Path:
    """A path under the data folder built from plain names, checked after symlinks are followed."""
    return inside(config.data_dir().joinpath(*(part(p) for p in parts)))

"""Shared helpers for the skill's scripts: puts the project's src/ on the path and prints JSON.

The paper text format (main.txt with section or page marks) is defined once, in
src/disprot_curation/papers/text.py.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
SKILL_DIR = SCRIPTS.parent
REPO_ROOT = SKILL_DIR.parents[1]
SRC = REPO_ROOT / "src"
if SRC.is_dir() and str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


def emit(obj: dict, code: int = 0) -> int:
    """Print one JSON object on stdout and return the exit code."""
    print(json.dumps(obj, indent=2, ensure_ascii=False))
    return code

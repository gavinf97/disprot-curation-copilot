#!/usr/bin/env python3
"""Save the paper's text (main.txt) and metadata (paper.json) in the current folder.

    scripts/run fetch_paper --pmid 12345678 [--pdf paper.pdf] [--out DIR] [--force]

Europe PMC open-access XML first (marked by section), then a PDF (marked by page), then the
abstract. If main.txt is already there it is kept, so this is cheap to call again.
Prints paper.json as one JSON object. See disprot_curation/papers/fetch.py.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common  # noqa: E402,F401  (puts the project's src/ on the path)

from disprot_curation.papers.fetch import main  # noqa: E402

if __name__ == "__main__":
    args = sys.argv[1:]
    if "--out" not in args:
        args += ["--out", "."]
    sys.exit(main(args))

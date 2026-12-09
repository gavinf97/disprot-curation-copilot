"""Read-only export of DisProt's live curator data, with mongoexport. The only code that touches
the lab database server.

What it reads is fixed in safety.EXPORT_PLAN; users, API keys and depositions are never read.
It runs the `mongoexport` program, which can only read. No database driver is used anywhere in
this project. The server address comes from DISPROT_SNAPSHOT_MONGO_URI in .env and is never
printed or written: logs and the manifest show it masked.

Without --run it only prints what it would do.

Usage::

    python -m disprot_curation.snapshot.export_moros            # show the plan
    python -m disprot_curation.snapshot.export_moros --run      # export to data/snapshot/raw/curator-<date>/

Then build the snapshot::

    python -m disprot_curation.snapshot.build curator --raw data/snapshot/raw/curator-<date>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from disprot_curation import config, safety

URI_VARIABLE = "DISPROT_SNAPSHOT_MONGO_URI"


def command(uri: str, spec: safety.ExportSpec, out_file: Path) -> list[str]:
    database = safety.check_uri(uri)
    safety.export_spec(spec.collection)  # refuses anything outside the plan
    argv = [
        safety.EXPORT_TOOL,
        f"--uri={uri}",
        f"--collection={spec.collection}",
        f"--out={out_file}",
        "--quiet",
    ]
    if not urlpath_has_db(uri):
        argv.insert(2, f"--db={database}")
    if spec.fields:
        argv.append(f"--fields={','.join(spec.fields)}")
    return argv


def urlpath_has_db(uri: str) -> bool:
    from urllib.parse import urlsplit

    return bool(urlsplit(uri).path.lstrip("/"))


def shown(argv: list[str], uri: str) -> str:
    return " ".join(a.replace(uri, safety.mask_uri(uri)) for a in argv)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def count_lines(path: Path) -> int:
    with open(path, "rb") as fh:
        return sum(1 for line in fh if line.strip())


def run(out_dir: Path, execute: bool, collections: list[str] | None = None) -> dict:
    uri = os.environ.get(URI_VARIABLE, "")
    if not uri:
        raise safety.SafetyError(f"Set {URI_VARIABLE} in .env (see .env.example).")
    if shutil.which(safety.EXPORT_TOOL) is None:
        raise safety.SafetyError("mongoexport is not installed (MongoDB Database Tools).")

    plan = [s for s in safety.EXPORT_PLAN if not collections or s.collection in collections]
    for name in collections or []:
        safety.export_spec(name)

    report: dict = {
        "database": safety.DISPROT_DATABASE,
        "server": safety.mask_uri(uri),
        "tool": safety.EXPORT_TOOL,
        "out_dir": str(out_dir),
        "executed": execute,
        "collections": [],
    }
    if execute:
        out_dir.mkdir(parents=True, exist_ok=True)
        version = subprocess.run([safety.EXPORT_TOOL, "--version"], capture_output=True, text=True, timeout=30)
        report["tool_version"] = (version.stdout or "").splitlines()[0] if version.stdout else None
    for spec in plan:
        out_file = out_dir / f"{spec.collection}.json"
        argv = command(uri, spec, out_file)
        item = {"collection": spec.collection, "fields": list(spec.fields) if spec.fields else "all",
                "why": spec.why, "command": shown(argv, uri)}
        if execute:
            started = datetime.now(timezone.utc)
            done = subprocess.run(argv, capture_output=True, text=True, timeout=1800)
            item["seconds"] = round((datetime.now(timezone.utc) - started).total_seconds(), 1)
            if done.returncode != 0:
                item["error"] = (done.stderr or "").replace(uri, safety.mask_uri(uri))[-2000:]
                report["collections"].append(item)
                report["ok"] = False
                break
            item.update({"documents": count_lines(out_file), "bytes": out_file.stat().st_size,
                         "sha256": sha256(out_file)})
        report["collections"].append(item)
    if execute:
        report.setdefault("ok", True)
        report["exported_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        (out_dir / "manifest.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only export of DisProt curator data with mongoexport.")
    parser.add_argument("--run", action="store_true", help="Export. Without it, only show the plan.")
    parser.add_argument("--collection", action="append", help="Only these collections (must be in the plan)")
    parser.add_argument("--out", type=Path, help="Default: data/snapshot/raw/curator-<UTC date>")
    args = parser.parse_args(argv)
    out = args.out or config.snapshot_dir() / "raw" / f"curator-{datetime.now(timezone.utc):%Y-%m-%d}"
    try:
        report = run(out, args.run, args.collection)
    except safety.SafetyError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        return 2
    print(json.dumps(report, indent=2))
    return 0 if report.get("ok", True) else 1


if __name__ == "__main__":
    sys.exit(main())

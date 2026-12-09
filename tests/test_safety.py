"""Guards that keep this project from writing to DisProt or leaking private data. Never skip these.

See docs/safety.md. If one of these fails, fix the code, not the test.
"""

from __future__ import annotations

import os
import re
import sqlite3
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from disprot_curation import safety
from disprot_curation.snapshot import export_moros

ROOT = Path(__file__).resolve().parents[1]
THIS = Path(__file__).resolve()
SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "data", "private", "__pycache__", ".pytest_cache"}
CODE_SUFFIXES = {".py", ".sh", ".js", ".ts", ".toml", ".cfg", ".yml", ".yaml", ".json", ".txt"}
CODE_NAMES = {"Dockerfile", "Makefile"}


def _files(suffixes: set[str] | None = None, names: set[str] | None = None) -> list[Path]:
    out = []
    for path in ROOT.rglob("*"):
        if any(part in SKIP_DIRS for part in path.relative_to(ROOT).parts):
            continue
        if not path.is_file() or path.resolve() == THIS:
            continue
        if "vendor" in path.parts:  # third-party built files (PDF.js)
            continue
        if (suffixes and path.suffix in suffixes) or (names and path.name in names):
            out.append(path)
    return out


DRIVER_IMPORT = re.compile(r"^\s*(?:import|from)\s+(pymongo|motor|mongoengine|bson|mongomock)\b", re.MULTILINE)
DRIVER_PACKAGES = re.compile(r"[\"'](pymongo|motor|mongoengine|mongomock)\b", re.IGNORECASE)
# Every MongoDB program except mongoexport. Several can write; none is needed.
WRITE_TOOLS = re.compile(r"\b(mongoimport|mongorestore|mongosh|mongofiles|mongodump|mongod|mongos)\b")


def test_no_mongodb_driver_is_imported():
    offenders = [str(p.relative_to(ROOT)) for p in _files({".py"}) if DRIVER_IMPORT.search(p.read_text(errors="ignore"))]
    assert not offenders, f"A MongoDB driver is imported in {offenders}. Only snapshot/export_moros.py may reach the server, through mongoexport."


def test_no_mongodb_driver_is_a_dependency():
    text = (ROOT / "pyproject.toml").read_text()
    assert not DRIVER_PACKAGES.search(text), "pyproject.toml declares a MongoDB driver."
    for req in ROOT.rglob("requirements*.txt"):
        if any(part in SKIP_DIRS for part in req.relative_to(ROOT).parts):
            continue
        assert not re.search(r"^\s*(pymongo|motor|mongoengine)\b", req.read_text(), re.MULTILINE | re.IGNORECASE), req


def test_no_database_write_tool_is_named_in_code():
    offenders = [str(p.relative_to(ROOT)) for p in _files(CODE_SUFFIXES, CODE_NAMES)
                 if WRITE_TOOLS.search(p.read_text(errors="ignore"))]
    assert not offenders, f"A database tool other than mongoexport is named in {offenders}."


def test_export_plan_never_reads_personal_data():
    planned = {s.collection for s in safety.EXPORT_PLAN}
    assert not planned & safety.NEVER_EXPORT
    for name in safety.NEVER_EXPORT:
        with pytest.raises(safety.SafetyError):
            safety.export_spec(name)
    with pytest.raises(safety.SafetyError):
        safety.export_spec("anything_not_in_the_plan")


def test_export_only_reads_disprot8():
    assert safety.check_uri("mongodb://example.invalid:27017") == "disprot8"
    assert safety.check_uri("mongodb://example.invalid:27017/disprot8") == "disprot8"
    for other in ("disprot8_dev", "apicuron", "dome", "dome_observatory", "ped5", "admin"):
        with pytest.raises(safety.SafetyError):
            safety.check_uri(f"mongodb://example.invalid:27017/{other}")
    with pytest.raises(safety.SafetyError):
        safety.check_uri("http://example.invalid")


def test_export_command_is_mongoexport_only(tmp_path):
    uri = "mongodb://example.invalid:27017"
    for spec in safety.EXPORT_PLAN:
        argv = export_moros.command(uri, spec, tmp_path / "x.json")
        assert argv[0] == "mongoexport"
        assert "--db=disprot8" in argv
        joined = " ".join(argv)
        assert not WRITE_TOOLS.search(joined)
        if spec.fields:
            assert any(a.startswith("--fields=") for a in argv)
    shown = export_moros.shown(export_moros.command(uri, safety.EXPORT_PLAN[0], tmp_path / "x.json"), uri)
    assert "example.invalid" not in shown


def test_export_does_nothing_without_run(monkeypatch, tmp_path):
    monkeypatch.setenv(export_moros.URI_VARIABLE, "mongodb://example.invalid:27017")
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: calls.append(a))
    if export_moros.shutil.which("mongoexport") is None:
        pytest.skip("mongoexport not installed")
    report = export_moros.run(tmp_path / "out", execute=False)
    assert calls == [] and not (tmp_path / "out").exists()
    assert all("<hidden>" in c["command"] for c in report["collections"])


def _tracked() -> list[str]:
    try:
        out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("not a git checkout")
    return [line for line in out.stdout.splitlines() if line]


def test_git_tracks_no_private_data():
    bad = [f for f in _tracked()
           if (f.startswith("data/") and f != "data/README.md")
           or (f.startswith("private/") and f != "private/README.md")
           or re.search(r"(^|/)\.env($|\.)", f) and not f.endswith(".env.example")
           or f.lower().endswith(".pdf")]
    assert not bad, f"Git tracks private files: {bad}"


def test_real_server_address_is_not_in_tracked_files():
    """If .env names the lab server, its host must not appear in any tracked file."""
    uri = os.environ.get(export_moros.URI_VARIABLE, "")
    host = urlsplit(uri).hostname if uri else None
    if not host:
        pytest.skip("no server configured in .env")
    leaks = []
    for f in _tracked():
        p = ROOT / f
        if p.is_file() and p.stat().st_size < 5_000_000 and host in p.read_text(errors="ignore"):
            leaks.append(f)
    assert not leaks, f"The lab server address appears in tracked files: {leaks}"


PRIVATE_IP = re.compile(r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b")


def test_no_private_network_addresses_in_tracked_files():
    leaks = []
    for f in _tracked():
        p = ROOT / f
        if p.suffix in {".png", ".jpg", ".ico", ".woff", ".woff2"} or "vendor" in p.parts:
            continue
        if p.is_file() and p.stat().st_size < 5_000_000 and PRIVATE_IP.search(p.read_text(errors="ignore")):
            leaks.append(f)
    assert not leaks, f"Private network addresses in tracked files: {leaks}"


def test_snapshot_reader_is_read_only(tmp_path):
    from disprot_curation.snapshot.build import SCHEMA
    from disprot_curation.snapshot.reader import Snapshot

    db = tmp_path / "s.sqlite"
    conn = sqlite3.connect(db)
    conn.executescript(SCHEMA.read_text())
    conn.execute("INSERT INTO meta VALUES ('kind', 'public')")
    conn.commit()
    conn.close()
    snap = Snapshot.open(path=db)
    with pytest.raises(sqlite3.OperationalError):
        snap.conn.execute("INSERT INTO meta VALUES ('x', 'y')")

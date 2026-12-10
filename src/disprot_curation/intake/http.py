"""A small, polite HTTP client for the public sources intake and triage read.

Why a wrapper: every request must carry `config.USER_AGENT`, go only to a known public host, wait
between calls to the same host, and retry transient failures. Nothing personal is ever sent.
"""

from __future__ import annotations

import gzip
import json
import os
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from disprot_curation import config, safety

# safety.PUBLIC_HOSTS plus the public GitHub hosts that serve the DisTriage training data.
ALLOWED_HOSTS = frozenset(safety.PUBLIC_HOSTS) | {"raw.githubusercontent.com", "api.github.com"}

# Seconds between two requests to the same host. Europe PMC asks for moderate use; the others are
# small academic or static servers.
MIN_INTERVAL = {
    "www.ebi.ac.uk": 0.34,
    "triage.sibils.org": 1.0,
    "raw.githubusercontent.com": 0.5,
    "api.github.com": 1.0,
}


class HostNotAllowed(RuntimeError):
    pass


class PoliteSession:
    """GET-only session: allowlisted hosts, fixed User-Agent, per-host spacing, retries."""

    def __init__(self, timeout: float = 120.0, max_retries: int = 5, backoff: float = 1.0):
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": config.USER_AGENT, "Accept-Encoding": "gzip, deflate"})
        retry = Retry(total=max_retries, backoff_factor=backoff, status_forcelist=[429, 500, 502, 503, 504],
                      allowed_methods=["GET", "HEAD"], respect_retry_after_header=True)
        adapter = HTTPAdapter(max_retries=retry, pool_connections=4, pool_maxsize=8)
        self.session.mount("https://", adapter)
        self._last: dict[str, float] = {}
        self._lock = threading.Lock()

    def _wait(self, host: str) -> None:
        gap = MIN_INTERVAL.get(host, 1.0)
        with self._lock:
            now = time.monotonic()
            due = self._last.get(host, 0.0) + gap
            if due > now:
                time.sleep(due - now)
            self._last[host] = time.monotonic()

    def get(self, url: str, params: dict | None = None, headers: dict | None = None,
            ok_statuses: tuple[int, ...] = (200,)) -> requests.Response:
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.hostname not in ALLOWED_HOSTS:
            raise HostNotAllowed(f"{parts.hostname} is not an allowed public host (see intake/http.py)")
        self._wait(parts.hostname)
        resp = self.session.get(url, params=params, headers=headers, timeout=self.timeout)
        if resp.status_code not in ok_statuses:
            resp.raise_for_status()
            raise requests.HTTPError(f"Unexpected status {resp.status_code} for {url}", response=resp)
        return resp

    def close(self) -> None:
        self.session.close()


# ── cache helpers ─────────────────────────────────────────────────────────────────────────────


def cache_dir(source: str) -> Path:
    """data/cache/<source>/ (git-ignored)."""
    path = config.data_dir() / "cache" / source
    path.mkdir(parents=True, exist_ok=True)
    return path


def write_atomic(path: Path, data: bytes) -> None:
    """Writes to a temporary file then renames, so a crash never leaves half a cache file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def write_json_gz(path: Path, obj) -> None:
    write_atomic(path, gzip.compress(json.dumps(obj, ensure_ascii=False).encode("utf-8")))


def read_json_gz(path: Path):
    return json.loads(gzip.decompress(path.read_bytes()).decode("utf-8"))

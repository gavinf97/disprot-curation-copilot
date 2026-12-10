"""Polite GET requests to the public APIs that coords/ uses (rest.uniprot.org, www.ebi.ac.uk).

One shared session with the project's User-Agent, at most about four requests per second, retries
with backoff on connection errors, 429 and 5xx, and an on-disk cache under data/cache/ so the same
file is never downloaded twice. With DISPROT_CURATION_OFFLINE=1 nothing is downloaded: only what is
already cached can be used (tests rely on this).
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import requests

from disprot_curation import config

MIN_INTERVAL = 0.25  # seconds between two requests to any host: at most 4 per second
RETRY_STATUS = {429, 500, 502, 503, 504}

_lock = threading.Lock()
_last_request = 0.0
_session: requests.Session | None = None


class FetchError(RuntimeError):
    """A request failed after every retry."""


def cache_dir(name: str) -> Path:
    """data/cache/<name>/, created on first use. data/ is git-ignored."""
    path = config.data_dir() / "cache" / name
    path.mkdir(parents=True, exist_ok=True)
    return path


def is_fresh(path: Path, max_age_days: float) -> bool:
    return path.is_file() and (time.time() - path.stat().st_mtime) < max_age_days * 86400


def _wait_turn() -> None:
    global _last_request
    with _lock:
        delay = _last_request + MIN_INTERVAL - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        _last_request = time.monotonic()


def get(url: str, params: dict | None = None, allow_redirects: bool = True,
        retries: int = 4, timeout: float = 60) -> requests.Response:
    """GET with the rate limit and retries. Returns the last response, whatever its status."""
    global _session
    if os.environ.get("DISPROT_CURATION_OFFLINE") == "1":
        raise FetchError(f"Offline (DISPROT_CURATION_OFFLINE=1) and not in the cache: {url}")
    if _session is None:
        _session = requests.Session()
        _session.headers["User-Agent"] = config.USER_AGENT
    problem = ""
    for attempt in range(retries + 1):
        _wait_turn()
        try:
            response = _session.get(url, params=params, timeout=timeout, allow_redirects=allow_redirects)
        except requests.RequestException as exc:
            problem = f"{type(exc).__name__}: {exc}"
        else:
            if response.status_code not in RETRY_STATUS:
                return response
            problem = f"HTTP {response.status_code}"
            retry_after = response.headers.get("Retry-After", "")
            if retry_after.isdigit() and attempt < retries:
                time.sleep(min(int(retry_after), 60))
                continue
        if attempt < retries:
            time.sleep(min(2 ** attempt, 30))
    raise FetchError(f"GET {url} failed after {retries + 1} attempts ({problem})")

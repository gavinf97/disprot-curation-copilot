"""Shared by the skill's scripts (skill/disprot-curate/scripts/): one JSON object on stdout, exit 0 or 1."""

from __future__ import annotations

import argparse
import json
from typing import Callable


class Parser(argparse.ArgumentParser):
    """argparse that reports bad arguments as JSON and exits 1, like every other failure."""

    def error(self, message: str):
        emit({"status": "failed", "error": message})
        raise SystemExit(1)


def emit(obj: dict) -> None:
    print(json.dumps(obj, indent=1, ensure_ascii=False))


def run(make: Callable[[], dict], succeeded: Callable[[dict], bool]) -> int:
    """Prints make()'s result, or the error it raised, as JSON. Returns the exit code."""
    try:
        result = make()
    except Exception as exc:  # network down, bad input: the caller still gets one JSON object
        emit({"status": "failed", "error": f"{type(exc).__name__}: {exc}"})
        return 1
    emit(result)
    return 0 if succeeded(result) else 1

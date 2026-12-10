"""Money gate for paid triage runs: an estimate first, an explicit cap and confirmation, a hard
stop at the cap, and an append-only spend log.

Adapted from dome-ml-observatory-triage `llm_classify/budget.py` (same author, MIT), whose rule is
kept: no paid call without a printed estimate and an explicit `--confirm`. Here the cap is per run
(`--max-usd`), required, and enforced while the run is going, not only before it.

The spend log, data/triage/spend_log.csv, gets one row when a paid run starts and one when it
ends. Amounts are list-price figures from token counts; the provider's dashboard is the fact.
"""

from __future__ import annotations

import csv
import threading
from datetime import datetime, timezone
from pathlib import Path

from disprot_curation import config

SPEND_LOG_COLUMNS = ("timestamp", "run_id", "purpose", "model", "status", "n_planned", "n_calls",
                     "estimated_usd", "list_price_usd", "max_usd", "rate_source", "events_file")


class BudgetError(RuntimeError):
    pass


def spend_log_path() -> Path:
    return config.data_dir() / "triage" / "spend_log.csv"


def check_paid_run(estimated_usd: float, max_usd: float | None, confirm: bool) -> None:
    """Refuses a paid run without --max-usd and --confirm, or when the estimate exceeds the cap."""
    if max_usd is None:
        raise BudgetError("A paid run needs --max-usd (a hard cap for this run, in USD). "
                          "Run with --estimate first to see the projected cost.")
    if max_usd <= 0:
        raise BudgetError("--max-usd must be positive.")
    if not confirm:
        raise BudgetError(f"Estimated cost ${estimated_usd:.4f}, cap ${max_usd:.2f}. "
                          "Re-run with --confirm to spend it.")
    if estimated_usd > max_usd:
        raise BudgetError(f"Estimated cost ${estimated_usd:.4f} is above the cap ${max_usd:.2f}. "
                          "Raise --max-usd or lower --limit.")


class RunBudget:
    """Thread-safe hard cap for one run.

    Before each call a worker reserves the call's worst case (estimated prompt plus max_tokens of
    output); after it, the reservation is replaced by the call's list-price cost. A call that would
    take spent + reserved above the cap is never made.
    """

    def __init__(self, max_usd: float):
        self.max_usd = float(max_usd)
        self.spent = 0.0
        self.reserved = 0.0
        self.refused = 0
        self._lock = threading.Lock()

    def reserve(self, worst_case_usd: float) -> bool:
        with self._lock:
            if self.spent + self.reserved + worst_case_usd > self.max_usd:
                self.refused += 1
                return False
            self.reserved += worst_case_usd
            return True

    def settle(self, worst_case_usd: float, actual_usd: float) -> None:
        with self._lock:
            self.reserved = max(self.reserved - worst_case_usd, 0.0)
            self.spent += actual_usd


def log_spend(row: dict, path: Path | None = None) -> None:
    """Appends one row to the spend log. Never rewrites earlier rows."""
    path = Path(path or spend_log_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=SPEND_LOG_COLUMNS, extrasaction="ignore")
        if new:
            writer.writeheader()
        writer.writerow({"timestamp": datetime.now(timezone.utc).replace(microsecond=0).isoformat(), **row})


def total_logged_usd(path: Path | None = None) -> float:
    """Sum of list-price spend over finished rows of the log (started rows carry only estimates)."""
    path = Path(path or spend_log_path())
    if not path.exists():
        return 0.0
    total = 0.0
    with path.open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            if row.get("status") != "started":
                try:
                    total += float(row.get("list_price_usd") or 0)
                except ValueError:
                    pass
    return total

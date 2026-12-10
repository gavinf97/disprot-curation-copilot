"""List prices and planning token counts, for the cost estimate and the per-run hard cap.

Prices are copied, not invented, from dome-ml-observatory-triage `pricing/pricing.yaml`
(as_of 2026-09-15, read from the providers' own pricing pages; same author, MIT). They are a
projection: the provider's dashboard or balance is the fact. Refresh them from the sources
below before a large run, or pass --price-in/--price-out (USD per 1M tokens) on the command line.
A model not listed here cannot be run without those two flags.

DeepSeek charges double at peak (01:00-04:00 and 06:00-10:00 UTC, Monday to Friday). The
estimate and the cap always use the peak rate and assume no prompt-cache hits, so they err high.
"""

from __future__ import annotations

from dataclasses import dataclass

PRICES_AS_OF = "2026-09-15"
PRICES_SOURCE = "dome-ml-observatory-triage pricing/pricing.yaml"

# USD per 1,000,000 tokens.
PRICES = {
    "deepseek-v4-flash": {
        # The id the pipeline calls; DeepSeek routes it to DeepSeek-V4.1-Flash since 2026-09-10.
        "source": "https://api-docs.deepseek.com/quick_start/pricing",
        "peak": {"input_cache_hit": 0.006, "input_cache_miss": 0.30, "output": 1.20},
        "off_peak": {"input_cache_hit": 0.003, "input_cache_miss": 0.15, "output": 0.60},
    },
    "deepseek-v4-pro": {
        "source": "https://api-docs.deepseek.com/quick_start/pricing",
        "peak": {"input_cache_hit": 0.044, "input_cache_miss": 1.32, "output": 3.96},
        "off_peak": {"input_cache_hit": 0.022, "input_cache_miss": 0.66, "output": 1.98},
    },
    "glm-5.3-flash": {
        "source": "https://docs.z.ai/guides/overview/pricing",
        "list": {"input_cache_hit": 0.03, "input_cache_miss": 0.15, "output": 0.50},
    },
    "glm-5.3": {
        "source": "https://docs.z.ai/guides/overview/pricing",
        "list": {"input_cache_hit": 0.26, "input_cache_miss": 1.4, "output": 4.4},
    },
}

# Planning output tokens per triage answer (thinking included). Not prices: about twice what the
# DOME project measured, so the estimate errs high. DeepSeek flash: 172 output tokens per abstract
# classification (pricing/token_profiles.yaml, 6,216 records, 2026-09-15). GLM-5.3-Flash at effort
# "high": 441 output tokens per record (zai_client.py E2_TOKEN_PROFILE, 250 records, 2026-11-16).
PLANNING_OUTPUT_TOKENS = {"deepseek": 400, "zai": 1000}

# Characters per token used to count prompt tokens before a run. English scientific text is
# usually nearer 4; 3 errs high.
CHARS_PER_TOKEN = 3.0


@dataclass(frozen=True)
class Rate:
    """USD per 1M tokens for one run."""

    input_cache_miss: float
    input_cache_hit: float
    output: float
    source: str

    def cost(self, prompt_tokens: int, completion_tokens: int, cache_hit_tokens: int = 0) -> float:
        miss = max(prompt_tokens - cache_hit_tokens, 0)
        return (miss * self.input_cache_miss + cache_hit_tokens * self.input_cache_hit
                + completion_tokens * self.output) / 1e6


class UnknownPrice(ValueError):
    pass


def rate_for(model: str, price_in: float | None = None, price_out: float | None = None) -> Rate:
    """The rate the estimate and the cap use: overrides if given, else the listed peak/list price."""
    if price_in is not None or price_out is not None:
        if price_in is None or price_out is None:
            raise UnknownPrice("Pass both --price-in and --price-out (USD per 1M tokens).")
        return Rate(price_in, price_in, price_out, "command line")
    entry = PRICES.get(model)
    if entry is None:
        raise UnknownPrice(f"No listed price for {model}; pass --price-in and --price-out (USD per 1M tokens).")
    table = entry.get("peak") or entry["list"]
    return Rate(table["input_cache_miss"], table["input_cache_hit"], table["output"],
                f"{entry['source']} as of {PRICES_AS_OF} (via {PRICES_SOURCE}), {'peak' if 'peak' in entry else 'list'} rate")


def estimate_tokens(text_chars: int) -> int:
    return int(text_chars / CHARS_PER_TOKEN) + 1

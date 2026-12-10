"""Chat-completion clients for DeepSeek and Z.ai (GLM), for abstract triage only.

Adapted from dome-ml-observatory-triage `src/dome_triage/llm_classify/deepseek_client.py` and
`zai_client.py` (same author, MIT), where DeepSeek flash reached Cohen's kappa 0.81 against human
curators. Kept from there, because each fixed a real failure:
- a generous `max_tokens` (6000): flash can spend a small budget thinking and never write the JSON;
- retries around the whole POST for a body cut off mid-stream (urllib3's Retry does not see it);
- `finish_reason` and token usage kept on every answer, so truncation is visible in the events;
- Z.ai: GLM-5.3 always thinks, depth is the top-level `reasoning_effort` ("high" was validated),
  cached tokens are reported as `prompt_tokens_details.cached_tokens`, and a 300 s timeout.
No tools are ever sent. Keys come from the environment and are never printed.

Only abstracts (title, journal, year, abstract) are sent to these providers. Full text that is
not open access never goes to DeepSeek or Z.ai (AGENTS.md).
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


@dataclass(frozen=True)
class ModelSpec:
    model: str
    provider: str  # deepseek | zai
    base_url: str
    key_env: str
    timeout: float


DEEPSEEK_URL = "https://api.deepseek.com"
ZAI_URL = "https://api.z.ai/api/paas/v4"  # the pay-as-you-go API, not the Coding Plan endpoint

MODELS = {
    "deepseek-v4-flash": ModelSpec("deepseek-v4-flash", "deepseek", DEEPSEEK_URL, "DEEPSEEK_API_KEY", 120.0),
    "deepseek-v4-pro": ModelSpec("deepseek-v4-pro", "deepseek", DEEPSEEK_URL, "DEEPSEEK_API_KEY", 180.0),
    "glm-5.3-flash": ModelSpec("glm-5.3-flash", "zai", ZAI_URL, "ZAI_API_KEY", 300.0),
    "glm-5.3": ModelSpec("glm-5.3", "zai", ZAI_URL, "ZAI_API_KEY", 300.0),
}

ZAI_REASONING_EFFORTS = ("minimal", "low", "medium", "high", "xhigh", "max")
DEFAULT_MAX_TOKENS = 6000

_NETWORK_ERRORS = (requests.exceptions.ChunkedEncodingError, requests.exceptions.ConnectionError,
                   requests.exceptions.Timeout)


class ProviderError(RuntimeError):
    """A non-2xx answer. `fatal` is True for errors a retry cannot fix (bad key, model, balance)."""

    def __init__(self, message: str, status: int | None):
        super().__init__(message)
        self.status = status
        self.fatal = status in (400, 401, 402, 403, 404, 422)


@dataclass
class ChatResponse:
    content: str
    reasoning_content: str | None
    prompt_tokens: int
    completion_tokens: int
    cache_hit_tokens: int = 0
    reasoning_tokens: int = 0
    finish_reason: str | None = None
    served_model: str | None = None
    raw: dict = field(default_factory=dict, repr=False)


def model_spec(model: str) -> ModelSpec:
    if model not in MODELS:
        raise ValueError(f"Unknown model {model!r}. Known: {', '.join(MODELS)}")
    return MODELS[model]


def _session(pool: int) -> requests.Session:
    session = requests.Session()
    retry = Retry(total=5, backoff_factor=1.0, status_forcelist=[429, 500, 502, 503, 504], allowed_methods=["POST"],
                  respect_retry_after_header=True)
    adapter = HTTPAdapter(max_retries=retry, pool_connections=4, pool_maxsize=max(pool, 4))
    session.mount("https://", adapter)
    return session


def parse_usage(data: dict) -> dict:
    """Token counts from either provider's `usage` block."""
    usage = data.get("usage") or {}
    cache_hit = usage.get("prompt_cache_hit_tokens")
    if cache_hit is None:  # Z.ai
        cache_hit = (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
    reasoning = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0
    return {
        "prompt_tokens": int(usage.get("prompt_tokens") or 0),
        "completion_tokens": int(usage.get("completion_tokens") or 0),
        "cache_hit_tokens": int(cache_hit or 0),
        "reasoning_tokens": int(reasoning or 0),
    }


class ChatClient:
    """POST {base_url}/chat/completions for one model. Thread-safe (one shared session)."""

    def __init__(self, model: str, api_key: str | None = None, reasoning_effort: str = "high",
                 disable_thinking: bool = False, max_tokens: int = DEFAULT_MAX_TOKENS, workers: int = 8,
                 session: requests.Session | None = None):
        self.spec = model_spec(model)
        self.model = model
        self._api_key = api_key if api_key is not None else os.environ.get(self.spec.key_env, "")
        if not self._api_key:
            raise ValueError(f"{self.spec.key_env} is not set. Put it in the repository's .env (never committed).")
        if reasoning_effort not in ZAI_REASONING_EFFORTS:
            raise ValueError(f"reasoning_effort must be one of {ZAI_REASONING_EFFORTS}")
        self.reasoning_effort = reasoning_effort
        self.disable_thinking = disable_thinking
        self.max_tokens = max_tokens
        self.session = session or _session(workers)

    def __repr__(self) -> str:  # never show the key
        return f"ChatClient(model={self.model!r}, provider={self.spec.provider!r})"

    def settings(self) -> dict:
        """What shapes the answer besides the prompt; stored on every event."""
        out = {"max_tokens": self.max_tokens, "temperature": 0.0, "json_mode": True}
        if self.spec.provider == "zai":
            out["reasoning_effort"] = self.reasoning_effort
        elif self.disable_thinking:
            out["thinking"] = "disabled"
        return out

    def build_body(self, messages: list[dict]) -> dict:
        body = {
            "model": self.model,
            "messages": messages,
            "max_tokens": self.max_tokens,
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
        }
        if self.spec.provider == "zai":
            body["thinking"] = {"type": "enabled"}  # GLM-5.3 cannot switch thinking off
            body["reasoning_effort"] = self.reasoning_effort
        elif self.disable_thinking:
            body["thinking"] = {"type": "disabled"}
        return body

    def chat(self, messages: list[dict], network_retries: int = 3) -> ChatResponse:
        body = self.build_body(messages)
        headers = {"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"}
        resp = None
        for attempt in range(network_retries + 1):
            try:
                resp = self.session.post(f"{self.spec.base_url}/chat/completions", headers=headers, json=body,
                                         timeout=self.spec.timeout)
                break
            except _NETWORK_ERRORS:
                if attempt >= network_retries:
                    raise
                time.sleep(2 ** attempt)
        if not resp.ok:
            raise ProviderError(f"{self.spec.provider} error {resp.status_code} for {self.model}: {resp.text[:500]}",
                                resp.status_code)
        data = resp.json()
        choice = (data.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        return ChatResponse(
            content=message.get("content") or "",
            reasoning_content=message.get("reasoning_content"),
            finish_reason=choice.get("finish_reason"),
            served_model=data.get("model"),
            raw=data,
            **parse_usage(data),
        )

    def close(self) -> None:
        self.session.close()

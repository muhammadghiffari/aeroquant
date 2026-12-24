"""
model_gateway.py — the only way to a language model.

Each policy has an ordered list of providers. The first one that returns a valid
structured answer wins; any failure moves on to the next one.

Only official addresses are allowed: Anthropic, and Featherless as an optional
fallback. Any other address stops the program. Do not add a proxy, and do not use a
subscription token in place of an API key.

Environment: ANTHROPIC_API_KEY (needed), FEATHERLESS_API_KEY (optional fallback),
ANTHROPIC_FAST_MODEL and ANTHROPIC_REASONING_MODEL (optional).
"""

from __future__ import annotations

import logging
import math
import os
import threading
import time
from dataclasses import dataclass
from typing import Literal, TypeVar

from langchain_anthropic import ChatAnthropic
from langchain_openai import ChatOpenAI
from pydantic import BaseModel

logger = logging.getLogger("aeroquant.model_gateway")

T = TypeVar("T", bound=BaseModel)

ANTHROPIC_URL = "https://api.anthropic.com"
FEATHERLESS_URL = "https://api.featherless.ai/v1"
APPROVED_URLS = frozenset({ANTHROPIC_URL, FEATHERLESS_URL})

FAST_MODEL = "claude-haiku-5-5"
REASONING_MODEL = "claude-sonnet-5-6"
FALLBACK_MODEL = "Qwen/Qwen3-32B"

# Thinking models can need tens of seconds. A clean refusal still comes back at once.
_TIMEOUT_S = 60
_MAX_OUTPUT_TOKENS = 8_000

# US dollars for a million tokens, input and output, from Anthropic's price list on 2026-12-24.
PRICES = {
    FAST_MODEL: (0.10, 0.50),
    REASONING_MODEL: (2.00, 10.00),
    FALLBACK_MODEL: (0.0, 0.0),  # Featherless sells a monthly plan, not tokens
}


def check_base_url(url: str) -> str:
    """Return an approved address, or stop."""
    if url.rstrip("/") not in APPROVED_URLS:
        raise ValueError(f"{url!r} is not an approved model address")
    return url


def _anthropic(model: str) -> ChatAnthropic:
    return ChatAnthropic(
        model=model,
        api_key=os.environ["ANTHROPIC_API_KEY"],
        base_url=check_base_url(os.environ.get("ANTHROPIC_BASE_URL", ANTHROPIC_URL)),
        max_tokens=_MAX_OUTPUT_TOKENS,
        timeout=_TIMEOUT_S,
        max_retries=0,  # the next provider in the list is the retry
    )


def _featherless(model: str) -> ChatOpenAI:
    return ChatOpenAI(
        model=model,
        base_url=check_base_url(FEATHERLESS_URL),
        api_key=os.environ["FEATHERLESS_API_KEY"],
        max_tokens=_MAX_OUTPUT_TOKENS,
        timeout=_TIMEOUT_S,
        max_retries=0,
    )


@dataclass
class _ProviderHealth:
    consecutive_failures: int = 0
    open_until: float = 0.0  # epoch seconds; the provider is skipped until then


class CircuitBreaker:
    """Skip a provider for a while after repeated failures."""

    def __init__(self, failure_threshold: int = 3, cooldown_seconds: float = 60.0):
        self.failure_threshold = failure_threshold
        self.cooldown_seconds = cooldown_seconds
        self._state: dict[str, _ProviderHealth] = {}

    def is_open(self, provider_name: str) -> bool:
        health = self._state.get(provider_name)
        return bool(health and time.time() < health.open_until)

    def record_success(self, provider_name: str) -> None:
        self._state[provider_name] = _ProviderHealth()

    def record_failure(self, provider_name: str) -> None:
        health = self._state.setdefault(provider_name, _ProviderHealth())
        health.consecutive_failures += 1
        if health.consecutive_failures >= self.failure_threshold:
            health.open_until = time.time() + self.cooldown_seconds
            logger.warning("circuit_breaker_open provider=%s", provider_name)


def _build_role_chains() -> dict[str, list[tuple[str, object]]]:
    def chain(model: str) -> list[tuple[str, object]]:
        providers: list[tuple[str, object]] = [(model, _anthropic(model))]
        if os.environ.get("FEATHERLESS_API_KEY"):
            providers.append((FALLBACK_MODEL, _featherless(FALLBACK_MODEL)))
        return providers

    return {
        "fast_analysis": chain(os.environ.get("ANTHROPIC_FAST_MODEL", FAST_MODEL)),
        "strong_reasoning": chain(os.environ.get("ANTHROPIC_REASONING_MODEL", REASONING_MODEL)),
    }


class ModelGateway:
    """Structured answers from an ordered list of providers for each policy."""

    def __init__(self, max_usd: float = 1.00) -> None:
        if not (math.isfinite(max_usd) and max_usd >= 0):  # nan would pass every comparison with the cost
            raise ValueError(f"the spending limit must be an amount of 0 or more, not {max_usd}")
        self._chains = _build_role_chains()
        for chain in self._chains.values():
            for name, _ in chain:
                if name not in PRICES:
                    raise ValueError(f"no price is known for {name}; add it to PRICES in model_gateway.py")
        self.max_usd, self.spent_usd = max_usd, 0.0
        self._lock = threading.Lock()  # two agents may ask at the same time
        self._breaker = CircuitBreaker()

    def _reserve(self, name: str, messages: list) -> float:
        """Set aside the most this call can cost, or refuse it. A failed call keeps its share."""
        price_in, price_out = PRICES[name]
        tokens_in = len(str(messages)) / 2 + 2_000  # more than real text needs, plus the schema
        most = (tokens_in * price_in + _MAX_OUTPUT_TOKENS * price_out) / 1_000_000
        with self._lock:
            if self.spent_usd + most > self.max_usd:
                raise RuntimeError(f"the spending limit of ${self.max_usd:.2f} would be passed")
            self.spent_usd += most
        return most

    def _settle(self, name: str, reserved: float, usage: dict | None) -> None:
        """Replace the reserved amount with the real cost."""
        if usage is None:
            return
        price_in, price_out = PRICES[name]
        cost = (usage["input_tokens"] * price_in + usage["output_tokens"] * price_out) / 1_000_000
        with self._lock:
            self.spent_usd += cost - reserved

    def generate(
        self,
        *,
        role: str,
        policy: Literal["fast_analysis", "strong_reasoning"],
        messages: list,
        response_model: type[T],
        correlation_id: str,
    ) -> tuple[T, str]:
        """Return the parsed answer and the name of the model that gave it."""
        last_error: Exception | None = None
        for name, client in self._chains[policy]:
            if self._breaker.is_open(name):
                continue
            reserved = self._reserve(name, messages)
            try:
                # JSON schema output: current Claude models refuse a forced tool call.
                result = client.with_structured_output(
                    response_model, include_raw=True, method="json_schema"
                ).invoke(messages, config={"run_name": role, "tags": [correlation_id, name]})
                self._settle(name, reserved, result["raw"].usage_metadata)
                if result["parsed"] is None:
                    raise ValueError(f"{name} returned an answer that does not fit the schema")
                self._breaker.record_success(name)
                logger.info("model_call_ok role=%s model=%s", role, name)
                return result["parsed"], name
            except Exception as exc:  # noqa: BLE001 — any failure means: try the next one
                self._breaker.record_failure(name)
                logger.warning("model_call_failed role=%s model=%s error=%s", role, name, exc)
                last_error = exc
        raise RuntimeError(f"No provider answered for role={role}: {last_error}")

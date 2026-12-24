"""Centralized chat-model construction for every LLM-calling agent.

Gemini counts invisible "thinking" tokens against ``max_output_tokens``. A cap
sized for the visible answer alone therefore truncates it: on 2026-08-30 and
2026-09-06 repo_analyst spent its whole 8,192-token budget and returned JSON
cut off mid-object, which became 0 gaps -> 0 files -> "QA failed, score 0.0".

Callers pass the size of the *answer* they need; ``build_chat_llm`` adds the
thinking headroom, so no agent has to know which model is configured. Never
send ``thinking_budget=0``: Pro models reject it, which silently disabled the
QA completeness check on every run.
"""

from __future__ import annotations

from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_openai import ChatOpenAI
from pydantic import SecretStr

from reposentinel.config.settings import Settings
from reposentinel.schemas.core import LLMUsage
from reposentinel.utils.logging import get_logger

log = get_logger(__name__)

# USD per 1M tokens, (input, output). This is exactly the kind of number
# that goes stale the moment a provider changes pricing -- verify against
# the provider's current pricing page before trusting cost_usd for billing
# decisions. Unknown models are reported as 0.0 with a warning, never guessed.
# Gemini 2.5 names are routed to (and billed as) their replacements since
# 2026-12-01. gemini-3.8-flash uses the rate effective 2027-01-01; until then
# it is half that, so costs before that date are over-estimated.
MODEL_PRICING: dict[str, tuple[float, float]] = {
    "gemini-3.8-flash": (1.50, 7.50),
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-2.5-pro": (1.50, 7.50),
    "gemini-2.5-flash": (0.30, 2.50),
    "gpt-4o": (2.50, 10.00),
    "gpt-4o-mini": (0.15, 0.60),
}

RETIRED_MODELS: dict[str, str] = {
    "gemini-2.5-pro": "gemini-3.8-flash",
    "gemini-2.5-flash": "gemini-3.5-flash-lite",
}

# Unused headroom is not billed, so this is deliberately generous.
THINKING_HEADROOM_TOKENS = 16_384
REQUEST_TIMEOUT_SECONDS = 180

# Models we've already warned about once this process, so an unknown model
# produces a single log line instead of one per LLM call -- the same "wall
# of duplicate warnings nobody reads" mistake this codebase has made before.
_unknown_model_warned: set[str] = set()


def extract_usage(response: AIMessage, model_name: str) -> LLMUsage:
    """Pull real token counts (and an estimated cost) off an LLM response.

    Null-safe by design: usage_metadata isn't guaranteed present on every
    provider/version, and silently returning zeros here must never raise --
    that would turn a missing-usage-data situation into a pipeline failure,
    which is a worse outcome than an under-reported (zero) cost.
    """
    usage: Any = getattr(response, "usage_metadata", None)
    # isinstance, not just truthiness: usage_metadata is a real dict (or
    # absent) on an actual response. Anything else -- including a MagicMock
    # auto-fabricating a truthy attribute in a test that isn't exercising
    # usage tracking -- must degrade to zeros, not raise trying to .get()
    # off something that was never a dict.
    if not isinstance(usage, dict):
        return LLMUsage()

    prompt_tokens = usage.get("input_tokens", 0) or 0
    completion_tokens = usage.get("output_tokens", 0) or 0
    total_tokens = usage.get("total_tokens", 0) or (prompt_tokens + completion_tokens)

    cost_usd = estimate_cost(model_name, prompt_tokens, completion_tokens)
    return LLMUsage(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
        cost_usd=cost_usd,
    )


def estimate_cost(model_name: str, prompt_tokens: int, completion_tokens: int) -> float:
    """Estimate USD cost from a model's per-1M-token rate. Returns 0.0 for
    an unrecognized model rather than guessing -- see MODEL_PRICING."""
    pricing = MODEL_PRICING.get(model_name)
    if pricing is None:
        if model_name not in _unknown_model_warned:
            _unknown_model_warned.add(model_name)
            log.warning(
                "llm_factory.unknown_model_pricing",
                model_name=model_name,
                detail="cost_usd will be 0.0 for this model until MODEL_PRICING is updated",
            )
        return 0.0
    input_rate, output_rate = pricing
    return (prompt_tokens / 1_000_000) * input_rate + (completion_tokens / 1_000_000) * output_rate


def build_chat_llm(
    settings: Settings,
    max_output_tokens: int | None = None,
    temperature: float | None = None,
    json_mode: bool = False,
    thinking_tokens: int = THINKING_HEADROOM_TOKENS,
) -> BaseChatModel:
    """Build the configured chat model.

    Args:
        settings: application settings (provider, model name, API keys).
        max_output_tokens: visible answer size; defaults to
            ``settings.max_tokens_per_call``. Thinking headroom is added on top.
        temperature: overrides ``settings.temperature`` when given.
        json_mode: ask Gemini for ``application/json`` output. Ignored for
            OpenAI, whose JSON mode cannot return a top-level array.
        thinking_tokens: headroom for Gemini. 0 makes ``max_output_tokens`` a hard cap.
    """
    resolved_tokens = (
        max_output_tokens if max_output_tokens is not None else settings.max_tokens_per_call
    )
    resolved_temp = temperature if temperature is not None else settings.temperature

    if settings.provider == "gemini":
        kwargs: dict[str, Any] = {
            "model": settings.model_name,
            "max_output_tokens": resolved_tokens + thinking_tokens,
            "google_api_key": settings.gemini_api_key or None,
            "timeout": REQUEST_TIMEOUT_SECONDS,
            "max_retries": 3,
        }
        if settings.model_name.startswith("gemini-3"):
            # Extraction/templating tasks: "low" is the least 3.8 Flash accepts.
            # These models ignore temperature, so it is not sent.
            kwargs["thinking_level"] = "low"
        else:
            kwargs["temperature"] = resolved_temp
        if json_mode:
            kwargs["response_mime_type"] = "application/json"
        return ChatGoogleGenerativeAI(**kwargs)
    return ChatOpenAI(
        model=settings.model_name,
        temperature=resolved_temp,
        api_key=SecretStr(settings.openai_api_key) if settings.openai_api_key else None,
        timeout=REQUEST_TIMEOUT_SECONDS,
        # max_tokens is a real pydantic field on ChatOpenAI at runtime; mypy
        # can't see it because langchain-openai's stubs don't expose the
        # dynamically-generated pydantic __init__ signature.
        max_tokens=resolved_tokens,  # type: ignore[call-arg]
    )

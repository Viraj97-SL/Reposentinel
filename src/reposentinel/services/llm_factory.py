"""Centralized chat-model construction for every LLM-calling agent.

Every agent used to build its own ``ChatGoogleGenerativeAI``/``ChatOpenAI``
instance with near-identical (copy-pasted) code, and none of the six call
sites ever set ``thinking_budget``. Gemini 2.5 models default to *dynamic*
thinking, and the thinking tokens share the same ``max_output_tokens``
budget as the visible response. For single-shot extraction/classification/
templated-generation tasks — which is everything these agents do, none of
them need multi-step chain-of-thought — that shared budget can (and in
production did) get consumed almost entirely by invisible reasoning, leaving
little or nothing for the actual JSON/markdown the agent needs back.

This was the root cause of ``repo_analyst.gap_parse_failed``: the LLM's
*visible* response was cut off mid-object, which cascaded into 0 gaps -> 0
scout results -> 0 synthesized files -> an instant QA failure. It was at its
worst in ``qa_validator``, which only budgeted 256 output tokens total.

Centralizing construction here means there's exactly one place that decides
the thinking budget, instead of six places that all have to remember.
"""

from __future__ import annotations

from typing import Any

from langchain_core.messages import AIMessage
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_openai import ChatOpenAI

from reposentinel.config.settings import Settings
from reposentinel.schemas.core import LLMUsage
from reposentinel.utils.logging import get_logger

log = get_logger(__name__)

# USD per 1M tokens, (input, output). This is exactly the kind of number
# that goes stale the moment a provider changes pricing -- verify against
# the provider's current pricing page before trusting cost_usd for billing
# decisions. Deliberately does NOT include gemini-3.5-flash (this repo's
# configured default): it's a model released after this codebase's
# knowledge of Gemini pricing, so guessing a number here would be a
# fabricated cost silently presented as real. Unknown models fall through
# to _UNKNOWN_MODEL_COST_WARNED below instead.
MODEL_PRICING: dict[str, tuple[float, float]] = {
    "gemini-1.5-flash": (0.075, 0.30),
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-2.5-pro": (1.25, 10.00),
    "gpt-4o": (2.50, 10.00),
    "gpt-4o-mini": (0.15, 0.60),
}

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
    thinking_budget: int | None = None,
):
    """Build the configured chat model with an explicit, safe token budget.

    Args:
        settings: application settings (provider, model name, API keys).
        max_output_tokens: overrides ``settings.max_tokens_per_call`` when given.
        temperature: overrides ``settings.temperature`` when given.
        thinking_budget: Gemini thinking token cap. None (default) = dynamic
            thinking — the model decides; this is the only mode supported by
            gemini-2.5-pro. Pass 0 only with gemini-2.5-flash to fully disable
            thinking for very simple calls. Ignored for non-Gemini providers.
    """
    resolved_tokens = max_output_tokens if max_output_tokens is not None else settings.max_tokens_per_call
    resolved_temp = temperature if temperature is not None else settings.temperature

    if settings.provider == "gemini":
        kwargs: dict = dict(
            model=settings.model_name,
            temperature=resolved_temp,
            max_output_tokens=resolved_tokens,
            google_api_key=settings.gemini_api_key or None,
        )
        if thinking_budget is not None:
            kwargs["thinking_budget"] = thinking_budget
        return ChatGoogleGenerativeAI(**kwargs)
    return ChatOpenAI(
        model=settings.model_name,
        temperature=resolved_temp,
        # max_tokens is a real pydantic field on ChatOpenAI at runtime; mypy
        # can't see it because langchain-openai's stubs don't expose the
        # dynamically-generated pydantic __init__ signature.
        max_tokens=resolved_tokens,  # type: ignore[call-arg]
    )

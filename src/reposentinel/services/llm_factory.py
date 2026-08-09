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

from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_openai import ChatOpenAI

from reposentinel.config.settings import Settings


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

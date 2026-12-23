"""Unit tests for the centralized LLM factory.

Regression coverage for the production bug where none of the six
hand-rolled ``_build_llm`` methods set ``thinking_budget``, letting Gemini
2.5's dynamic thinking silently consume the visible-output token budget and
truncate JSON mid-object (repo_analyst.gap_parse_failed and friends).
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from langchain_core.messages import HumanMessage

from reposentinel.services.llm_factory import (
    THINKING_HEADROOM_TOKENS,
    build_chat_llm,
    estimate_cost,
    extract_usage,
)


class TestBuildChatLlm:
    def test_gemini_uses_dynamic_thinking_by_default(self, settings):
        """thinking_budget must be omitted (dynamic thinking) by default.

        gemini-2.5-pro only supports dynamic thinking — passing
        thinking_budget=0 to it is invalid. thinking_budget must therefore
        stay unset unless a caller explicitly opts in via the
        thinking_budget parameter (see test_explicit_thinking_budget_override).
        """
        with patch("reposentinel.services.llm_factory.ChatGoogleGenerativeAI") as MockLLM:
            build_chat_llm(settings)
            assert "thinking_budget" not in MockLLM.call_args.kwargs

    def test_gemini_uses_settings_defaults(self, settings):
        with patch("reposentinel.services.llm_factory.ChatGoogleGenerativeAI") as MockLLM:
            build_chat_llm(settings)
            kwargs = MockLLM.call_args.kwargs
            assert kwargs["model"] == settings.model_name
            assert kwargs["temperature"] == settings.temperature
            assert (
                kwargs["max_output_tokens"]
                == settings.max_tokens_per_call + THINKING_HEADROOM_TOKENS
            )
            assert kwargs["google_api_key"] == settings.gemini_api_key

    def test_max_output_tokens_override(self, settings):
        with patch("reposentinel.services.llm_factory.ChatGoogleGenerativeAI") as MockLLM:
            build_chat_llm(settings, max_output_tokens=256)
            assert MockLLM.call_args.kwargs["max_output_tokens"] == 256 + THINKING_HEADROOM_TOKENS

    def test_temperature_override(self, settings):
        with patch("reposentinel.services.llm_factory.ChatGoogleGenerativeAI") as MockLLM:
            build_chat_llm(settings, temperature=0.7)
            assert MockLLM.call_args.kwargs["temperature"] == 0.7

    def test_gemini_3_uses_low_thinking_level(self, settings):
        settings.model_name = "gemini-3.8-flash"
        with patch("reposentinel.services.llm_factory.ChatGoogleGenerativeAI") as MockLLM:
            build_chat_llm(settings, json_mode=True)
            assert MockLLM.call_args.kwargs["thinking_level"] == "low"
            assert MockLLM.call_args.kwargs["response_mime_type"] == "application/json"

    def test_request_actually_sent_to_gemini(self, settings):
        """Unmocked: what the real client library puts on the wire."""
        settings.model_name = "gemini-3.8-flash"
        llm = build_chat_llm(settings, max_output_tokens=100, json_mode=True)
        config = llm._prepare_request([HumanMessage(content="hi")])["config"]
        assert config.max_output_tokens == 100 + THINKING_HEADROOM_TOKENS
        assert config.response_mime_type == "application/json"
        assert config.thinking_config.thinking_budget is None
        assert config.thinking_config.thinking_level.value == "LOW"
        assert config.temperature is None  # deprecated by Gemini 3.6+

    def test_missing_api_key_becomes_none_not_empty_string(self, settings):
        settings.gemini_api_key = ""
        with patch("reposentinel.services.llm_factory.ChatGoogleGenerativeAI") as MockLLM:
            build_chat_llm(settings)
            assert MockLLM.call_args.kwargs["google_api_key"] is None

    def test_openai_provider_does_not_pass_thinking_budget(self, settings):
        """ChatOpenAI has no thinking_budget kwarg — must never receive one."""
        settings.provider = "openai"
        with patch("reposentinel.services.llm_factory.ChatOpenAI") as MockLLM:
            build_chat_llm(settings)
            assert "thinking_budget" not in MockLLM.call_args.kwargs
            assert MockLLM.call_args.kwargs["max_tokens"] == settings.max_tokens_per_call


class TestExtractUsage:
    """total_tokens has been silently 0 in every stored run for as long as
    AgentOutput lacked the field — these lock in the fix so it can't regress
    back to "always zero" without a test failing.
    """

    def test_extracts_real_token_counts(self):
        response = MagicMock()
        response.usage_metadata = {
            "input_tokens": 100,
            "output_tokens": 50,
            "total_tokens": 150,
        }
        usage = extract_usage(response, "gemini-2.5-flash")
        assert usage.prompt_tokens == 100
        assert usage.completion_tokens == 50
        assert usage.total_tokens == 150
        assert usage.cost_usd > 0

    def test_missing_usage_metadata_returns_zeros_not_raises(self):
        response = MagicMock()
        response.usage_metadata = None
        usage = extract_usage(response, "gemini-2.5-flash")
        assert usage.total_tokens == 0
        assert usage.cost_usd == 0.0

    def test_response_without_usage_metadata_attr_returns_zeros(self):
        # A bare object with no usage_metadata attribute at all, unlike a
        # MagicMock (which fabricates any attribute access).
        response = object()
        usage = extract_usage(response, "gemini-2.5-flash")
        assert usage.total_tokens == 0

    def test_unknown_model_gets_zero_cost_not_a_guess(self):
        usage = extract_usage(
            MagicMock(
                usage_metadata={"input_tokens": 100, "output_tokens": 50, "total_tokens": 150}
            ),
            "some-future-model-not-in-pricing-table",
        )
        assert usage.total_tokens == 150
        assert usage.cost_usd == 0.0


class TestEstimateCost:
    def test_known_model_computes_nonzero_cost(self):
        cost = estimate_cost(
            "gemini-2.5-flash", prompt_tokens=1_000_000, completion_tokens=1_000_000
        )
        assert cost == pytest.approx(0.30 + 2.50)

    def test_unknown_model_returns_zero(self):
        assert estimate_cost("not-a-real-model", 1000, 1000) == 0.0

    def test_zero_tokens_costs_zero(self):
        assert estimate_cost("gemini-2.5-flash", 0, 0) == 0.0

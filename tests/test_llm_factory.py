"""Unit tests for the centralized LLM factory.

Regression coverage for the production bug where none of the six
hand-rolled ``_build_llm`` methods set ``thinking_budget``, letting Gemini
2.5's dynamic thinking silently consume the visible-output token budget and
truncate JSON mid-object (repo_analyst.gap_parse_failed and friends).
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from reposentinel.services.llm_factory import build_chat_llm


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
            assert kwargs["max_output_tokens"] == settings.max_tokens_per_call
            assert kwargs["google_api_key"] == settings.gemini_api_key

    def test_max_output_tokens_override(self, settings):
        with patch("reposentinel.services.llm_factory.ChatGoogleGenerativeAI") as MockLLM:
            build_chat_llm(settings, max_output_tokens=256)
            assert MockLLM.call_args.kwargs["max_output_tokens"] == 256

    def test_temperature_override(self, settings):
        with patch("reposentinel.services.llm_factory.ChatGoogleGenerativeAI") as MockLLM:
            build_chat_llm(settings, temperature=0.7)
            assert MockLLM.call_args.kwargs["temperature"] == 0.7

    def test_explicit_thinking_budget_override(self, settings):
        with patch("reposentinel.services.llm_factory.ChatGoogleGenerativeAI") as MockLLM:
            build_chat_llm(settings, thinking_budget=1024)
            assert MockLLM.call_args.kwargs["thinking_budget"] == 1024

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

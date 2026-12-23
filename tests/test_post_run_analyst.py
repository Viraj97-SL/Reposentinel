"""Unit tests for PostRunAnalystAgent — previously had zero dedicated test coverage."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from reposentinel.agents.post_run_analyst import PostRunAnalystAgent
from reposentinel.schemas.core import AgentContext, AgentStatus


@pytest.fixture()
def agent(settings, mock_llm):
    with patch("reposentinel.services.llm_factory.ChatGoogleGenerativeAI", return_value=mock_llm):
        a = PostRunAnalystAgent(settings=settings, memory_store=MagicMock())
        a._llm = mock_llm
        return a


class TestPostRunAnalystAgent:
    def test_name(self, agent):
        assert agent.name == "post_run_analyst"

    @pytest.mark.asyncio
    async def test_validate_input_always_true(self, agent, base_context):
        assert await agent.validate_input(base_context) is True

    # ------------------------------------------------------------------
    # _build_summary
    # ------------------------------------------------------------------

    def test_build_summary_includes_error_when_present(self, agent):
        summary = agent._build_summary({}, {}, {}, 0, {}, "boom")
        assert "Error: boom" in summary

    def test_build_summary_omits_error_line_when_absent(self, agent):
        summary = agent._build_summary({}, {}, {}, 0, {}, None)
        assert "Error:" not in summary

    def test_build_summary_identifies_slowest_agent(self, agent):
        summary = agent._build_summary({}, {}, {"planner": 100, "qa_validator": 5000}, 0, {}, None)
        assert "Slowest agent: qa_validator (5000ms)" in summary

    # ------------------------------------------------------------------
    # _default_analysis
    # ------------------------------------------------------------------

    def test_default_analysis_outcome_failure_on_error(self, agent):
        analysis = agent._default_analysis({"quality_score": 90}, 1000, "boom")
        assert analysis["performance_summary"]["outcome"] == "failure"
        assert analysis["anomalies"] == ["boom"]

    def test_default_analysis_outcome_success_above_threshold(self, agent, settings):
        analysis = agent._default_analysis(
            {"quality_score": settings.quality_threshold + 5}, 1000, None
        )
        assert analysis["performance_summary"]["outcome"] == "success"

    def test_default_analysis_outcome_partial_below_threshold(self, agent, settings):
        analysis = agent._default_analysis(
            {"quality_score": settings.quality_threshold - 5}, 1000, None
        )
        assert analysis["performance_summary"]["outcome"] == "partial"

    def test_default_analysis_efficiency_rating_scales_with_tokens(self, agent):
        assert (
            agent._default_analysis({}, 10_000, None)["performance_summary"]["efficiency_rating"]
            == "high"
        )
        assert (
            agent._default_analysis({}, 75_000, None)["performance_summary"]["efficiency_rating"]
            == "medium"
        )
        assert (
            agent._default_analysis({}, 150_000, None)["performance_summary"]["efficiency_rating"]
            == "low"
        )

    # ------------------------------------------------------------------
    # _parse_analysis
    # ------------------------------------------------------------------

    def test_parse_analysis_fills_missing_fields(self, agent):
        raw = '{"performance_summary": {}}'
        result = agent._parse_analysis(raw, {"quality_score": 77.0}, 2000, None)
        assert result["performance_summary"]["quality_score"] == 77.0
        assert result["performance_summary"]["total_tokens"] == 2000
        assert result["insights"] == []
        assert result["recommendations"] == []
        assert result["anomalies"] == []

    def test_parse_analysis_invalid_json_falls_back_to_default(self, agent):
        result = agent._parse_analysis("not json", {"quality_score": 50.0}, 1000, "boom")
        assert result["anomalies"] == ["boom"]

    def test_parse_analysis_failure_sets_last_parse_failed_flag(self, agent):
        assert agent._last_parse_failed is False
        agent._parse_analysis("not json", {"quality_score": 50.0}, 1000, "boom")
        assert agent._last_parse_failed is True

    # ------------------------------------------------------------------
    # execute — integration
    # ------------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_execute_success_parses_llm_output(self, agent, base_context, mock_llm):
        mock_llm.ainvoke.return_value = MagicMock(
            content='{"performance_summary": {"outcome": "success"}, "insights": ["good run"], '
            '"recommendations": [], "anomalies": []}'
        )
        ctx = AgentContext(
            run_id=base_context.run_id,
            repo_url=base_context.repo_url,
            target_branch=base_context.target_branch,
            payload={"validation_data": {"quality_score": 90.0}, "total_tokens": 5000},
        )
        output = await agent.execute(ctx)
        assert output.status == AgentStatus.SUCCESS
        assert output.agent_name == "post_run_analyst"
        assert output.data["insights"] == ["good run"]

    @pytest.mark.asyncio
    async def test_execute_falls_back_to_default_on_llm_error(self, agent, base_context, mock_llm):
        mock_llm.ainvoke.side_effect = Exception("API down")
        ctx = AgentContext(
            run_id=base_context.run_id,
            repo_url=base_context.repo_url,
            target_branch=base_context.target_branch,
            payload={"validation_data": {"quality_score": 90.0}, "error": "pipeline failed"},
        )
        output = await agent.execute(ctx)
        assert output.status == AgentStatus.SUCCESS
        assert output.data["performance_summary"]["outcome"] == "failure"
        assert output.data["anomalies"] == ["pipeline failed"]
        assert output.data["llm_parse_failures"] == 1

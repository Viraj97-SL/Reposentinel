"""Unit tests for PlannerAgent — previously had zero dedicated test coverage."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from reposentinel.agents.planner import PlannerAgent
from reposentinel.schemas.core import AgentContext, AgentStatus


@pytest.fixture()
def agent(settings, mock_llm):
    with patch("reposentinel.services.llm_factory.ChatGoogleGenerativeAI", return_value=mock_llm):
        a = PlannerAgent(settings=settings, memory_store=MagicMock())
        a._llm = mock_llm
        return a


async def test_the_call_is_handed_over_for_storage(agent, base_context, mock_llm):
    """SPEC-005 FR-8."""
    calls = []
    agent.record_call = calls.append
    await agent.execute(base_context)
    mock_llm.ainvoke.side_effect = RuntimeError("quota exceeded")
    await agent.execute(base_context)
    answered, failed = calls
    assert answered.step == failed.step == "planning"
    assert "strategic planner" in answered.prompt and "run plan" in answered.input
    assert "Deep Learning" in answered.answer and answered.failure is None
    assert failed.answer == "" and "quota exceeded" in failed.failure


class TestPlannerAgent:
    def test_name(self, agent):
        assert agent.name == "planner"

    @pytest.mark.asyncio
    async def test_validate_input_always_true(self, agent, base_context):
        assert await agent.validate_input(base_context) is True

    # ------------------------------------------------------------------
    # _derive_skip_topics
    # ------------------------------------------------------------------

    def test_skip_topics_recent_and_strong(self, agent):
        prior = {
            "known_topics": {
                "Deep Learning": {
                    "best_quality_score": 90,
                    "last_covered_at": (datetime.now(UTC) - timedelta(days=5)).isoformat(),
                }
            }
        }
        assert agent._derive_skip_topics(prior) == ["Deep Learning"]

    def test_skip_topics_excludes_stale(self, agent):
        prior = {
            "known_topics": {
                "Deep Learning": {
                    "best_quality_score": 90,
                    "last_covered_at": (datetime.now(UTC) - timedelta(days=60)).isoformat(),
                }
            }
        }
        assert agent._derive_skip_topics(prior) == []

    def test_skip_topics_excludes_low_quality(self, agent):
        prior = {
            "known_topics": {
                "Deep Learning": {
                    "best_quality_score": 50,
                    "last_covered_at": (datetime.now(UTC) - timedelta(days=5)).isoformat(),
                }
            }
        }
        assert agent._derive_skip_topics(prior) == []

    def test_skip_topics_handles_missing_last_covered(self, agent):
        prior = {"known_topics": {"Deep Learning": {"best_quality_score": 90}}}
        assert agent._derive_skip_topics(prior) == []

    def test_skip_topics_empty_when_no_prior(self, agent):
        assert agent._derive_skip_topics({}) == []

    # ------------------------------------------------------------------
    # _parse_plan
    # ------------------------------------------------------------------

    def test_parse_plan_valid_json(self, agent):
        raw = '{"strategies": [], "focus_areas": [], "skip_topics": ["X"], "source_weights": {}, "rationale": "r"}'
        plan = agent._parse_plan(raw, skip_topics=[])
        assert plan["skip_topics"] == ["X"]

    def test_parse_plan_fills_missing_skip_topics(self, agent):
        raw = '{"strategies": [], "focus_areas": [], "skip_topics": [], "source_weights": {}, "rationale": "r"}'
        plan = agent._parse_plan(raw, skip_topics=["Fallback Topic"])
        assert plan["skip_topics"] == ["Fallback Topic"]

    def test_parse_plan_invalid_json_falls_back_to_default(self, agent):
        plan = agent._parse_plan("not json at all", skip_topics=["X"])
        assert plan["strategies"] == [
            {"type": "balanced", "description": "Cover new topics and refresh stale ones."}
        ]
        assert plan["skip_topics"] == ["X"]

    def test_parse_plan_failure_sets_last_parse_failed_flag(self, agent):
        """Previously silent: a bad LLM response fell back to the default
        plan with no log line and nothing recording that it happened.
        """
        assert agent._last_parse_failed is False
        agent._parse_plan("not json at all", skip_topics=["X"])
        assert agent._last_parse_failed is True

    @pytest.mark.asyncio
    async def test_execute_surfaces_parse_failure_count(self, agent, base_context, mock_llm):
        mock_llm.ainvoke.return_value = MagicMock(content="not valid json")
        output = await agent.execute(base_context)
        assert output.data["llm_parse_failures"] == 1

    @pytest.mark.asyncio
    async def test_execute_reports_zero_parse_failures_on_success(
        self, agent, base_context, mock_llm
    ):
        mock_llm.ainvoke.return_value = MagicMock(
            content='{"strategies": [], "focus_areas": [], "skip_topics": [], "source_weights": {}, "rationale": "r"}'
        )
        output = await agent.execute(base_context)
        assert output.data["llm_parse_failures"] == 0

    # ------------------------------------------------------------------
    # execute — integration
    # ------------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_execute_success_returns_parsed_plan(self, agent, base_context, mock_llm):
        mock_llm.ainvoke.return_value = MagicMock(
            content='{"strategies": [{"type": "new_topics", "description": "x"}], '
            '"focus_areas": ["NLP"], "skip_topics": [], "source_weights": {"tavily": 0.5}, "rationale": "r"}'
        )
        output = await agent.execute(base_context)
        assert output.status == AgentStatus.SUCCESS
        assert output.agent_name == "planner"
        assert output.data["focus_areas"] == ["NLP"]

    @pytest.mark.asyncio
    async def test_execute_falls_back_to_default_plan_on_llm_error(
        self, agent, base_context, mock_llm
    ):
        mock_llm.ainvoke.side_effect = Exception("API down")
        output = await agent.execute(base_context)
        assert output.status == AgentStatus.SUCCESS
        assert output.data["rationale"] == "Default balanced strategy."

    @pytest.mark.asyncio
    async def test_execute_uses_prior_knowledge_to_skip_topics(self, agent, base_context, mock_llm):
        ctx = AgentContext(
            run_id=base_context.run_id,
            repo_url=base_context.repo_url,
            target_branch=base_context.target_branch,
            payload={},
            prior_knowledge={
                "known_topics": {
                    "Deep Learning": {
                        "best_quality_score": 95,
                        "last_covered_at": (datetime.now(UTC) - timedelta(days=2)).isoformat(),
                    }
                },
                "source_quality": {},
            },
        )
        mock_llm.ainvoke.side_effect = Exception("force default plan path")
        output = await agent.execute(ctx)
        assert output.data["skip_topics"] == ["Deep Learning"]


def test_a_merged_lesson_that_only_just_passed_reaches_the_prompt() -> None:
    """AC-23 (FR-15): 4 of 5 on every score is stored as 80, below the skip limit."""
    now = datetime.now(UTC)
    known = {
        "Hybrid Retrieval": {"best_quality_score": 80.0, "last_covered_at": now},
        "Unreviewed Merge": {"best_quality_score": 0.0, "last_covered_at": now.isoformat()},
        "Old Topic": {"best_quality_score": 100.0, "last_covered_at": now - timedelta(days=60)},
    }
    planner = PlannerAgent.__new__(PlannerAgent)
    summary = planner._summarise_prior({"known_topics": known}, [])
    assert "Hybrid Retrieval (80)" in summary
    assert "Unreviewed Merge (0)" in summary
    assert "Old Topic" not in summary


def test_recently_covered_topics_are_newest_first_and_bounded() -> None:
    """AC-23 (FR-15): many merges must not grow the prompt without limit."""
    now = datetime.now(UTC)
    known = {
        f"Topic {n:02d}": {"best_quality_score": 90, "last_covered_at": now - timedelta(hours=n)}
        for n in range(30)
    }
    planner = PlannerAgent.__new__(PlannerAgent)
    summary = planner._summarise_prior({"known_topics": known}, [])
    assert summary.index("Topic 00") < summary.index("Topic 19")
    assert "Topic 20" not in summary

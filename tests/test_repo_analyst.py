"""Unit tests for RepoAnalystAgent."""

from __future__ import annotations

from datetime import UTC
from unittest.mock import MagicMock, patch

import pytest

from reposentinel.agents.repo_analyst import RepoAnalystAgent
from reposentinel.schemas.core import AgentContext, AgentStatus, Priority


@pytest.fixture()
def agent(settings, mock_github_client, mock_llm):
    with patch("reposentinel.services.llm_factory.ChatGoogleGenerativeAI", return_value=mock_llm):
        a = RepoAnalystAgent(github_client=mock_github_client, settings=settings)
        a._llm = mock_llm
        return a


class TestRepoAnalystAgent:
    # ------------------------------------------------------------------
    # name / schema
    # ------------------------------------------------------------------

    def test_name(self, agent):
        assert agent.name == "repo_analyst"

    def test_get_schema(self, agent):
        from reposentinel.schemas.core import RepoAnalystOutput
        assert agent.get_schema() is RepoAnalystOutput

    # ------------------------------------------------------------------
    # validate_input
    # ------------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_validate_input_valid(self, agent, base_context):
        assert await agent.validate_input(base_context) is True

    @pytest.mark.asyncio
    async def test_validate_input_missing_url(self, agent):
        ctx = AgentContext(run_id="x", repo_url=None, target_branch="main")
        assert await agent.validate_input(ctx) is False

    # ------------------------------------------------------------------
    # _build_inventory
    # ------------------------------------------------------------------

    def test_build_inventory_filters_trees(self, agent, mock_github_client):
        tree = [
            {"path": "README.md", "type": "blob", "size": 1000, "sha": "a"},
            {"path": "docs/", "type": "tree", "size": 0, "sha": "b"},
        ]
        inventory = agent._build_inventory(tree, "main")
        assert len(inventory) == 1
        assert inventory[0].path == "README.md"

    def test_build_inventory_file_types(self, agent, mock_github_client):
        tree = [
            {"path": "notebook.ipynb", "type": "blob", "size": 500, "sha": "a"},
            {"path": "script.py", "type": "blob", "size": 200, "sha": "b"},
        ]
        mock_github_client.get_file_content.return_value = None
        inventory = agent._build_inventory(tree, "main")
        types = {i.path: i.file_type for i in inventory}
        assert types["notebook.ipynb"] == "notebook"
        assert types["script.py"] == "python"

    # ------------------------------------------------------------------
    # _infer_topics
    # ------------------------------------------------------------------

    def test_infer_topics_known_topic(self, agent):
        topics = agent._infer_topics("docs/machine_learning/svm.md")
        assert any("Machine Learning" in t for t in topics)

    def test_infer_topics_no_match(self, agent):
        topics = agent._infer_topics("random/unknown/file.txt")
        assert topics == []

    # ------------------------------------------------------------------
    # _score_freshness
    # ------------------------------------------------------------------

    def test_freshness_recent_file(self, agent, mock_github_client):
        from datetime import datetime, timedelta

        from reposentinel.schemas.core import ContentItem
        mock_github_client.get_file_last_modified.return_value = (
            datetime.now(UTC) - timedelta(days=5)
        ).isoformat()
        inventory = [ContentItem(path="README.md", file_type="markdown", word_count=100)]
        entries = agent._score_freshness(inventory, "main")
        assert entries[0].freshness_score > 0.9

    def test_freshness_old_file(self, agent, mock_github_client):
        from datetime import datetime, timedelta

        from reposentinel.schemas.core import ContentItem
        mock_github_client.get_file_last_modified.return_value = (
            datetime.now(UTC) - timedelta(days=400)
        ).isoformat()
        inventory = [ContentItem(path="old.md", file_type="markdown", word_count=50)]
        entries = agent._score_freshness(inventory, "main")
        assert entries[0].freshness_score == 0.0

    # ------------------------------------------------------------------
    # _identify_gaps — LLM-based
    # ------------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_identify_gaps_returns_gap_items(self, agent, mock_llm):
        mock_llm.ainvoke.return_value = MagicMock(
            content='[{"topic": "Reinforcement Learning", "priority": "P2", "reason": "Not covered", "suggested_actions": ["add_topic"]}]'
        )
        from reposentinel.schemas.core import ContentItem
        inventory = [ContentItem(path="README.md", file_type="markdown", topics=[])]
        gaps = await agent._identify_gaps(inventory)
        assert len(gaps) == 1
        assert gaps[0].topic == "Reinforcement Learning"
        assert gaps[0].priority == Priority.P2

    @pytest.mark.asyncio
    async def test_identify_gaps_binds_json_mode_via_generation_config(self, agent, mock_llm):
        """Regression test for the silently-ignored-bind-kwargs bug.

        langchain-google-genai only honors `response_mime_type` /
        `max_output_tokens` overrides passed at call time when they're
        nested inside a `generation_config` dict — top-level `.bind(...)`
        kwargs for those two params are not read by `_prepare_params`
        (`max_output_tokens` in particular was silently dropped, capping
        gap-analysis output at the default 4096 tokens and truncating the
        JSON mid-object). If this ever regresses back to top-level kwargs,
        gap analysis quietly loses its raised token budget again.
        """
        mock_llm.ainvoke.return_value = MagicMock(content="[]")
        from reposentinel.schemas.core import ContentItem
        inventory = [ContentItem(path="README.md", file_type="markdown", topics=[])]

        await agent._identify_gaps(inventory)

        mock_llm.bind.assert_called_once_with(
            generation_config={
                "response_mime_type": "application/json",
                "max_output_tokens": 8192,
            }
        )

    @pytest.mark.asyncio
    async def test_identify_gaps_handles_llm_error(self, agent, mock_llm):
        mock_llm.ainvoke.side_effect = Exception("API error")
        from reposentinel.schemas.core import ContentItem
        inventory = [ContentItem(path="README.md", file_type="markdown", topics=[])]
        gaps = await agent._identify_gaps(inventory)
        assert gaps == []

    @pytest.mark.asyncio
    async def test_identify_gaps_llm_error_sets_last_parse_failed_flag(self, agent, mock_llm):
        mock_llm.ainvoke.side_effect = Exception("API error")
        from reposentinel.schemas.core import ContentItem
        inventory = [ContentItem(path="README.md", file_type="markdown", topics=[])]
        assert agent._last_parse_failed is False
        await agent._identify_gaps(inventory)
        assert agent._last_parse_failed is True

    @pytest.mark.asyncio
    async def test_identify_gaps_bad_json_sets_last_parse_failed_flag(self, agent, mock_llm):
        mock_llm.ainvoke.return_value = MagicMock(content="not a json array at all")
        from reposentinel.schemas.core import ContentItem
        inventory = [ContentItem(path="README.md", file_type="markdown", topics=[])]
        assert agent._last_parse_failed is False
        await agent._identify_gaps(inventory)
        assert agent._last_parse_failed is True

    # ------------------------------------------------------------------
    # _generate_improvement_plan
    # ------------------------------------------------------------------

    def test_improvement_plan_ordering(self, agent):
        from reposentinel.schemas.core import GapItem
        gaps = [
            GapItem(topic="B", priority=Priority.P2, reason="r"),
            GapItem(topic="A", priority=Priority.P0, reason="r"),
            GapItem(topic="C", priority=Priority.P3, reason="r"),
        ]
        # No existing inventory to match folders against -> every gap falls
        # back to a fresh docs/<slug>/README.md path, which is fine for
        # testing priority ordering in isolation.
        plan = agent._generate_improvement_plan(gaps, inventory=[])
        assert plan[0].topic == "A"  # P0 first

    # ------------------------------------------------------------------
    # execute — integration
    # ------------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_execute_success(self, agent, base_context, mock_llm):
        mock_llm.ainvoke.return_value = MagicMock(
            content='[{"topic": "Reinforcement Learning", "priority": "P1", "reason": "Gap", "suggested_actions": ["add_topic"]}]'
        )
        output = await agent.execute(base_context)
        assert output.status == AgentStatus.SUCCESS
        assert output.agent_name == "repo_analyst"
        assert "gap_analysis" in output.data
        assert "improvement_plan" in output.data

    @pytest.mark.asyncio
    async def test_execute_reports_real_token_usage(self, agent, base_context, mock_llm):
        """AgentOutput.total_tokens was always 0 before the field existed on
        the schema -- this locks in that execute() now surfaces whatever
        the LLM call actually reported, not a hardcoded zero.
        """
        mock_llm.ainvoke.return_value = MagicMock(
            content='[{"topic": "Reinforcement Learning", "priority": "P1", "reason": "Gap", "suggested_actions": ["add_topic"]}]',
            usage_metadata={"input_tokens": 500, "output_tokens": 200, "total_tokens": 700},
        )
        output = await agent.execute(base_context)
        assert output.total_tokens == 700
        assert output.prompt_tokens == 500
        assert output.completion_tokens == 200

    @pytest.mark.asyncio
    async def test_execute_surfaces_gap_parse_failure_count(self, agent, base_context, mock_llm):
        mock_llm.ainvoke.return_value = MagicMock(content="not valid json")
        output = await agent.execute(base_context)
        assert output.data["llm_parse_failures"] == 1

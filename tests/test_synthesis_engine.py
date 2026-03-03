"""Unit tests for SynthesisEngineAgent."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from reposentinel.agents.synthesis_engine import SynthesisEngineAgent
from reposentinel.schemas.core import AgentContext, AgentStatus, DiscoveredItem


@pytest.fixture()
def agent(settings, mock_llm):
    with patch("reposentinel.agents.synthesis_engine.ChatGoogleGenerativeAI", return_value=mock_llm):
        a = SynthesisEngineAgent(settings=settings)
        a._llm = mock_llm
        return a


@pytest.fixture()
def context_with_content(base_context, sample_improvement_plan, sample_discovered_content):
    return AgentContext(
        run_id=base_context.run_id,
        repo_url=base_context.repo_url,
        target_branch=base_context.target_branch,
        payload={
            "improvement_plan": sample_improvement_plan,
            "discovered_content": sample_discovered_content,
            "content_inventory": [],
        },
    )


class TestSynthesisEngineAgent:
    def test_name(self, agent):
        assert agent.name == "synthesis_engine"

    def test_get_schema(self, agent):
        from reposentinel.schemas.core import SynthesisEngineOutput
        assert agent.get_schema() is SynthesisEngineOutput

    @pytest.mark.asyncio
    async def test_validate_input_valid(self, agent, context_with_content):
        assert await agent.validate_input(context_with_content) is True

    @pytest.mark.asyncio
    async def test_validate_input_no_content(self, agent, base_context):
        assert await agent.validate_input(base_context) is False

    def test_fallback_content_structure(self, agent):
        items = [
            DiscoveredItem(
                title="Deep Learning Guide",
                url="https://example.com/dl",
                source="tavily",
                gap_topic="Deep Learning",
                summary="A guide to deep learning.",
            )
        ]
        content = agent._fallback_content("Deep Learning", items)
        assert "# Deep Learning" in content
        assert "https://example.com/dl" in content

    @pytest.mark.asyncio
    async def test_synthesize_section_uses_llm(self, agent, mock_llm):
        mock_llm.ainvoke.return_value = MagicMock(
            content="# Deep Learning\n\nGenerated content here.\n"
        )
        items = [
            DiscoveredItem(
                title="Guide",
                url="https://example.com",
                source="tavily",
                gap_topic="Deep Learning",
                summary="Summary.",
            )
        ]
        content, citations = await agent._synthesize_section("Deep Learning", items, "create")
        assert "# Deep Learning" in content
        assert len(citations) == 1
        assert citations[0].url == "https://example.com"

    @pytest.mark.asyncio
    async def test_synthesize_section_falls_back_on_llm_error(self, agent, mock_llm):
        mock_llm.ainvoke.side_effect = Exception("API error")
        items = [
            DiscoveredItem(
                title="Guide",
                url="https://example.com",
                source="tavily",
                gap_topic="Deep Learning",
                summary="Summary.",
            )
        ]
        content, citations = await agent._synthesize_section("Deep Learning", items, "create")
        # Fallback content should still be valid markdown
        assert "# Deep Learning" in content
        assert len(citations) == 1

    @pytest.mark.asyncio
    async def test_execute_success(self, agent, context_with_content, mock_llm):
        mock_llm.ainvoke.return_value = MagicMock(
            content="# Deep Learning\n\nThis section covers deep learning resources.\n"
        )
        output = await agent.execute(context_with_content)
        assert output.status == AgentStatus.SUCCESS
        assert "generated_files" in output.data
        assert "change_manifest" in output.data
        assert "citations" in output.data

    @pytest.mark.asyncio
    async def test_execute_empty_content_skipped(self, agent):
        """If discovered content is empty, no files should be generated."""
        ctx = AgentContext(
            run_id="test",
            repo_url="https://github.com/x/y",
            target_branch="main",
            payload={
                "improvement_plan": [],
                "discovered_content": [],
                "content_inventory": [],
            },
        )
        output = await agent.execute(ctx)
        assert output.status == AgentStatus.SUCCESS
        assert output.data["generated_files"] == {}

    @pytest.mark.asyncio
    async def test_citations_contain_all_sources(self, agent, mock_llm):
        mock_llm.ainvoke.return_value = MagicMock(content="# Topic\n\nContent.")
        items = [
            DiscoveredItem(title="A", url="https://a.com", source="tavily", gap_topic="DL", summary="s"),
            DiscoveredItem(title="B", url="https://b.com", source="arxiv", gap_topic="DL", summary="s"),
        ]
        _, citations = await agent._synthesize_section("DL", items, "create")
        urls = [c.url for c in citations]
        assert "https://a.com" in urls
        assert "https://b.com" in urls
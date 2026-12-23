"""Unit tests for SynthesisEngineAgent."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from reposentinel.agents.synthesis_engine import SynthesisEngineAgent
from reposentinel.schemas.core import AgentContext, AgentStatus, DiscoveredItem


@pytest.fixture()
def agent(settings, mock_llm, mock_github_client):
    with patch("reposentinel.services.llm_factory.ChatGoogleGenerativeAI", return_value=mock_llm):
        a = SynthesisEngineAgent(settings=settings, github_client=mock_github_client)
        a._llm = mock_llm
        a._high_token_llm = mock_llm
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
            DiscoveredItem(
                title="A", url="https://a.com", source="tavily", gap_topic="DL", summary="s"
            ),
            DiscoveredItem(
                title="B", url="https://b.com", source="arxiv", gap_topic="DL", summary="s"
            ),
        ]
        _, citations = await agent._synthesize_section("DL", items, "create")
        urls = [c.url for c in citations]
        assert "https://a.com" in urls
        assert "https://b.com" in urls

    @pytest.mark.asyncio
    async def test_synthesize_section_update_uses_existing_content(self, agent, mock_llm):
        """When existing_content is provided, the update system prompt is used."""
        mock_llm.ainvoke.return_value = MagicMock(content="# Updated\n\nMerged content.")
        items = [
            DiscoveredItem(
                title="New Resource",
                url="https://new.com",
                source="tavily",
                gap_topic="DL",
                summary="New summary.",
            )
        ]
        existing = "# Deep Learning\n\nOld content.\n"
        content, citations = await agent._synthesize_section(
            "Deep Learning", items, "update", existing_content=existing
        )
        assert mock_llm.ainvoke.called
        call_args = mock_llm.ainvoke.call_args[0][0]
        human_msg = call_args[1].content
        assert "EXISTING CONTENT" in human_msg
        assert len(citations) == 1

    @pytest.mark.asyncio
    async def test_execute_reads_existing_file_for_update(
        self, agent, mock_llm, mock_github_client
    ):
        """execute() fetches existing file content for files already in the inventory."""
        mock_llm.ainvoke.return_value = MagicMock(content="# Updated\n\nMerged.\n")
        existing_path = "docs/deep_learning/README.md"
        mock_github_client.get_file_content.return_value = "# Deep Learning\n\nOld content.\n"

        ctx = AgentContext(
            run_id="test-update",
            repo_url="https://github.com/x/y",
            target_branch="main",
            payload={
                "improvement_plan": [
                    {
                        "action": "update",
                        "target_path": existing_path,
                        "topic": "Deep Learning",
                        "priority": "P1",
                        "estimated_effort": "medium",
                    },
                ],
                "discovered_content": [
                    {
                        "title": "Guide",
                        "url": "https://example.com/dl",
                        "source": "tavily",
                        "summary": "A guide.",
                        "relevance_score": 0.9,
                        "gap_topic": "Deep Learning",
                    },
                ],
                "content_inventory": [
                    {
                        "path": existing_path,
                        "file_type": "markdown",
                        "word_count": 50,
                        "topics": ["Deep Learning"],
                    },
                ],
            },
        )
        output = await agent.execute(ctx)
        assert output.status == AgentStatus.SUCCESS
        assert existing_path in output.data["generated_files"]
        manifest = output.data["change_manifest"]
        assert any(e["action"] == "update" for e in manifest)

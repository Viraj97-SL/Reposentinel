"""Unit tests for ContentScoutAgent."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from reposentinel.agents.content_scout import ContentScoutAgent
from reposentinel.schemas.core import AgentContext, AgentStatus, DiscoveredItem


@pytest.fixture()
def agent(settings, mock_github_client, mock_llm):
    with patch("reposentinel.services.llm_factory.ChatGoogleGenerativeAI", return_value=mock_llm):
        a = ContentScoutAgent(settings=settings, github_client=mock_github_client)
        a._llm = mock_llm
        return a


@pytest.fixture()
def context_with_plan(base_context, sample_improvement_plan):
    return AgentContext(
        run_id=base_context.run_id,
        repo_url=base_context.repo_url,
        target_branch=base_context.target_branch,
        payload={"improvement_plan": sample_improvement_plan},
    )


class TestContentScoutAgent:
    def test_name(self, agent):
        assert agent.name == "content_scout"

    def test_get_schema(self, agent):
        from reposentinel.schemas.core import ContentScoutOutput

        assert agent.get_schema() is ContentScoutOutput

    @pytest.mark.asyncio
    async def test_validate_input_valid(self, agent, context_with_plan):
        assert await agent.validate_input(context_with_plan) is True

    @pytest.mark.asyncio
    async def test_validate_input_empty_plan(self, agent, base_context):
        assert await agent.validate_input(base_context) is False

    def test_build_queries_returns_multiple(self, agent, sample_improvement_plan):
        from reposentinel.schemas.core import ImprovementAction

        item = ImprovementAction(**sample_improvement_plan[0])
        queries = agent._build_queries(item)
        assert len(queries) >= 2
        assert all(isinstance(q, str) for q in queries)

    def test_deduplicate_removes_url_duplicates(self, agent):
        items = [
            DiscoveredItem(title="A", url="https://example.com/1", source="tavily", gap_topic="X"),
            DiscoveredItem(title="B", url="https://example.com/1", source="arxiv", gap_topic="X"),
            DiscoveredItem(title="C", url="https://example.com/2", source="arxiv", gap_topic="X"),
        ]
        unique = agent._deduplicate(items)
        assert len(unique) == 2
        urls = [i.url for i in unique]
        assert urls.count("https://example.com/1") == 1

    def test_deduplicate_drops_items_with_no_url(self, agent):
        items = [
            DiscoveredItem(title="A", url="", source="tavily", gap_topic="X"),
            DiscoveredItem(title="B", url="", source="arxiv", gap_topic="X"),
        ]
        # _deduplicate requires a truthy URL (`if item.url and ...`) — an item
        # with no link to the actual resource is useless to surface, so both
        # are dropped rather than one being kept as a "unique" empty-url item.
        unique = agent._deduplicate(items)
        assert len(unique) == 0

    @pytest.mark.asyncio
    async def test_score_relevance_assigns_scores(self, agent, mock_llm):
        mock_llm.ainvoke.return_value = MagicMock(content="[0.9, 0.6]")
        items = [
            DiscoveredItem(title="A", url="https://a.com", source="tavily", gap_topic="DL"),
            DiscoveredItem(title="B", url="https://b.com", source="arxiv", gap_topic="DL"),
        ]
        scored = await agent._score_relevance(items)
        assert scored[0].relevance_score == 0.9
        assert scored[1].relevance_score == 0.6

    @pytest.mark.asyncio
    async def test_score_relevance_fallback_on_error(self, agent, mock_llm):
        mock_llm.ainvoke.side_effect = Exception("API error")
        items = [
            DiscoveredItem(title="A", url="https://a.com", source="tavily", gap_topic="DL"),
        ]
        scored = await agent._score_relevance(items)
        assert scored[0].relevance_score == 0.5  # fallback default

    @pytest.mark.asyncio
    async def test_score_relevance_error_increments_parse_failure_counter(self, agent, mock_llm):
        mock_llm.ainvoke.side_effect = Exception("API error")
        items = [DiscoveredItem(title="A", url="https://a.com", source="tavily", gap_topic="DL")]
        assert agent._last_parse_failures == 0
        await agent._score_relevance(items)
        assert agent._last_parse_failures == 1

    @pytest.mark.asyncio
    async def test_score_relevance_no_array_in_response_increments_counter(self, agent, mock_llm):
        """Previously silent: no regex match on the response fell straight
        to the 0.5 fallback with no log line and no counter at all.
        """
        mock_llm.ainvoke.return_value = MagicMock(
            content="I cannot provide scores for this content."
        )
        items = [DiscoveredItem(title="A", url="https://a.com", source="tavily", gap_topic="DL")]
        assert agent._last_parse_failures == 0
        scored = await agent._score_relevance(items)
        assert scored[0].relevance_score == 0.5
        assert agent._last_parse_failures == 1

    @pytest.mark.asyncio
    async def test_score_relevance_sums_usage_across_batches(self, agent, mock_llm):
        """_score_relevance batches items 10 at a time, calling ainvoke once
        per batch -- token usage must be summed across every batch, not
        overwritten by the last one. This is exactly the kind of
        loop-accumulation bug that's easy to get backwards.
        """
        mock_llm.ainvoke.return_value = MagicMock(
            content="[0.9]",
            usage_metadata={"input_tokens": 100, "output_tokens": 10, "total_tokens": 110},
        )
        items = [
            DiscoveredItem(
                title=f"item{i}", url=f"https://a.com/{i}", source="tavily", gap_topic="DL"
            )
            for i in range(12)  # batch_size=10 -> forces 2 batches (10 + 2)
        ]
        await agent._score_relevance(items)
        assert agent._last_usage.total_tokens == 220  # 110 * 2 batches
        assert agent._last_usage.prompt_tokens == 200

    def test_compute_stats(self, agent):
        raw = [
            DiscoveredItem(title="A", url="https://a.com", source="tavily", gap_topic="X"),
            DiscoveredItem(title="B", url="https://b.com", source="arxiv", gap_topic="X"),
        ]
        filtered = [
            DiscoveredItem(
                title="A", url="https://a.com", source="tavily", gap_topic="X", relevance_score=0.8
            ),
        ]
        stats = agent._compute_stats(raw, filtered)
        by_source = {s.source: s for s in stats}
        assert by_source["tavily"].total_found == 1
        assert by_source["tavily"].after_filter == 1
        assert by_source["tavily"].avg_relevance == 0.8
        assert by_source["arxiv"].total_found == 1
        assert by_source["arxiv"].after_filter == 0

    @pytest.mark.asyncio
    async def test_search_arxiv_returns_items(self, agent):
        """Integration smoke test: mock httpx to avoid real network calls."""
        xml_response = """<?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry>
            <id>https://arxiv.org/abs/2501.00001</id>
            <title>Test Paper</title>
            <summary>A test paper summary.</summary>
            <published>2025-01-01T00:00:00Z</published>
          </entry>
        </feed>"""

        mock_resp = MagicMock()
        mock_resp.text = xml_response
        mock_resp.raise_for_status = MagicMock()

        with patch("httpx.AsyncClient") as mock_client_cls:
            mock_client = AsyncMock()
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client.get = AsyncMock(return_value=mock_resp)
            mock_client_cls.return_value = mock_client

            items = await agent._search_arxiv("deep learning", "Deep Learning")

        assert len(items) == 1
        assert items[0].source == "arxiv"
        assert items[0].title == "Test Paper"

    @pytest.mark.asyncio
    async def test_execute_success(self, agent, context_with_plan, mock_llm):
        """End-to-end execute with all external calls mocked."""
        mock_llm.ainvoke.return_value = MagicMock(content="[0.9, 0.8, 0.7]")

        with (
            patch.object(agent, "_search_tavily", AsyncMock(return_value=[])),
            patch.object(
                agent,
                "_search_arxiv",
                AsyncMock(
                    return_value=[
                        DiscoveredItem(
                            title="DL Paper",
                            url="https://arxiv.org/abs/test",
                            source="arxiv",
                            gap_topic="Deep Learning",
                            relevance_score=0.9,
                        )
                    ]
                ),
            ),
            patch.object(agent, "_search_youtube", AsyncMock(return_value=[])),
            patch.object(agent, "_search_github", AsyncMock(return_value=[])),
        ):
            output = await agent.execute(context_with_plan)

        assert output.status == AgentStatus.SUCCESS
        assert "discovered_content" in output.data
        assert "source_statistics" in output.data

    # ------------------------------------------------------------------
    # YouTube circuit breaker — race condition regression
    # ------------------------------------------------------------------
    #
    # Production logs showed dozens of duplicate 403s per run, all in a tight
    # burst, well after `_youtube_quota_exhausted` should have tripped. The
    # cause: `_search_youtube` only checked the flag once, *before* queuing
    # on `_sem_youtube`. Under `asyncio.gather()` across every topic/query,
    # every task passes that check before the first response even comes
    # back, so they all still queue on the semaphore and fire off a doomed
    # request once their turn comes — burning YouTube quota for nothing and
    # flooding the logs. The fix re-checks the flag immediately after
    # acquiring the semaphore, so once the breaker trips, every task still
    # waiting bails out without making a request.

    @pytest.mark.asyncio
    async def test_youtube_breaker_stops_queued_calls_after_first_403(self, agent):
        forbidden_resp = MagicMock()
        forbidden_resp.status_code = 403
        forbidden_resp.json.return_value = {
            "error": {"errors": [{"reason": "accessNotConfigured"}]}
        }

        call_count = 0

        async def fake_get(url):
            nonlocal call_count
            call_count += 1
            return forbidden_resp

        with patch("httpx.AsyncClient") as mock_client_cls:
            mock_client = AsyncMock()
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client.get = AsyncMock(side_effect=fake_get)
            mock_client_cls.return_value = mock_client

            # Simulate the real fan-out: many queries dispatched together via
            # asyncio.gather, exactly like _search_for_item does across every
            # gap topic's 3 query variants.
            results = await asyncio.gather(
                *[agent._search_youtube(f"query {i}", "Deep Learning") for i in range(12)]
            )

        assert all(r == [] for r in results)
        # _sem_youtube caps real concurrency at 2, so at most 2 requests can
        # already be in flight when the first 403 trips the breaker. Every
        # other queued task must bail out on the post-semaphore re-check
        # instead of also hitting the network.
        assert call_count <= 2, (
            f"expected the breaker to stop queued calls once tripped, "
            f"but {call_count} requests were made for 12 queued tasks"
        )
        assert agent._youtube_quota_exhausted is True

    @pytest.mark.asyncio
    async def test_youtube_breaker_short_circuits_when_already_tripped(self, agent):
        agent._youtube_quota_exhausted = True
        with patch("httpx.AsyncClient") as mock_client_cls:
            items = await agent._search_youtube("anything", "Deep Learning")
            mock_client_cls.assert_not_called()
        assert items == []

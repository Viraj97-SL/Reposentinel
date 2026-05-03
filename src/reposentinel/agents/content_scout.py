"""Content Scout Agent — multi-source discovery of learning resources."""

from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List, Optional, Type
from urllib.parse import quote_plus

import httpx
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_openai import ChatOpenAI
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel

from reposentinel.agents.base import BaseAgent
from reposentinel.config.settings import Settings
from reposentinel.schemas.core import (
    AgentContext,
    AgentOutput,
    AgentStatus,
    ContentScoutOutput,
    DiscoveredItem,
    ImprovementAction,
    SourceStatistics,
)
from reposentinel.services.github_client import GitHubClient
from reposentinel.services.memory_store import MemoryStore
from reposentinel.utils.logging import get_logger

log = get_logger(__name__)

# Domains that block bots with 403 or are paywalled — skip them entirely so
# they never appear as discovered content or fail QA link checks.
_BLOCKED_DOMAINS = {
    "udemy.com",
    "datacamp.com",
    "coursera.org",
    "edx.org",
    "pluralsight.com",
    "linkedin.com",
    "udacity.com",
    "skillshare.com",
    "codecademy.com",
    "oreilly.com",
    "manning.com",
    "packtpub.com",
    "machinelearningmastery.com",
    "medium.com",
    "towardsdatascience.com",
    "researchgate.net",
    "aaai.org",
    "opencv.org",
}


def _is_blocked(url: str) -> bool:
    """Return True if the URL's domain is in the blocklist."""
    try:
        from urllib.parse import urlparse
        host = urlparse(url).netloc.lower().lstrip("www.")
        return any(host == d or host.endswith("." + d) for d in _BLOCKED_DOMAINS)
    except Exception:
        return False


class ContentScoutAgent(BaseAgent):
    """Searches web, arXiv, YouTube, and GitHub for content matching the improvement plan."""

    def __init__(
        self,
        settings: Settings,
        github_client: GitHubClient,
        memory_store: Optional[MemoryStore] = None,
        state_store: Optional[Any] = None,
    ) -> None:
        self._s = settings
        self._gh = github_client
        self._memory = memory_store
        self._state_store = state_store
        self._ml_scorer: Optional[Any] = None
        self._llm = self._build_llm()
        self._search_log: List[Dict[str, Any]] = []
        # Per-run source allocation (slots), updated from memory at execute() time
        self._source_slots: Dict[str, int] = {}

    def set_ml_scorer(self, ml_scorer: Any) -> None:
        self._ml_scorer = ml_scorer

    # ------------------------------------------------------------------
    # BaseAgent interface
    # ------------------------------------------------------------------

    @property
    def name(self) -> str:
        return "content_scout"

    def get_schema(self) -> Type[BaseModel]:
        return ContentScoutOutput

    async def validate_input(self, context: AgentContext) -> bool:
        return bool(context.payload.get("improvement_plan"))

    def _compute_source_slots(self, quality: Dict[str, float]) -> Dict[str, int]:
        """Allocate search result slots proportionally to historical relevance."""
        base = self._s.max_results_per_source
        sources = ["tavily", "arxiv", "youtube", "github"]
        if not quality:
            return {s: base for s in sources}
        total_q = sum(quality.get(s, 0.5) for s in sources) or 1.0
        slots = {}
        for s in sources:
            q = quality.get(s, 0.5)
            slots[s] = max(1, round(base * 4 * q / total_q))
        return slots

    async def execute(self, context: AgentContext) -> AgentOutput:
        log.info("content_scout.started", run_id=context.run_id)
        t0 = time.monotonic()
        self._search_log = []

        # Load source quality history from memory for adaptive allocation
        if self._memory and self._s.memory_enabled:
            source_quality = self._memory.get_source_quality()
            self._source_slots = self._compute_source_slots(source_quality)
            log.info("content_scout.source_slots", slots=self._source_slots)
        else:
            self._source_slots = {}

        plan: List[Dict] = context.payload.get("improvement_plan", [])
        top_items = [ImprovementAction(**p) for p in plan[: self._s.max_results_per_source * 2]]

        tasks = [self._search_for_item(item) for item in top_items]
        results_per_item = await asyncio.gather(*tasks, return_exceptions=True)

        all_items: List[DiscoveredItem] = []
        for batch in results_per_item:
            if isinstance(batch, list):
                all_items.extend(batch)

        unique_items = self._deduplicate(all_items)
        scored_items = await self._score_relevance(unique_items)
        filtered = [i for i in scored_items if i.relevance_score >= self._s.relevance_threshold]

        stats = self._compute_stats(all_items, filtered)
        elapsed_ms = int((time.monotonic() - t0) * 1000)

        log.info(
            "content_scout.completed",
            run_id=context.run_id,
            raw=len(all_items),
            filtered=len(filtered),
            ms=elapsed_ms,
        )

        output = ContentScoutOutput(
            discovered_content=filtered,
            source_statistics=stats,
            search_log=self._search_log,
        )
        return AgentOutput(
            run_id=context.run_id,
            agent_name=self.name,
            status=AgentStatus.SUCCESS,
            data=output.model_dump(),
            execution_time_ms=elapsed_ms,
        )

    # ------------------------------------------------------------------
    # Per-item search
    # ------------------------------------------------------------------

    async def _search_for_item(self, item: ImprovementAction) -> List[DiscoveredItem]:
        queries = self._build_queries(item)
        tasks = []

        for query in queries:
            tasks.append(self._search_tavily(query, item.topic))
            tasks.append(self._search_arxiv(query, item.topic))
            if self._s.youtube_api_key:
                tasks.append(self._search_youtube(query, item.topic))
            tasks.append(self._search_github(query, item.topic))

        results_nested = await asyncio.gather(*tasks, return_exceptions=True)
        merged: List[DiscoveredItem] = []
        for batch in results_nested:
            if isinstance(batch, list):
                merged.extend(batch)
        return merged

    def _build_queries(self, item: ImprovementAction) -> List[str]:
        """Generate 2–3 targeted search queries per gap item."""
        topic = item.topic
        return [
            f"{topic} tutorial beginner intermediate 2024 2025",
            f"{topic} course practical guide data science machine learning",
            f"{topic} research paper implementation Python",
        ]

    # ------------------------------------------------------------------
    # Source implementations
    # ------------------------------------------------------------------

    def _slots(self, source: str) -> int:
        return self._source_slots.get(source, self._s.max_results_per_source)

    async def _search_tavily(self, query: str, topic: str) -> List[DiscoveredItem]:
        if not self._s.tavily_api_key:
            return []
        try:
            from tavily import TavilyClient  # type: ignore

            client = TavilyClient(api_key=self._s.tavily_api_key)
            resp = client.search(
                query=query,
                max_results=self._slots("tavily"),
                include_answer=False,
            )
            items = []
            for r in resp.get("results", []):
                items.append(
                    DiscoveredItem(
                        title=r.get("title", ""),
                        url=r.get("url", ""),
                        source="tavily",
                        published_date=r.get("published_date"),
                        summary=r.get("content", "")[:500],
                        gap_topic=topic,
                    )
                )
            self._log_search("tavily", query, len(items))
            return items
        except Exception as exc:
            log.warning("content_scout.tavily_failed", query=query, error=str(exc))
            return []

    async def _search_arxiv(self, query: str, topic: str) -> List[DiscoveredItem]:
        encoded = quote_plus(query)
        url = (
            f"https://export.arxiv.org/api/query?search_query=all:{encoded}"
            f"&max_results={self._slots('arxiv')}&sortBy=submittedDate&sortOrder=descending"
        )
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                resp = await client.get(url)
            resp.raise_for_status()

            import xml.etree.ElementTree as ET

            ns = {"atom": "http://www.w3.org/2005/Atom"}
            root = ET.fromstring(resp.text)
            items = []
            for entry in root.findall("atom:entry", ns):
                title_el = entry.find("atom:title", ns)
                summary_el = entry.find("atom:summary", ns)
                id_el = entry.find("atom:id", ns)
                published_el = entry.find("atom:published", ns)
                items.append(
                    DiscoveredItem(
                        title=(title_el.text or "").strip() if title_el is not None else "",
                        url=(id_el.text or "").strip() if id_el is not None else "",
                        source="arxiv",
                        published_date=(published_el.text or "")[:10] if published_el is not None else None,
                        summary=(summary_el.text or "")[:500].strip() if summary_el is not None else "",
                        gap_topic=topic,
                    )
                )
            self._log_search("arxiv", query, len(items))
            return items
        except Exception as exc:
            log.warning("content_scout.arxiv_failed", query=query, error=str(exc))
            return []

    async def _search_youtube(self, query: str, topic: str) -> List[DiscoveredItem]:
        encoded = quote_plus(query)
        url = (
            "https://www.googleapis.com/youtube/v3/search"
            f"?part=snippet&q={encoded}&type=video"
            f"&maxResults={self._slots('youtube')}"
            f"&key={self._s.youtube_api_key}"
            "&relevanceLanguage=en&videoCategoryId=27"
        )
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                resp = await client.get(url)
            resp.raise_for_status()
            data = resp.json()
            items = []
            for item in data.get("items", []):
                snippet = item.get("snippet", {})
                vid_id = item.get("id", {}).get("videoId", "")
                items.append(
                    DiscoveredItem(
                        title=snippet.get("title", ""),
                        url=f"https://www.youtube.com/watch?v={vid_id}",
                        source="youtube",
                        published_date=(snippet.get("publishedAt") or "")[:10],
                        summary=snippet.get("description", "")[:300],
                        gap_topic=topic,
                    )
                )
            self._log_search("youtube", query, len(items))
            return items
        except Exception as exc:
            log.warning("content_scout.youtube_failed", query=query, error=str(exc))
            return []

    async def _search_github(self, query: str, topic: str) -> List[DiscoveredItem]:
        results = self._gh.search_repositories(query + " machine-learning", self._slots("github"))
        items = [
            DiscoveredItem(
                title=r["title"],
                url=r["url"],
                source="github",
                published_date=r.get("updated"),
                summary=r.get("description", ""),
                gap_topic=topic,
            )
            for r in results
        ]
        self._log_search("github", query, len(items))
        return items

    # ------------------------------------------------------------------
    # Deduplication & scoring
    # ------------------------------------------------------------------

    def _deduplicate(self, items: List[DiscoveredItem]) -> List[DiscoveredItem]:
        seen_urls: set = set()
        unique: List[DiscoveredItem] = []
        for item in items:
            if item.url and item.url not in seen_urls and not _is_blocked(item.url):
                seen_urls.add(item.url)
                unique.append(item)
        return unique

    async def _score_relevance(self, items: List[DiscoveredItem]) -> List[DiscoveredItem]:
        """Ask the LLM to score each item's relevance (0.0–1.0)."""
        if not items:
            return items

        batch_size = 10
        scored: List[DiscoveredItem] = []

        for i in range(0, len(items), batch_size):
            batch = items[i : i + batch_size]
            prompt_lines = "\n".join(
                f"{idx + 1}. [{item.gap_topic}] {item.title} — {item.summary[:200]}"
                for idx, item in enumerate(batch)
            )
            system = SystemMessage(
                content=(
                    "You are a content quality assessor for a data science learning repository. "
                    "Rate each item 0.0–1.0 for educational relevance. "
                    "1.0 = excellent tutorial/course/paper on the stated topic. "
                    "Return ONLY a JSON array of floats, one per item."
                )
            )
            human = HumanMessage(content=prompt_lines)
            try:
                import json, re

                llm = (
                    self._llm.bind(response_mime_type="application/json")
                    if self._s.provider == "gemini"
                    else self._llm
                )
                resp = await llm.ainvoke([system, human])
                match = re.search(r"\[[\d.,\s]+\]", resp.content)
                scores = json.loads(match.group()) if match else [0.5] * len(batch)
                for item, score in zip(batch, scores):
                    item.relevance_score = round(float(score), 3)
                    scored.append(item)
            except Exception as exc:
                log.warning("content_scout.scoring_failed", error=str(exc))
                for item in batch:
                    item.relevance_score = 0.5
                    scored.append(item)

        return scored

    def _compute_stats(
        self,
        raw: List[DiscoveredItem],
        filtered: List[DiscoveredItem],
    ) -> List[SourceStatistics]:
        sources = {"tavily", "arxiv", "youtube", "github"}
        stats: List[SourceStatistics] = []
        for src in sources:
            src_raw = [i for i in raw if i.source == src]
            src_filtered = [i for i in filtered if i.source == src]
            avg_rel = (
                round(sum(i.relevance_score for i in src_filtered) / len(src_filtered), 3)
                if src_filtered
                else 0.0
            )
            stats.append(
                SourceStatistics(
                    source=src,
                    total_found=len(src_raw),
                    after_filter=len(src_filtered),
                    avg_relevance=avg_rel,
                )
            )
        return stats

    def _log_search(self, source: str, query: str, count: int) -> None:
        self._search_log.append({"source": source, "query": query, "results_returned": count})

    def _build_llm(self):
        if self._s.provider == "gemini":
            return ChatGoogleGenerativeAI(
                model=self._s.model_name,
                temperature=self._s.temperature,
                max_output_tokens=self._s.max_tokens_per_call,
                google_api_key=self._s.gemini_api_key or None,
            )
        return ChatOpenAI(
            model=self._s.model_name,
            temperature=self._s.temperature,
            max_tokens=self._s.max_tokens_per_call,
        )
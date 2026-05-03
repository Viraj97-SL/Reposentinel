"""Planner Agent — generates a strategic run plan before analysis begins."""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Type

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_openai import ChatOpenAI
from pydantic import BaseModel

from reposentinel.agents.base import BaseAgent
from reposentinel.config.settings import Settings
from reposentinel.schemas.core import AgentContext, AgentOutput, AgentStatus
from reposentinel.services.memory_store import MemoryStore
from reposentinel.utils.logging import get_logger

log = get_logger(__name__)

_FRESH_DAYS = 30
_SKIP_QUALITY = 85.0

_SYSTEM = (
    "You are a strategic planner for an AI-driven learning repository curator. "
    "Given prior run history and topic coverage, produce a concise JSON run plan. "
    "Output ONLY valid JSON — no markdown fences, no commentary."
)

_PROMPT_TMPL = """Prior knowledge summary:
{prior_summary}

Generate a run plan with the following JSON structure:
{{
  "strategies": [
    {{"type": "new_topics", "description": "..."}},
    {{"type": "refresh", "description": "..."}}
  ],
  "focus_areas": ["topic1", "topic2"],
  "skip_topics": ["recently_covered_topic"],
  "source_weights": {{"tavily": 0.5, "arxiv": 0.3, "youtube": 0.1, "github": 0.1}},
  "rationale": "One sentence explaining the strategy."
}}
"""


class _OutputSchema(BaseModel):
    strategies: List[Dict[str, str]]
    focus_areas: List[str]
    skip_topics: List[str]
    source_weights: Dict[str, float]
    rationale: str


class PlannerAgent(BaseAgent):
    """Analyse prior-run memory and produce a strategic plan for the current run."""

    def __init__(
        self,
        settings: Settings,
        memory_store: MemoryStore,
        state_store: Optional[Any] = None,
    ) -> None:
        self._s = settings
        self._memory = memory_store
        self._state_store = state_store
        self._llm = self._build_llm()

    @property
    def name(self) -> str:
        return "planner"

    def get_schema(self) -> Type[BaseModel]:
        return _OutputSchema

    async def validate_input(self, context: AgentContext) -> bool:
        return True

    async def execute(self, context: AgentContext) -> AgentOutput:
        log.info("planner.started", run_id=context.run_id)
        t0 = time.monotonic()

        prior = context.prior_knowledge or {}
        skip_topics = self._derive_skip_topics(prior)
        prior_summary = self._summarise_prior(prior, skip_topics)

        try:
            prompt = _PROMPT_TMPL.format(prior_summary=prior_summary)
            response = await self._llm.ainvoke(
                [SystemMessage(content=_SYSTEM), HumanMessage(content=prompt)]
            )
            raw = response.content.strip()
            plan = self._parse_plan(raw, skip_topics)
        except Exception as exc:
            log.warning("planner.llm_failed_using_default", error=str(exc))
            plan = self._default_plan(skip_topics)

        elapsed_ms = int((time.monotonic() - t0) * 1000)
        log.info(
            "planner.completed",
            run_id=context.run_id,
            strategies=len(plan["strategies"]),
            focus_areas=len(plan["focus_areas"]),
            skip_topics=len(plan["skip_topics"]),
            ms=elapsed_ms,
        )
        return AgentOutput(
            run_id=context.run_id,
            agent_name=self.name,
            status=AgentStatus.SUCCESS,
            data=plan,
            execution_time_ms=elapsed_ms,
        )

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _derive_skip_topics(self, prior: Dict[str, Any]) -> List[str]:
        known = prior.get("known_topics", {})
        skip = []
        now = datetime.now(timezone.utc)
        for topic, info in known.items():
            quality = info.get("best_quality_score", 0)
            last_covered = info.get("last_covered_at")
            if not last_covered:
                continue
            if isinstance(last_covered, str):
                last_covered = datetime.fromisoformat(last_covered)
            if last_covered.tzinfo is None:
                last_covered = last_covered.replace(tzinfo=timezone.utc)
            days_ago = (now - last_covered).days
            if days_ago <= _FRESH_DAYS and quality >= _SKIP_QUALITY:
                skip.append(topic)
        return skip

    def _summarise_prior(self, prior: Dict[str, Any], skip_topics: List[str]) -> str:
        known = prior.get("known_topics", {})
        source_quality = prior.get("source_quality", {})
        lines = [
            f"Total known topics: {len(known)}",
            f"Recently well-covered (skip): {', '.join(skip_topics[:10]) or 'none'}",
            f"Source quality (avg relevance): {json.dumps(source_quality)}",
        ]
        return "\n".join(lines)

    def _parse_plan(self, raw: str, skip_topics: List[str]) -> Dict[str, Any]:
        try:
            data = json.loads(raw)
            if "skip_topics" not in data or not data["skip_topics"]:
                data["skip_topics"] = skip_topics
            return data
        except (json.JSONDecodeError, KeyError):
            return self._default_plan(skip_topics)

    def _default_plan(self, skip_topics: List[str]) -> Dict[str, Any]:
        return {
            "strategies": [{"type": "balanced", "description": "Cover new topics and refresh stale ones."}],
            "focus_areas": [],
            "skip_topics": skip_topics,
            "source_weights": {"tavily": 0.4, "arxiv": 0.3, "youtube": 0.15, "github": 0.15},
            "rationale": "Default balanced strategy.",
        }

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

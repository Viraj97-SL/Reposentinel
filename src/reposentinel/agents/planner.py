"""Planner Agent — generates a strategic run plan before analysis begins."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel

from reposentinel.agents.base import BaseAgent
from reposentinel.config.settings import Settings
from reposentinel.schemas.core import AgentContext, AgentOutput, AgentStatus, LLMUsage
from reposentinel.services.lesson_calls import ModelCall
from reposentinel.services.llm_factory import build_chat_llm, extract_usage
from reposentinel.services.memory_store import MemoryStore
from reposentinel.utils.llm_output import parse_json_object, response_text
from reposentinel.utils.logging import get_logger

log = get_logger(__name__)

_FRESH_DAYS = 30
_SKIP_QUALITY = 85.0
# Bounds the prompt when many lessons are merged in a month.
_MAX_RECENT_TOPICS = 20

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
    strategies: list[dict[str, str]]
    focus_areas: list[str]
    skip_topics: list[str]
    source_weights: dict[str, float]
    rationale: str


class PlannerAgent(BaseAgent):
    """Analyse prior-run memory and produce a strategic plan for the current run."""

    def __init__(
        self,
        settings: Settings,
        memory_store: MemoryStore,
        state_store: Any | None = None,
    ) -> None:
        self._s = settings
        self._memory = memory_store
        self._state_store = state_store
        self._llm = self._build_llm()
        # Set by _parse_plan on a JSON parse failure, read by execute() so
        # it can be surfaced on the output instead of vanishing silently --
        # this and post_run_analyst's equivalent were the only two agents
        # whose LLM-response parsing had no log line and no counter at all.
        self._last_parse_failed = False
        # A lesson run stores this call with its others (SPEC-005, FR-8).
        self.record_call: Callable[[ModelCall], None] = lambda call: None

    @property
    def name(self) -> str:
        return "planner"

    def get_schema(self) -> type[BaseModel]:
        return _OutputSchema

    async def validate_input(self, context: AgentContext) -> bool:
        return True

    async def execute(self, context: AgentContext) -> AgentOutput:
        log.info("planner.started", run_id=context.run_id)
        t0 = time.monotonic()

        prior = context.prior_knowledge or {}
        skip_topics = self._derive_skip_topics(prior)
        prior_summary = self._summarise_prior(prior, skip_topics)

        usage = LLMUsage()
        self._last_parse_failed = False
        prompt = _PROMPT_TMPL.format(prior_summary=prior_summary)
        raw, failure = "", "the run stopped before the answer came"
        try:
            response = await self._llm.ainvoke(
                [SystemMessage(content=_SYSTEM), HumanMessage(content=prompt)]
            )
            usage = extract_usage(response, self._s.model_name)
            raw = response_text(response)
            plan = self._parse_plan(raw, skip_topics)
            failure = "the plan could not be read" if self._last_parse_failed else ""
        except Exception as exc:
            failure = f"{type(exc).__name__}: {exc}"
            log.warning("planner.llm_failed_using_default", error=str(exc))
            plan = self._default_plan(skip_topics)
            self._last_parse_failed = True
        finally:
            self.record_call(
                ModelCall(
                    step="planning",
                    prompt=_SYSTEM,
                    input=prompt,
                    model=self._s.model_name,
                    answer=raw,
                    failure=failure or None,
                    usage=usage,
                )
            )

        plan["llm_parse_failures"] = 1 if self._last_parse_failed else 0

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
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            total_tokens=usage.total_tokens,
            cost_usd=usage.cost_usd,
        )

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _derive_skip_topics(self, prior: dict[str, Any]) -> list[str]:
        return [
            topic for topic, _, quality in self._recent_topics(prior) if quality >= _SKIP_QUALITY
        ]

    def _recent_topics(self, prior: dict[str, Any]) -> list[tuple[str, datetime, float]]:
        """Topics covered lately, whatever their score, in the order they were given."""
        now = datetime.now(UTC)
        recent = []
        for topic, info in prior.get("known_topics", {}).items():
            last_covered = info.get("last_covered_at")
            if not last_covered:
                continue
            if isinstance(last_covered, str):
                last_covered = datetime.fromisoformat(last_covered)
            if last_covered.tzinfo is None:
                last_covered = last_covered.replace(tzinfo=UTC)
            if (now - last_covered).days <= _FRESH_DAYS:
                recent.append((topic, last_covered, info.get("best_quality_score") or 0))
        return recent

    def _summarise_prior(self, prior: dict[str, Any], skip_topics: list[str]) -> str:
        known = prior.get("known_topics", {})
        source_quality = prior.get("source_quality", {})
        newest = sorted(self._recent_topics(prior), key=lambda item: item[1], reverse=True)
        recent = ", ".join(f"{topic} ({q:.0f})" for topic, _, q in newest[:_MAX_RECENT_TOPICS])
        lines = [
            f"Total known topics: {len(known)}",
            f"Recently well-covered (skip): {', '.join(skip_topics[:10]) or 'none'}",
            f"Covered in the last {_FRESH_DAYS} days (quality 0-100): {recent or 'none'}",
            f"Source quality (avg relevance): {json.dumps(source_quality)}",
        ]
        return "\n".join(lines)

    def _parse_plan(self, raw: str, skip_topics: list[str]) -> dict[str, Any]:
        try:
            data = {**self._default_plan(skip_topics), **parse_json_object(raw)}
            if "skip_topics" not in data or not data["skip_topics"]:
                data["skip_topics"] = skip_topics
            return data
        except ValueError as exc:
            # Previously silent: no log line, no counter, just a canned
            # default with nothing telling anyone the LLM's response didn't
            # parse. repo_analyst's equivalent path always logged; this one
            # never did.
            log.warning("planner.plan_parse_failed", error=str(exc), raw_head=raw[:300])
            self._last_parse_failed = True
            return self._default_plan(skip_topics)

    def _default_plan(self, skip_topics: list[str]) -> dict[str, Any]:
        return {
            "strategies": [
                {"type": "balanced", "description": "Cover new topics and refresh stale ones."}
            ],
            "focus_areas": [],
            "skip_topics": skip_topics,
            "source_weights": {"tavily": 0.4, "arxiv": 0.3, "youtube": 0.15, "github": 0.15},
            "rationale": "Default balanced strategy.",
        }

    def _build_llm(self) -> BaseChatModel:
        return build_chat_llm(self._s, json_mode=True)

"""Post-Run Analyst Agent — analyses pipeline results and writes insights for future runs."""

from __future__ import annotations

import json
import time
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel

from reposentinel.agents.base import BaseAgent
from reposentinel.config.settings import Settings
from reposentinel.schemas.core import AgentContext, AgentOutput, AgentStatus, LLMUsage
from reposentinel.services.llm_factory import build_chat_llm, extract_usage
from reposentinel.services.memory_store import MemoryStore
from reposentinel.utils.llm_output import parse_json_object, response_text
from reposentinel.utils.logging import get_logger

log = get_logger(__name__)

_SYSTEM = (
    "You are a performance analyst for an autonomous AI pipeline. "
    "Analyse the run results and produce actionable insights for future runs. "
    "Output ONLY valid JSON — no markdown fences, no commentary."
)

_PROMPT_TMPL = """Run results summary:
{summary}

Produce a JSON analysis with this structure:
{{
  "performance_summary": {{
    "quality_score": <float>,
    "total_tokens": <int>,
    "outcome": "success|failure|partial",
    "efficiency_rating": "high|medium|low"
  }},
  "insights": ["insight1", "insight2"],
  "recommendations": ["recommendation1", "recommendation2"],
  "anomalies": ["anomaly1"]
}}
"""


class _OutputSchema(BaseModel):
    performance_summary: dict[str, Any]
    insights: list[str]
    recommendations: list[str]
    anomalies: list[str]


class PostRunAnalystAgent(BaseAgent):
    """Analyse every completed run and persist insights to guide the next cycle."""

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
        self._last_parse_failed = False

    @property
    def name(self) -> str:
        return "post_run_analyst"

    def get_schema(self) -> type[BaseModel]:
        return _OutputSchema

    async def validate_input(self, context: AgentContext) -> bool:
        return True

    async def execute(self, context: AgentContext) -> AgentOutput:
        log.info("post_run_analyst.started", run_id=context.run_id)
        t0 = time.monotonic()

        vdata = context.payload.get("validation_data") or {}
        publisher_data = context.payload.get("publisher_data") or {}
        agent_timings = context.payload.get("agent_timings_ms") or {}
        total_tokens = context.payload.get("total_tokens", 0)
        run_plan = context.payload.get("run_plan") or {}
        error = context.payload.get("error")

        summary = self._build_summary(
            vdata, publisher_data, agent_timings, total_tokens, run_plan, error
        )

        usage = LLMUsage()
        self._last_parse_failed = False
        try:
            prompt = _PROMPT_TMPL.format(summary=summary)
            response = await self._llm.ainvoke(
                [SystemMessage(content=_SYSTEM), HumanMessage(content=prompt)]
            )
            usage = extract_usage(response, self._s.model_name)
            analysis = self._parse_analysis(response_text(response), vdata, total_tokens, error)
        except Exception as exc:
            log.warning("post_run_analyst.llm_failed_using_default", error=str(exc))
            analysis = self._default_analysis(vdata, total_tokens, error)
            self._last_parse_failed = True

        analysis["llm_parse_failures"] = 1 if self._last_parse_failed else 0
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        log.info(
            "post_run_analyst.completed",
            run_id=context.run_id,
            outcome=analysis["performance_summary"].get("outcome"),
            ms=elapsed_ms,
        )
        return AgentOutput(
            run_id=context.run_id,
            agent_name=self.name,
            status=AgentStatus.SUCCESS,
            data=analysis,
            execution_time_ms=elapsed_ms,
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            total_tokens=usage.total_tokens,
            cost_usd=usage.cost_usd,
        )

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _build_summary(
        self,
        vdata: dict[str, Any],
        publisher_data: dict[str, Any],
        agent_timings: dict[str, int],
        total_tokens: int,
        run_plan: dict[str, Any],
        error: str | None,
    ) -> str:
        quality = vdata.get("quality_score", 0.0)
        decision = vdata.get("decision", "FAIL")
        files = len(vdata.get("generated_files", {}))
        pr_url = publisher_data.get("pr_url", "")
        slowest = max(agent_timings, key=lambda k: agent_timings[k]) if agent_timings else "n/a"
        lines = [
            f"QA decision: {decision}, quality score: {quality}",
            f"Files generated: {files}, PR: {pr_url or 'none'}",
            f"Total tokens: {total_tokens}",
            f"Slowest agent: {slowest} ({agent_timings.get(slowest, 0)}ms)"
            if agent_timings
            else "",
            f"Planned strategies: {json.dumps(run_plan.get('strategies', []))}",
            f"Error: {error}" if error else "",
        ]
        return "\n".join(line for line in lines if line)

    def _parse_analysis(
        self,
        raw: str,
        vdata: dict[str, Any],
        total_tokens: int,
        error: str | None,
    ) -> dict[str, Any]:
        try:
            data = parse_json_object(raw)
            ps = data.setdefault("performance_summary", {})
            ps.setdefault("quality_score", vdata.get("quality_score", 0.0))
            ps.setdefault("total_tokens", total_tokens)
            data.setdefault("insights", [])
            data.setdefault("recommendations", [])
            data.setdefault("anomalies", [])
            return data
        except ValueError as exc:
            log.warning(
                "post_run_analyst.analysis_parse_failed", error=str(exc), raw_head=raw[:300]
            )
            self._last_parse_failed = True
            return self._default_analysis(vdata, total_tokens, error)

    def _default_analysis(
        self,
        vdata: dict[str, Any],
        total_tokens: int,
        error: str | None,
    ) -> dict[str, Any]:
        quality = vdata.get("quality_score", 0.0)
        outcome = (
            "failure"
            if error
            else ("success" if quality >= self._s.quality_threshold else "partial")
        )
        efficiency = (
            "high" if total_tokens < 50_000 else ("medium" if total_tokens < 100_000 else "low")
        )
        return {
            "performance_summary": {
                "quality_score": quality,
                "total_tokens": total_tokens,
                "outcome": outcome,
                "efficiency_rating": efficiency,
            },
            "insights": [f"Run {'completed successfully' if not error else 'failed'}."],
            "recommendations": [],
            "anomalies": [error] if error else [],
        }

    def _build_llm(self) -> BaseChatModel:
        return build_chat_llm(self._s, json_mode=True)

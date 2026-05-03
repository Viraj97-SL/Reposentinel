"""Post-Run Analyst Agent — analyses pipeline results and writes insights for future runs."""

from __future__ import annotations

import json
import time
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
    performance_summary: Dict[str, Any]
    insights: List[str]
    recommendations: List[str]
    anomalies: List[str]


class PostRunAnalystAgent(BaseAgent):
    """Analyse every completed run and persist insights to guide the next cycle."""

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
        return "post_run_analyst"

    def get_schema(self) -> Type[BaseModel]:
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

        try:
            prompt = _PROMPT_TMPL.format(summary=summary)
            response = await self._llm.ainvoke(
                [SystemMessage(content=_SYSTEM), HumanMessage(content=prompt)]
            )
            analysis = self._parse_analysis(response.content.strip(), vdata, total_tokens, error)
        except Exception as exc:
            log.warning("post_run_analyst.llm_failed_using_default", error=str(exc))
            analysis = self._default_analysis(vdata, total_tokens, error)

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
        )

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _build_summary(
        self,
        vdata: Dict[str, Any],
        publisher_data: Dict[str, Any],
        agent_timings: Dict[str, int],
        total_tokens: int,
        run_plan: Dict[str, Any],
        error: Optional[str],
    ) -> str:
        quality = vdata.get("quality_score", 0.0)
        decision = vdata.get("decision", "FAIL")
        files = len(vdata.get("generated_files", {}))
        pr_url = publisher_data.get("pr_url", "")
        slowest = max(agent_timings, key=agent_timings.get) if agent_timings else "n/a"
        lines = [
            f"QA decision: {decision}, quality score: {quality}",
            f"Files generated: {files}, PR: {pr_url or 'none'}",
            f"Total tokens: {total_tokens}",
            f"Slowest agent: {slowest} ({agent_timings.get(slowest, 0)}ms)" if agent_timings else "",
            f"Planned strategies: {json.dumps(run_plan.get('strategies', []))}",
            f"Error: {error}" if error else "",
        ]
        return "\n".join(l for l in lines if l)

    def _parse_analysis(
        self,
        raw: str,
        vdata: Dict[str, Any],
        total_tokens: int,
        error: Optional[str],
    ) -> Dict[str, Any]:
        try:
            data = json.loads(raw)
            ps = data.setdefault("performance_summary", {})
            ps.setdefault("quality_score", vdata.get("quality_score", 0.0))
            ps.setdefault("total_tokens", total_tokens)
            data.setdefault("insights", [])
            data.setdefault("recommendations", [])
            data.setdefault("anomalies", [])
            return data
        except (json.JSONDecodeError, KeyError):
            return self._default_analysis(vdata, total_tokens, error)

    def _default_analysis(
        self,
        vdata: Dict[str, Any],
        total_tokens: int,
        error: Optional[str],
    ) -> Dict[str, Any]:
        quality = vdata.get("quality_score", 0.0)
        outcome = "failure" if error else ("success" if quality >= self._s.quality_threshold else "partial")
        efficiency = "high" if total_tokens < 50_000 else ("medium" if total_tokens < 100_000 else "low")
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

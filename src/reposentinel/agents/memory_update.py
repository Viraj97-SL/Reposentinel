"""Memory Update Agent — post-publish learning; writes run results back to persistent memory."""

from __future__ import annotations

import time
from typing import Any

from pydantic import BaseModel

from reposentinel.agents.base import BaseAgent
from reposentinel.schemas.core import AgentContext, AgentOutput, AgentStatus
from reposentinel.services.memory_store import MemoryStore
from reposentinel.utils.logging import get_logger

log = get_logger(__name__)


class _OutputSchema(BaseModel):
    topics_written: list[str]
    sources_updated: list[str]
    metrics_recorded: bool


class MemoryUpdateAgent(BaseAgent):
    """Persist learnings from a completed run so future runs start smarter."""

    def __init__(self, memory: MemoryStore, state_store: Any | None = None) -> None:
        self._memory = memory
        self._state_store = state_store

    @property
    def name(self) -> str:
        return "memory_update"

    def get_schema(self) -> type[BaseModel]:
        return _OutputSchema

    async def validate_input(self, context: AgentContext) -> bool:
        return True

    async def execute(self, context: AgentContext) -> AgentOutput:
        log.info("memory_update.started", run_id=context.run_id)
        t0 = time.monotonic()

        vdata: dict[str, Any] = context.payload.get("validation_data") or {}
        scout_data: dict[str, Any] = context.payload.get("content_scout_data") or {}
        improvement_plan: list[dict[str, Any]] = context.payload.get("improvement_plan") or []
        agent_timings: dict[str, int] = context.payload.get("agent_timings_ms") or {}
        human_approved: bool | None = context.payload.get("human_approved")

        quality_score: float = vdata.get("quality_score", 0.0)
        change_manifest: list[dict[str, Any]] = vdata.get("change_manifest") or []

        path_to_topic: dict[str, str] = {
            p["target_path"]: p["topic"] for p in improvement_plan if "target_path" in p
        }

        topics_written: list[str] = []
        for entry in change_manifest:
            file_path = entry.get("path", "")
            action = entry.get("action", "create")
            topic = path_to_topic.get(file_path, file_path)

            self._memory.record_topic_history(
                run_id=context.run_id,
                topic=topic,
                file_path=file_path,
                action=action,
                quality_score=quality_score,
            )
            self._memory.upsert_topic_coverage(
                run_id=context.run_id,
                topic=topic,
                file_path=file_path,
                action=action,
                quality_score=quality_score,
            )
            topics_written.append(topic)

        source_stats: list[dict[str, Any]] = scout_data.get("source_statistics") or []
        sources_updated: list[str] = []
        if source_stats:
            self._memory.update_source_quality(source_stats)
            sources_updated = [s["source"] for s in source_stats]

        files_created = sum(1 for e in change_manifest if e.get("action") == "create")
        files_updated = sum(1 for e in change_manifest if e.get("action") == "update")

        self._memory.record_run_metrics(
            run_id=context.run_id,
            quality_score=quality_score,
            files_created=files_created,
            files_updated=files_updated,
            topics_covered=topics_written,
            agent_timings_ms=agent_timings,
            human_approved=human_approved,
        )

        elapsed_ms = int((time.monotonic() - t0) * 1000)
        log.info(
            "memory_update.completed",
            run_id=context.run_id,
            topics=len(topics_written),
            sources=len(sources_updated),
            ms=elapsed_ms,
        )

        output = _OutputSchema(
            topics_written=topics_written,
            sources_updated=sources_updated,
            metrics_recorded=True,
        )
        return AgentOutput(
            run_id=context.run_id,
            agent_name=self.name,
            status=AgentStatus.SUCCESS,
            data=output.model_dump(),
            execution_time_ms=elapsed_ms,
        )

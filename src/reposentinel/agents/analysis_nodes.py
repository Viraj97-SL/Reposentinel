"""Pipeline nodes from memory loading to QA validation."""

from __future__ import annotations

import asyncio

from reposentinel.agents.pipeline_log import log
from reposentinel.agents.planner import PlannerAgent
from reposentinel.agents.qa_validator import QAValidatorAgent
from reposentinel.agents.repo_analyst import RepoAnalystAgent
from reposentinel.agents.run_support import RunSupport
from reposentinel.agents.synthesis_engine import SynthesisEngineAgent
from reposentinel.schemas.core import PipelineStatus
from reposentinel.schemas.pipeline_state import NodeUpdate, PipelineState


class AnalysisNodes(RunSupport):
    """Nodes that gather, write and check the content."""

    _planner: PlannerAgent
    _repo_analyst: RepoAnalystAgent
    _synthesis: SynthesisEngineAgent
    _qa_validator: QAValidatorAgent

    async def _node_load_memory(self, state: PipelineState) -> NodeUpdate:
        if not self._s.memory_enabled:
            return {"prior_knowledge": {}}
        try:
            source_quality = self._memory.get_source_quality()
            known_topics = self._memory.get_all_knowledge()
            semantic_topics = self._memory.get_all_semantic_topics()
            prior = {
                "source_quality": source_quality,
                "known_topics": {r["topic"]: r for r in known_topics},
                "semantic_topics": {r["topic"]: r for r in semantic_topics},
            }
            log.info(
                "orchestrator.memory_loaded",
                run_id=state["run_id"],
                known_topics=len(known_topics),
                semantic_topics=len(semantic_topics),
            )
            return {"prior_knowledge": prior}
        except Exception as exc:
            log.warning("orchestrator.memory_load_failed", error=str(exc))
            return {"prior_knowledge": {}}

    async def _node_plan(self, state: PipelineState) -> NodeUpdate:
        if not self._s.memory_enabled:
            return {"run_plan": {}}
        ctx = self._make_context(state, prior_knowledge=state.get("prior_knowledge") or {})
        self._update_status(state["run_id"], PipelineStatus.PLANNING, "planner")
        t0 = asyncio.get_event_loop().time()
        try:
            output = await self._planner.execute(ctx)
            self._save_output(state["run_id"], output, ctx.payload)
            elapsed = int((asyncio.get_event_loop().time() - t0) * 1000)
            log.info(
                "orchestrator.plan_ready",
                run_id=state["run_id"],
                strategies=len(output.data.get("strategies", [])),
            )
            return {
                "run_plan": output.data,
                "status": PipelineStatus.PLANNING.value,
                "agent_timings_ms": {**state.get("agent_timings_ms", {}), "planner": elapsed},
                "total_tokens": state.get("total_tokens", 0) + getattr(output, "total_tokens", 0),
            }
        except Exception as exc:
            log.warning("orchestrator.planner_failed_using_default", error=str(exc))
            return {"run_plan": {}}

    async def _node_analyze_repo(self, state: PipelineState) -> NodeUpdate:
        ctx = self._make_context(
            state,
            payload={"run_plan": state.get("run_plan") or {}},
            prior_knowledge=state.get("prior_knowledge") or {},
        )
        self._update_status(state["run_id"], PipelineStatus.ANALYZING, "repo_analyst")
        t0 = asyncio.get_event_loop().time()
        try:
            output = await self._repo_analyst.execute(ctx)
            self._save_output(state["run_id"], output, ctx.payload)
            head_sha = output.data.get("head_sha")
            if head_sha:
                try:
                    self._store.cache_inventory(state["run_id"], head_sha, output.data)
                except Exception as exc:
                    log.warning("orchestrator.cache_inventory_failed", error=str(exc))
            elapsed = int((asyncio.get_event_loop().time() - t0) * 1000)
            return {
                "repo_analyst_data": output.data,
                "status": PipelineStatus.ANALYZING.value,
                "agent_timings_ms": {**state.get("agent_timings_ms", {}), "repo_analyst": elapsed},
                "total_tokens": state.get("total_tokens", 0) + getattr(output, "total_tokens", 0),
            }
        except Exception as exc:
            return self._error_state(state, exc)

    async def _node_scout_content(self, state: PipelineState) -> NodeUpdate:
        ctx = self._make_context(
            state,
            payload={
                **(state.get("repo_analyst_data") or {}),
                "run_plan": state.get("run_plan") or {},
            },
            prior_knowledge=state.get("prior_knowledge") or {},
        )
        self._update_status(state["run_id"], PipelineStatus.SCOUTING, "content_scout")
        t0 = asyncio.get_event_loop().time()
        try:
            output = await self._content_scout.execute(ctx)
            merged = {**(state.get("repo_analyst_data") or {}), **output.data}
            self._save_output(state["run_id"], output, ctx.payload)
            elapsed = int((asyncio.get_event_loop().time() - t0) * 1000)
            return {
                "content_scout_data": merged,
                "status": PipelineStatus.SCOUTING.value,
                "agent_timings_ms": {**state.get("agent_timings_ms", {}), "content_scout": elapsed},
                "total_tokens": state.get("total_tokens", 0) + getattr(output, "total_tokens", 0),
            }
        except Exception as exc:
            return self._error_state(state, exc)

    async def _node_synthesize(self, state: PipelineState) -> NodeUpdate:
        analyst_data = state.get("repo_analyst_data") or {}
        # Extract inventory snapshot for cache-backed file reads
        inventory_snapshot = {
            item["path"]: item.get("body", "")
            for item in analyst_data.get("content_inventory", [])
            if item.get("body")
        }
        payload = {
            **(analyst_data),
            **(state.get("content_scout_data") or {}),
            "inventory_snapshot": inventory_snapshot,
        }
        ctx = self._make_context(state, payload=payload)
        self._update_status(state["run_id"], PipelineStatus.SYNTHESIZING, "synthesis_engine")
        is_retry = state.get("synthesis_data") is not None
        new_retry_count = state.get("retry_count", 0) + (1 if is_retry else 0)
        t0 = asyncio.get_event_loop().time()
        try:
            output = await self._synthesis.execute(ctx)
            self._save_output(state["run_id"], output, ctx.payload)
            if not output.data.get("generated_files"):
                found = len((state.get("content_scout_data") or {}).get("discovered_content", []))
                gaps = len(analyst_data.get("gap_analysis", []))
                raise RuntimeError(f"No content generated ({gaps} gaps, {found} resources found)")
            elapsed = int((asyncio.get_event_loop().time() - t0) * 1000)
            return {
                "synthesis_data": output.data,
                "status": PipelineStatus.SYNTHESIZING.value,
                "retry_count": new_retry_count,
                "agent_timings_ms": {
                    **state.get("agent_timings_ms", {}),
                    "synthesis_engine": elapsed,
                },
                "total_tokens": state.get("total_tokens", 0) + getattr(output, "total_tokens", 0),
            }
        except Exception as exc:
            return self._error_state(state, exc)

    async def _node_validate(self, state: PipelineState) -> NodeUpdate:
        payload = {
            **(state.get("repo_analyst_data") or {}),
            **(state.get("synthesis_data") or {}),
        }
        ctx = self._make_context(state, payload=payload)
        self._update_status(state["run_id"], PipelineStatus.VALIDATING, "qa_validator")
        t0 = asyncio.get_event_loop().time()
        try:
            output = await self._qa_validator.execute(ctx)
            self._save_output(state["run_id"], output, ctx.payload)
            elapsed = int((asyncio.get_event_loop().time() - t0) * 1000)
            # QAValidatorOutput has no change_manifest field of its own — it
            # only carries (possibly auto-fixed) generated_files. Every
            # downstream consumer (await_approval, publish, update_memory)
            # reads change_manifest exclusively off validation_data, so
            # without this it's always "[]" and topic_history/run_metrics
            # never record anything even on a fully successful run. Carry
            # synthesis_engine's manifest forward here, once, so every
            # consumer downstream of validate gets it for free.
            validation_data = {
                **output.data,
                "change_manifest": (state.get("synthesis_data") or {}).get("change_manifest", []),
            }
            return {
                "validation_data": validation_data,
                "status": PipelineStatus.VALIDATING.value,
                "agent_timings_ms": {**state.get("agent_timings_ms", {}), "qa_validator": elapsed},
                "total_tokens": state.get("total_tokens", 0) + getattr(output, "total_tokens", 0),
            }
        except Exception as exc:
            return self._error_state(state, exc)

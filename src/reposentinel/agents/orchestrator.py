"""Orchestrator — LangGraph DAG coordinating the full RepoSentinel pipeline.

Entry point: ``python -m reposentinel.agents.orchestrator``
"""

from __future__ import annotations

import asyncio
import traceback
import uuid
from datetime import datetime
from typing import Any, Dict, Optional

from langgraph.graph import StateGraph, END
from typing_extensions import TypedDict

from reposentinel.agents.content_scout import ContentScoutAgent
from reposentinel.agents.memory_update import MemoryUpdateAgent
from reposentinel.agents.publisher import PublisherAgent
from reposentinel.agents.qa_validator import QAValidatorAgent
from reposentinel.agents.repo_analyst import RepoAnalystAgent
from reposentinel.agents.synthesis_engine import SynthesisEngineAgent
from reposentinel.config.settings import get_settings
from reposentinel.schemas.core import AgentContext, AgentStatus, ApprovalStatus, PipelineStatus
from reposentinel.services.email_gateway import EmailGateway
from reposentinel.services.github_client import GitHubClient
from reposentinel.services.memory_store import MemoryStore
from reposentinel.services.state_store import StateStore
from reposentinel.utils.logging import bind_run_context, clear_run_context, configure_logging, get_logger

log = get_logger(__name__)


# ---------------------------------------------------------------------------
# LangGraph pipeline state
# ---------------------------------------------------------------------------

class PipelineState(TypedDict):
    run_id: str
    repo_url: str
    target_branch: str
    # Per-agent outputs (all optional until the agent runs)
    prior_knowledge: Optional[Dict[str, Any]]
    repo_analyst_data: Optional[Dict[str, Any]]
    content_scout_data: Optional[Dict[str, Any]]
    synthesis_data: Optional[Dict[str, Any]]
    validation_data: Optional[Dict[str, Any]]
    approval_status: Optional[str]
    publisher_data: Optional[Dict[str, Any]]
    agent_timings_ms: Dict[str, int]
    # Control
    retry_count: int
    error: Optional[str]
    status: str


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------

class Orchestrator:
    """Builds and runs the LangGraph DAG; owns agent and service lifecycle."""

    def __init__(self) -> None:
        self._s = get_settings()
        self._store = StateStore(self._s.database_url)
        self._memory = MemoryStore(self._s.database_url)
        self._gh = GitHubClient(self._s.github_pat, self._s.github_repo_url)
        self._email = EmailGateway(self._s, self._store)

        self._repo_analyst = RepoAnalystAgent(self._gh, self._s, self._memory)
        self._content_scout = ContentScoutAgent(self._s, self._gh, self._memory)
        self._synthesis = SynthesisEngineAgent(self._s, self._gh, self._memory)
        self._qa_validator = QAValidatorAgent(self._s)
        self._publisher = PublisherAgent(self._s, self._gh)
        self._memory_update = MemoryUpdateAgent(self._memory)

        self._app = self._build_graph()

    # ------------------------------------------------------------------
    # Graph construction
    # ------------------------------------------------------------------

    def _build_graph(self):
        workflow = StateGraph(PipelineState)

        workflow.add_node("load_memory", self._node_load_memory)
        workflow.add_node("analyze_repo", self._node_analyze_repo)
        workflow.add_node("scout_content", self._node_scout_content)
        workflow.add_node("synthesize", self._node_synthesize)
        workflow.add_node("validate", self._node_validate)
        workflow.add_node("await_approval", self._node_await_approval)
        workflow.add_node("publish", self._node_publish)
        workflow.add_node("update_memory", self._node_update_memory)
        workflow.add_node("handle_failure", self._node_handle_failure)

        workflow.set_entry_point("load_memory")
        workflow.add_edge("load_memory", "analyze_repo")
        workflow.add_edge("analyze_repo", "scout_content")
        workflow.add_edge("scout_content", "synthesize")
        workflow.add_edge("synthesize", "validate")

        workflow.add_conditional_edges(
            "validate",
            self._route_after_validation,
            {
                "approve": "await_approval",
                "retry": "synthesize",
                "fail": "handle_failure",
            },
        )

        workflow.add_edge("await_approval", END)

        workflow.add_edge("publish", "update_memory")
        workflow.add_edge("update_memory", END)
        workflow.add_edge("handle_failure", END)

        return workflow.compile()

    # ------------------------------------------------------------------
    # Nodes
    # ------------------------------------------------------------------

    async def _node_load_memory(self, state: PipelineState) -> dict:
        """Load cross-run knowledge before analysis begins."""
        if not self._s.memory_enabled:
            return {"prior_knowledge": {}}
        try:
            source_quality = self._memory.get_source_quality()
            known_topics = self._memory.get_all_knowledge()
            prior = {
                "source_quality": source_quality,
                "known_topics": {r["topic"]: r for r in known_topics},
            }
            log.info(
                "orchestrator.memory_loaded",
                run_id=state["run_id"],
                known_topics=len(known_topics),
            )
            return {"prior_knowledge": prior}
        except Exception as exc:
            log.warning("orchestrator.memory_load_failed", error=str(exc))
            return {"prior_knowledge": {}}

    async def _node_analyze_repo(self, state: PipelineState) -> dict:
        ctx = self._make_context(state, prior_knowledge=state.get("prior_knowledge") or {})
        self._update_status(state["run_id"], PipelineStatus.ANALYZING, "repo_analyst")
        t0 = asyncio.get_event_loop().time()
        try:
            output = await self._repo_analyst.execute(ctx)
            self._save_output(state["run_id"], output, ctx.payload)
            elapsed = int((asyncio.get_event_loop().time() - t0) * 1000)
            return {
                "repo_analyst_data": output.data,
                "status": PipelineStatus.ANALYZING.value,
                "agent_timings_ms": {**state.get("agent_timings_ms", {}), "repo_analyst": elapsed},
            }
        except Exception as exc:
            return self._error_state(state, exc)

    async def _node_scout_content(self, state: PipelineState) -> dict:
        ctx = self._make_context(
            state,
            payload=state.get("repo_analyst_data") or {},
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
            }
        except Exception as exc:
            return self._error_state(state, exc)

    async def _node_synthesize(self, state: PipelineState) -> dict:
        payload = {
            **(state.get("repo_analyst_data") or {}),
            **(state.get("content_scout_data") or {}),
        }
        ctx = self._make_context(state, payload=payload)
        self._update_status(state["run_id"], PipelineStatus.SYNTHESIZING, "synthesis_engine")
        is_retry = state.get("synthesis_data") is not None
        new_retry_count = state.get("retry_count", 0) + (1 if is_retry else 0)
        t0 = asyncio.get_event_loop().time()
        try:
            output = await self._synthesis.execute(ctx)
            self._save_output(state["run_id"], output, ctx.payload)
            elapsed = int((asyncio.get_event_loop().time() - t0) * 1000)
            return {
                "synthesis_data": output.data,
                "status": PipelineStatus.SYNTHESIZING.value,
                "retry_count": new_retry_count,
                "agent_timings_ms": {**state.get("agent_timings_ms", {}), "synthesis_engine": elapsed},
            }
        except Exception as exc:
            return self._error_state(state, exc)

    async def _node_validate(self, state: PipelineState) -> dict:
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
            return {
                "validation_data": output.data,
                "status": PipelineStatus.VALIDATING.value,
                "agent_timings_ms": {**state.get("agent_timings_ms", {}), "qa_validator": elapsed},
            }
        except Exception as exc:
            return self._error_state(state, exc)

    async def _node_await_approval(self, state: PipelineState) -> dict:
        vdata = state.get("validation_data") or {}
        quality_score = vdata.get("quality_score", 0.0)
        change_manifest = vdata.get("change_manifest", [])

        summary = {
            "change_count": len(vdata.get("generated_files", {})),
            "highlights": [e.get("summary", "") for e in change_manifest[:3]],
        }

        self._update_status(
            state["run_id"], PipelineStatus.AWAITING_APPROVAL, "email_gateway"
        )
        self._email.send_approval_email(state["run_id"], summary, quality_score)

        log.info(
            "pipeline.awaiting_human_approval",
            run_id=state["run_id"],
            ttl_hours=self._s.approval_ttl_hours,
        )
        return {"approval_status": ApprovalStatus.PENDING.value}

    async def _node_publish(self, state: PipelineState) -> dict:
        vdata = state.get("validation_data") or {}
        payload = {
            "generated_files": vdata.get("generated_files", {}),
            "change_manifest": vdata.get("change_manifest", []),
            "quality_score": vdata.get("quality_score", 0.0),
        }
        ctx = self._make_context(state, payload=payload)
        self._update_status(state["run_id"], PipelineStatus.PUBLISHING, "publisher")
        t0 = asyncio.get_event_loop().time()
        try:
            output = await self._publisher.execute(ctx)
            self._save_output(state["run_id"], output, payload)
            self._update_status(state["run_id"], PipelineStatus.COMPLETED)
            log.info("pipeline.completed", run_id=state["run_id"], pr=output.data.get("pr_url"))
            elapsed = int((asyncio.get_event_loop().time() - t0) * 1000)
            return {
                "publisher_data": output.data,
                "status": PipelineStatus.COMPLETED.value,
                "agent_timings_ms": {**state.get("agent_timings_ms", {}), "publisher": elapsed},
            }
        except Exception as exc:
            return self._error_state(state, exc)

    async def _node_update_memory(self, state: PipelineState) -> dict:
        """Post-publish: persist learnings to the memory store."""
        if not self._s.memory_enabled:
            return {}
        vdata = state.get("validation_data") or {}
        scout_data = state.get("content_scout_data") or {}
        analyst_data = state.get("repo_analyst_data") or {}
        payload = {
            "validation_data": vdata,
            "publisher_data": state.get("publisher_data") or {},
            "content_scout_data": scout_data,
            "improvement_plan": analyst_data.get("improvement_plan", []),
            "agent_timings_ms": state.get("agent_timings_ms", {}),
            "human_approved": True,
        }
        ctx = self._make_context(state, payload=payload)
        try:
            output = await self._memory_update.execute(ctx)
            log.info(
                "orchestrator.memory_updated",
                run_id=state["run_id"],
                topics=len(output.data.get("topics_written", [])),
            )
        except Exception as exc:
            log.warning("orchestrator.memory_update_failed", error=str(exc))
        return {}

    async def _node_handle_failure(self, state: PipelineState) -> dict:
        error = state.get("error", "Unknown error")
        log.error("pipeline.failed", run_id=state["run_id"], error=error)
        self._update_status(
            state["run_id"], PipelineStatus.FAILED, error_log=error
        )
        self._email.send_failure_notification(state["run_id"], error)
        return {"status": PipelineStatus.FAILED.value}

    # ------------------------------------------------------------------
    # Routing functions
    # ------------------------------------------------------------------

    def _route_after_validation(self, state: PipelineState) -> str:
        if state.get("error"):
            return "fail"
        vdata = state.get("validation_data") or {}
        decision = vdata.get("decision", "FAIL")
        retry_count = state.get("retry_count", 0)

        if decision == "PASS":
            return "approve"
        if retry_count < self._s.max_retries:
            log.info(
                "pipeline.retrying_synthesis",
                run_id=state["run_id"],
                retry=retry_count + 1,
            )
            return "retry"
        return "fail"

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _make_context(
        self,
        state: PipelineState,
        payload: Optional[Dict[str, Any]] = None,
        prior_knowledge: Optional[Dict[str, Any]] = None,
    ) -> AgentContext:
        return AgentContext(
            run_id=state["run_id"],
            repo_url=state["repo_url"],
            target_branch=state["target_branch"],
            payload=payload or {},
            prior_knowledge=prior_knowledge or {},
        )

    def _update_status(
        self,
        run_id: str,
        status: PipelineStatus,
        current_agent: Optional[str] = None,
        error_log: Optional[str] = None,
    ) -> None:
        try:
            self._store.update_run_status(run_id, status, current_agent, error_log)
        except Exception as exc:
            log.warning("orchestrator.state_store_update_failed", error=str(exc))

    def _save_output(self, run_id: str, output, input_payload) -> None:
        try:
            self._store.save_agent_output(
                run_id=run_id,
                agent_name=output.agent_name,
                output=output.data,
                execution_time_ms=output.execution_time_ms or 0,
                input_payload=input_payload,
            )
        except Exception as exc:
            log.warning("orchestrator.save_output_failed", error=str(exc))

    @staticmethod
    def _error_state(state: PipelineState, exc: Exception) -> dict:
        tb = traceback.format_exc()
        log.error("pipeline.node_error", run_id=state["run_id"], error=str(exc), traceback=tb)
        return {"error": f"{type(exc).__name__}: {exc}", "status": "FAILED"}

    # ------------------------------------------------------------------
    # Public entry points
    # ------------------------------------------------------------------

    async def publish_approved_run(self, run_id: str) -> None:
        """
        Resume an already-approved run by loading its saved validation data from
        the DB and running only the publisher + memory-update steps.

        Called by serv2 (api.py) after the user clicks Approve in the email.
        """
        bind_run_context(run_id)
        try:
            self._store.connect()
            self._memory.connect()

            vdata = self._store.get_agent_output(run_id, "qa_validator")
            if not vdata:
                log.error("orchestrator.no_validation_data_for_resume", run_id=run_id)
                raise ValueError(f"No qa_validator output in DB for run_id={run_id}")

            run_record = self._store.get_run(run_id)
            config = (run_record.get("config_snapshot") or {}) if run_record else {}

            analyst_data = self._store.get_agent_output(run_id, "repo_analyst") or {}
            scout_data = self._store.get_agent_output(run_id, "content_scout") or {}

            state: PipelineState = {
                "run_id": run_id,
                "repo_url": config.get("repo_url", self._s.github_repo_url),
                "target_branch": config.get("target_branch", self._s.target_branch),
                "prior_knowledge": {},
                "repo_analyst_data": analyst_data,
                "content_scout_data": scout_data,
                "synthesis_data": None,
                "validation_data": vdata,
                "approval_status": ApprovalStatus.APPROVED.value,
                "publisher_data": None,
                "agent_timings_ms": {},
                "retry_count": 0,
                "error": None,
                "status": PipelineStatus.PUBLISHING.value,
            }

            self._update_status(run_id, PipelineStatus.PUBLISHING)
            result = await self._node_publish(state)
            if result.get("error"):
                log.error("orchestrator.publish_failed_on_resume", run_id=run_id, error=result["error"])
            else:
                state = {**state, **result}
                await self._node_update_memory(state)
                log.info(
                    "orchestrator.publish_resumed_ok",
                    run_id=run_id,
                    pr=result.get("publisher_data", {}).get("pr_url"),
                )
        finally:
            self._store.close()
            self._memory.close()
            clear_run_context()

    async def run(self) -> None:
        """Execute one full pipeline run."""
        run_id = str(uuid.uuid4())
        bind_run_context(run_id)

        try:
            self._store.connect()
            self._store.initialise_schema()
            self._memory.connect()

            self._store.create_run(
                run_id,
                config_snapshot={
                    "repo_url": self._s.github_repo_url,
                    "target_branch": self._s.target_branch,
                    "model": self._s.model_name,
                    "quality_threshold": self._s.quality_threshold,
                },
            )

            initial_state: PipelineState = {
                "run_id": run_id,
                "repo_url": self._s.github_repo_url,
                "target_branch": self._s.target_branch,
                "prior_knowledge": None,
                "repo_analyst_data": None,
                "content_scout_data": None,
                "synthesis_data": None,
                "validation_data": None,
                "approval_status": None,
                "publisher_data": None,
                "agent_timings_ms": {},
                "retry_count": 0,
                "error": None,
                "status": PipelineStatus.INITIALIZED.value,
            }

            log.info("pipeline.started", run_id=run_id, repo=self._s.github_repo_url)

            await asyncio.wait_for(
                self._app.ainvoke(initial_state),
                timeout=self._s.global_timeout_minutes * 60,
            )

        except asyncio.TimeoutError:
            log.error("pipeline.timeout", run_id=run_id)
            self._update_status(run_id, PipelineStatus.FAILED, error_log="Global timeout exceeded")
            self._email.send_failure_notification(run_id, "Pipeline timed out")
        except Exception as exc:
            log.error("pipeline.unhandled_error", run_id=run_id, error=str(exc))
            self._update_status(run_id, PipelineStatus.FAILED, error_log=str(exc))
            self._email.send_failure_notification(run_id, str(exc))
        finally:
            self._store.close()
            self._memory.close()
            clear_run_context()


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    configure_logging()
    orchestrator = Orchestrator()
    asyncio.run(orchestrator.run())
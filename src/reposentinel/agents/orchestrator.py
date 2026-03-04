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
from reposentinel.agents.publisher import PublisherAgent
from reposentinel.agents.qa_validator import QAValidatorAgent
from reposentinel.agents.repo_analyst import RepoAnalystAgent
from reposentinel.agents.synthesis_engine import SynthesisEngineAgent
from reposentinel.config.settings import get_settings
from reposentinel.schemas.core import AgentContext, AgentStatus, ApprovalStatus, PipelineStatus
from reposentinel.services.email_gateway import EmailGateway
from reposentinel.services.github_client import GitHubClient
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
    repo_analyst_data: Optional[Dict[str, Any]]
    content_scout_data: Optional[Dict[str, Any]]
    synthesis_data: Optional[Dict[str, Any]]
    validation_data: Optional[Dict[str, Any]]
    approval_status: Optional[str]
    publisher_data: Optional[Dict[str, Any]]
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
        self._gh = GitHubClient(self._s.github_pat, self._s.github_repo_url)
        self._email = EmailGateway(self._s, self._store)

        self._repo_analyst = RepoAnalystAgent(self._gh, self._s)
        self._content_scout = ContentScoutAgent(self._s, self._gh)
        self._synthesis = SynthesisEngineAgent(self._s)
        self._qa_validator = QAValidatorAgent(self._s)
        self._publisher = PublisherAgent(self._s, self._gh)

        self._app = self._build_graph()

    # ------------------------------------------------------------------
    # Graph construction
    # ------------------------------------------------------------------

    def _build_graph(self):
        workflow = StateGraph(PipelineState)

        workflow.add_node("analyze_repo", self._node_analyze_repo)
        workflow.add_node("scout_content", self._node_scout_content)
        workflow.add_node("synthesize", self._node_synthesize)
        workflow.add_node("validate", self._node_validate)
        workflow.add_node("await_approval", self._node_await_approval)
        workflow.add_node("publish", self._node_publish)
        workflow.add_node("handle_failure", self._node_handle_failure)

        workflow.set_entry_point("analyze_repo")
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

        # Approval is handled externally by serv2 (/approve webhook).
        # After sending the email, serv1 exits; serv2 resumes with publish_approved_run().
        workflow.add_edge("await_approval", END)

        workflow.add_edge("publish", END)
        workflow.add_edge("handle_failure", END)

        return workflow.compile()

    # ------------------------------------------------------------------
    # Nodes
    # ------------------------------------------------------------------

    async def _node_analyze_repo(self, state: PipelineState) -> dict:
        ctx = self._make_context(state)
        self._update_status(state["run_id"], PipelineStatus.ANALYZING, "repo_analyst")
        try:
            output = await self._repo_analyst.execute(ctx)
            self._save_output(state["run_id"], output, ctx.payload)
            return {"repo_analyst_data": output.data, "status": PipelineStatus.ANALYZING.value}
        except Exception as exc:
            return self._error_state(state, exc)

    async def _node_scout_content(self, state: PipelineState) -> dict:
        ctx = self._make_context(
            state, payload=state.get("repo_analyst_data") or {}
        )
        self._update_status(state["run_id"], PipelineStatus.SCOUTING, "content_scout")
        try:
            output = await self._content_scout.execute(ctx)
            # Merge upstream data so next agent has full context
            merged = {**(state.get("repo_analyst_data") or {}), **output.data}
            self._save_output(state["run_id"], output, ctx.payload)
            return {"content_scout_data": merged, "status": PipelineStatus.SCOUTING.value}
        except Exception as exc:
            return self._error_state(state, exc)

    async def _node_synthesize(self, state: PipelineState) -> dict:
        # Build payload from accumulated upstream data
        payload = {
            **(state.get("repo_analyst_data") or {}),
            **(state.get("content_scout_data") or {}),
        }
        ctx = self._make_context(state, payload=payload)
        self._update_status(state["run_id"], PipelineStatus.SYNTHESIZING, "synthesis_engine")
        # Increment retry_count only on actual retries (i.e. synthesis_data already exists)
        is_retry = state.get("synthesis_data") is not None
        new_retry_count = state.get("retry_count", 0) + (1 if is_retry else 0)
        try:
            output = await self._synthesis.execute(ctx)
            self._save_output(state["run_id"], output, ctx.payload)
            return {
                "synthesis_data": output.data,
                "status": PipelineStatus.SYNTHESIZING.value,
                "retry_count": new_retry_count,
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
        try:
            output = await self._qa_validator.execute(ctx)
            self._save_output(state["run_id"], output, ctx.payload)
            return {"validation_data": output.data, "status": PipelineStatus.VALIDATING.value}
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

        # serv1 exits here. When the user clicks Approve in the email, serv2
        # receives the webhook and calls publish_approved_run(run_id) directly.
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
        try:
            output = await self._publisher.execute(ctx)
            self._save_output(state["run_id"], output, payload)
            self._update_status(state["run_id"], PipelineStatus.COMPLETED)
            log.info("pipeline.completed", run_id=state["run_id"], pr=output.data.get("pr_url"))
            return {"publisher_data": output.data, "status": PipelineStatus.COMPLETED.value}
        except Exception as exc:
            return self._error_state(state, exc)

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
        self, state: PipelineState, payload: Optional[Dict[str, Any]] = None
    ) -> AgentContext:
        return AgentContext(
            run_id=state["run_id"],
            repo_url=state["repo_url"],
            target_branch=state["target_branch"],
            payload=payload or {},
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
    # Public entry point
    # ------------------------------------------------------------------

    async def publish_approved_run(self, run_id: str) -> None:
        """
        Resume an already-approved run by loading its saved validation data from
        the DB and running only the publisher step.

        Called by serv2 (api.py) after the user clicks Approve in the email.
        """
        bind_run_context(run_id)
        try:
            self._store.connect()

            vdata = self._store.get_agent_output(run_id, "qa_validator")
            if not vdata:
                log.error("orchestrator.no_validation_data_for_resume", run_id=run_id)
                raise ValueError(f"No qa_validator output in DB for run_id={run_id}")

            run_record = self._store.get_run(run_id)
            config = (run_record.get("config_snapshot") or {}) if run_record else {}

            state: PipelineState = {
                "run_id": run_id,
                "repo_url": config.get("repo_url", self._s.github_repo_url),
                "target_branch": config.get("target_branch", self._s.target_branch),
                "repo_analyst_data": None,
                "content_scout_data": None,
                "synthesis_data": None,
                "validation_data": vdata,
                "approval_status": ApprovalStatus.APPROVED.value,
                "publisher_data": None,
                "retry_count": 0,
                "error": None,
                "status": PipelineStatus.PUBLISHING.value,
            }

            self._update_status(run_id, PipelineStatus.PUBLISHING)
            result = await self._node_publish(state)
            if result.get("error"):
                log.error("orchestrator.publish_failed_on_resume", run_id=run_id, error=result["error"])
            else:
                log.info("orchestrator.publish_resumed_ok", run_id=run_id, pr=result.get("publisher_data", {}).get("pr_url"))
        finally:
            self._store.close()
            clear_run_context()

    async def run(self) -> None:
        """Execute one full pipeline run."""
        run_id = str(uuid.uuid4())
        bind_run_context(run_id)

        try:
            self._store.connect()
            self._store.initialise_schema()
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
                "repo_analyst_data": None,
                "content_scout_data": None,
                "synthesis_data": None,
                "validation_data": None,
                "approval_status": None,
                "publisher_data": None,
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
            clear_run_context()


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    configure_logging()
    orchestrator = Orchestrator()
    asyncio.run(orchestrator.run())
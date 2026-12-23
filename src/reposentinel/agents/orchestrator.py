"""Orchestrator — LangGraph DAG coordinating the full RepoSentinel v3 pipeline.

Architecture:
  load_memory → plan → analyze_repo → scout_content → synthesize → validate
  → await_approval → [webhook] → publish → update_memory → post_run_analyst → END
  handle_failure → post_run_analyst → END

Entry point: ``python -m reposentinel.agents.orchestrator``
"""

from __future__ import annotations

import asyncio
import sys
import traceback
import uuid
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from langgraph.graph import END, StateGraph

from reposentinel.agents.content_scout import ContentScoutAgent
from reposentinel.agents.memory_update import MemoryUpdateAgent
from reposentinel.agents.planner import PlannerAgent
from reposentinel.agents.post_run_analyst import PostRunAnalystAgent
from reposentinel.agents.publisher import PublisherAgent
from reposentinel.agents.qa_validator import QAValidatorAgent
from reposentinel.agents.repo_analyst import RepoAnalystAgent
from reposentinel.agents.synthesis_engine import SynthesisEngineAgent
from reposentinel.config.settings import get_settings
from reposentinel.schemas.core import (
    AgentContext,
    ApprovalStatus,
    PipelineStatus,
)
from reposentinel.schemas.pipeline_state import PipelineState
from reposentinel.services.email_gateway import EmailGateway
from reposentinel.services.github_client import GitHubClient
from reposentinel.services.memory_store import MemoryStore
from reposentinel.services.ml_scorer import MLScorer
from reposentinel.services.preflight import (
    check_github_auth,
    check_llm,
    github_token_warning,
    validate_settings,
)
from reposentinel.services.run_health import RunVerdict
from reposentinel.services.run_health import evaluate as evaluate_run_health
from reposentinel.services.startup_report import report_startup_failure
from reposentinel.services.state_store import StateStore
from reposentinel.utils.logging import (
    bind_run_context,
    clear_run_context,
    configure_logging,
    get_logger,
)
from reposentinel.utils.markdown_guard import rendered_urls
from reposentinel.utils.redact import register_secrets

log = get_logger(__name__)


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------


class Orchestrator:
    """Builds and runs the LangGraph DAG; owns agent and service lifecycle."""

    def __init__(self) -> None:
        self._s = get_settings()
        preflight = validate_settings(self._s)
        if not preflight.ok:
            raise RuntimeError(
                "Refusing to start — critical configuration is missing/invalid: "
                + "; ".join(preflight.critical_errors)
            )
        self._store = StateStore(self._s.database_url)
        self._memory = MemoryStore(self._s.database_url)
        self._gh = GitHubClient(self._s.github_pat, self._s.github_repo_url)
        check_github_auth(self._gh)
        self._email = EmailGateway(self._s, self._store)
        self._ml_scorer = MLScorer(self._store)

        # Agents
        self._planner = PlannerAgent(self._s, self._memory, self._store)
        self._repo_analyst = RepoAnalystAgent(
            self._gh, self._s, self._memory, state_store=self._store
        )
        self._content_scout = ContentScoutAgent(
            self._s, self._gh, self._memory, state_store=self._store
        )
        self._synthesis = SynthesisEngineAgent(self._s, self._gh, self._memory)
        self._qa_validator = QAValidatorAgent(self._s)
        self._publisher = PublisherAgent(self._s, self._gh)
        self._memory_update = MemoryUpdateAgent(self._memory, state_store=self._store)
        self._post_run_analyst = PostRunAnalystAgent(self._s, self._memory, self._store)

        # Wire state_store into agents that need DB logging
        for agent in (
            self._planner,
            self._repo_analyst,
            self._content_scout,
            self._synthesis,
            self._post_run_analyst,
        ):
            agent.set_state_store(self._store)

        self._app = self._build_graph()

    # ------------------------------------------------------------------
    # Graph construction
    # ------------------------------------------------------------------

    def _build_graph(self):
        workflow = StateGraph(PipelineState)

        workflow.add_node("load_memory", self._node_load_memory)
        workflow.add_node("plan", self._node_plan)
        workflow.add_node("analyze_repo", self._node_analyze_repo)
        workflow.add_node("scout_content", self._node_scout_content)
        workflow.add_node("synthesize", self._node_synthesize)
        workflow.add_node("validate", self._node_validate)
        workflow.add_node("await_approval", self._node_await_approval)
        workflow.add_node("post_run_analyst", self._node_post_run_analyst)
        workflow.add_node("handle_failure", self._node_handle_failure)

        workflow.set_entry_point("load_memory")
        workflow.add_edge("load_memory", "plan")
        workflow.add_edge("plan", "analyze_repo")
        # Stop at the node that failed. Carrying on with empty data is what
        # turned a dead API key into "QA validation failed, score 0.0".
        for node, next_node in (
            ("analyze_repo", "scout_content"),
            ("scout_content", "synthesize"),
            ("synthesize", "validate"),
        ):
            workflow.add_conditional_edges(
                node, self._route_on_error, {"continue": next_node, "fail": "handle_failure"}
            )

        workflow.add_conditional_edges(
            "validate",
            self._route_after_validation,
            {
                "approve": "await_approval",
                "retry": "synthesize",
                "fail": "handle_failure",
            },
        )

        # Publishing resumes in the API process: see publish_approved_run.
        workflow.add_edge("await_approval", END)

        workflow.add_edge("post_run_analyst", END)
        workflow.add_edge("handle_failure", "post_run_analyst")

        return workflow.compile()

    # ------------------------------------------------------------------
    # Nodes
    # ------------------------------------------------------------------

    async def _node_load_memory(self, state: PipelineState) -> dict:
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

    async def _node_plan(self, state: PipelineState) -> dict:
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

    async def _node_analyze_repo(self, state: PipelineState) -> dict:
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

    async def _node_scout_content(self, state: PipelineState) -> dict:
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

    async def _node_synthesize(self, state: PipelineState) -> dict:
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

    async def _node_await_approval(self, state: PipelineState) -> dict:
        # Write learnings before gating on human approval so memory accumulates
        # even if no one clicks Approve (webhook path may never fire).
        if self._s.memory_enabled:
            analyst_data = state.get("repo_analyst_data") or {}
            memory_payload = {
                "validation_data": state.get("validation_data") or {},
                "publisher_data": {},
                "content_scout_data": state.get("content_scout_data") or {},
                "improvement_plan": analyst_data.get("improvement_plan", []),
                "agent_timings_ms": state.get("agent_timings_ms", {}),
                "total_tokens": state.get("total_tokens", 0),
                "human_approved": None,
            }
            ctx = self._make_context(state, payload=memory_payload)
            try:
                await self._memory_update.execute(ctx)
                log.info("orchestrator.pre_approval_learnings_saved", run_id=state["run_id"])
            except Exception as exc:
                log.warning("orchestrator.pre_approval_learnings_failed", error=str(exc))

        vdata = state.get("validation_data") or {}
        quality_score = vdata.get("quality_score", 0.0)
        change_manifest = vdata.get("change_manifest", [])
        summary = {
            "change_count": len(vdata.get("generated_files", {})),
            "highlights": [e.get("summary", "") for e in change_manifest[:3]],
            "files": sorted(vdata.get("generated_files", {})),
            "linked_sites": self._linked_sites(vdata.get("generated_files", {})),
            "skipped": (state.get("synthesis_data") or {}).get("skipped_files", []),
            "total_tokens": state.get("total_tokens", 0),
        }
        self._update_status(state["run_id"], PipelineStatus.AWAITING_APPROVAL, "email_gateway")
        self._email.send_approval_email(state["run_id"], summary, quality_score)
        log.info(
            "pipeline.awaiting_human_approval",
            run_id=state["run_id"],
            ttl_hours=self._s.approval_ttl_hours,
        )
        return {"approval_status": ApprovalStatus.PENDING.value}

    @staticmethod
    def _linked_sites(files: dict[str, str]) -> list[str]:
        """External hosts the proposal links to, so an odd one stands out."""
        urls = {url for content in files.values() for url in rendered_urls(content)}
        return sorted({urlsplit(url).netloc or url for url in urls})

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

    async def _node_post_run_analyst(self, state: PipelineState) -> dict:
        # Health is independent of memory_enabled -- it's a diagnostic
        # record of this run, not a cross-run learning signal, and must be
        # recorded even when memory is off.
        health = self._record_run_health(state)
        # FAILED runs were already emailed by handle_failure.
        if health.verdict == RunVerdict.DEGRADED:
            self._email.send_degraded_notification(state["run_id"], health)

        if not self._s.memory_enabled:
            return {}
        vdata = state.get("validation_data") or {}
        payload = {
            "validation_data": vdata,
            "publisher_data": state.get("publisher_data") or {},
            "agent_timings_ms": state.get("agent_timings_ms", {}),
            "total_tokens": state.get("total_tokens", 0),
            "run_plan": state.get("run_plan"),
            "error": state.get("error"),
        }
        ctx = self._make_context(state, payload=payload)
        self._update_status(state["run_id"], PipelineStatus.POST_ANALYZING, "post_run_analyst")
        t0 = asyncio.get_event_loop().time()
        try:
            output = await self._post_run_analyst.execute(ctx)
            self._save_output(state["run_id"], output, {})
            elapsed = int((asyncio.get_event_loop().time() - t0) * 1000)
            log.info("orchestrator.post_run_analysis_done", run_id=state["run_id"])
            return {
                "post_run_analysis": output.data,
                "agent_timings_ms": {
                    **state.get("agent_timings_ms", {}),
                    "post_run_analyst": elapsed,
                },
            }
        except Exception as exc:
            log.warning("orchestrator.post_run_analyst_failed", error=str(exc))
            return {}
        finally:
            # POST_ANALYZING is a phase, not an outcome. Left as the last write
            # it hid whether a run had succeeded, and retention (which only
            # deletes finished runs) never matched these rows.
            outcome = state.get("status")
            if outcome in (PipelineStatus.COMPLETED.value, PipelineStatus.FAILED.value):
                self._update_status(state["run_id"], PipelineStatus(outcome))

    def _record_run_health(self, state: PipelineState):
        """Evaluate and persist this run's health verdict. Best-effort: a
        failure here must never take down post_run_analyst, which is
        itself the last-chance node that runs for every failed run too.
        """
        health = evaluate_run_health(dict(state))
        try:
            self._store.save_run_health(
                state["run_id"],
                verdict=health.verdict.value,
                signals=[s.model_dump() for s in health.signals],
            )
        except Exception as exc:
            log.warning("orchestrator.save_run_health_failed", error=str(exc))
        if not health.is_healthy:
            log.warning(
                "orchestrator.run_degraded",
                run_id=state["run_id"],
                verdict=health.verdict.value,
                signals=[s.name for s in health.signals],
            )
        return health

    async def _node_handle_failure(self, state: PipelineState) -> dict:
        # state["error"] is present (initialised to None) from the very first
        # state dict, so `state.get("error", "Unknown error")` never falls
        # back to the default — it always returns None when no node set an
        # error, which used to surface as a useless "error: null" in logs
        # and failure emails. `or` catches both the missing-key and None case.
        #
        # The QA-exhausted-retries path is the common case that lands here
        # with no exception at all (it's a routing decision, not a crash), so
        # build a real message from the validation data instead of guessing.
        error = state.get("error")
        if not error:
            vdata = state.get("validation_data") or {}
            error = (
                f"QA validation failed after {state.get('retry_count', 0)} retries "
                f"(quality_score={vdata.get('quality_score', 0.0)}, decision={vdata.get('decision', 'FAIL')})"
            )
        log.error("pipeline.failed", run_id=state["run_id"], error=error)
        self._update_status(state["run_id"], PipelineStatus.FAILED, error_log=error)
        self._email.send_failure_notification(state["run_id"], error)
        return {"status": PipelineStatus.FAILED.value, "error": error}

    # ------------------------------------------------------------------
    # Routing
    # ------------------------------------------------------------------

    @staticmethod
    def _route_on_error(state: PipelineState) -> str:
        return "fail" if state.get("error") else "continue"

    def _route_after_validation(self, state: PipelineState) -> str:
        if state.get("error"):
            return "fail"
        vdata = state.get("validation_data") or {}
        decision = vdata.get("decision", "FAIL")
        retry_count = state.get("retry_count", 0)
        if decision == "PASS":
            return "approve"
        if retry_count < self._s.max_retries:
            log.info("pipeline.retrying_synthesis", run_id=state["run_id"], retry=retry_count + 1)
            return "retry"
        return "fail"

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _make_context(
        self,
        state: PipelineState,
        payload: dict[str, Any] | None = None,
        prior_knowledge: dict[str, Any] | None = None,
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
        current_agent: str | None = None,
        error_log: str | None = None,
    ) -> None:
        try:
            self._store.update_run_status(run_id, status, current_agent, error_log)
        except Exception as exc:
            log.warning("orchestrator.state_store_update_failed", error=str(exc))
        # Best-effort forensic trail: independent of update_run_status above
        # so a transition still gets recorded even if that call just failed.
        self._store.log_event(
            run_id,
            "status_transition",
            {"status": status.value, "current_agent": current_agent, "error_log": error_log},
        )

    def _save_output(self, run_id: str, output, input_payload, total_tokens: int = 0) -> None:
        try:
            self._store.save_agent_output(
                run_id=run_id,
                agent_name=output.agent_name,
                output=output.data,
                execution_time_ms=output.execution_time_ms or 0,
                input_payload=input_payload,
                total_tokens=total_tokens or getattr(output, "total_tokens", 0),
                cost_usd=getattr(output, "cost_usd", 0.0),
            )
        except Exception as exc:
            log.warning("orchestrator.save_output_failed", error=str(exc))
        self._check_budget(run_id)

    def _check_budget(self, run_id: str) -> None:
        """Warn-only budget check: settings.token_budget_per_run has been
        configured and silently unenforced since it was added -- total_tokens
        was always 0, so there was never anything to compare against. This
        does not abort the run; the goal for now is visibility, not a hard
        cutoff that could kill a run over an estimate. Revisit as a hard
        stop once real numbers have been observed for a few weeks.
        """
        try:
            spent = self._store.sum_tokens_for_run(run_id)
        except Exception as exc:
            log.warning("orchestrator.budget_check_failed", error=str(exc))
            return
        budget = self._s.token_budget_per_run
        if budget > 0 and spent > budget:
            log.warning(
                "orchestrator.budget_exceeded",
                run_id=run_id,
                spent_tokens=spent,
                budget_tokens=budget,
            )

    def _error_state(self, state: PipelineState, exc: Exception) -> dict:
        tb = traceback.format_exc()
        log.error("pipeline.node_error", run_id=state["run_id"], error=str(exc), traceback=tb)
        self._store.log_event(
            state["run_id"],
            "node_error",
            {"error": f"{type(exc).__name__}: {exc}", "traceback": tb},
        )
        return {"error": f"{type(exc).__name__}: {exc}", "status": "FAILED"}

    def _prepare_connections(
        self,
        run_id: str | None = None,
        config_snapshot: dict[str, Any] | None = None,
    ) -> None:
        """Open DB connections, init schemas, create the run row, run cleanup, load ML scorer.

        ``create_run`` happens as early as possible (right after the schema
        is ready) so the run has a real pipeline_runs row before anything
        that can fail — cleanup, ML scorer load — runs. Every other write
        for this run (including log_event/pipeline_events) is FK'd to that
        row, so creating it late meant any failure before it landed left
        nothing in the database to debug from.

        Retention cleanup is housekeeping, not a precondition for the run —
        it must never be able to take the whole pipeline down. Schema FKs
        now cascade (see StateStore._CASCADE_MIGRATION), but this stays
        defensive in case retention ever fails for an unrelated reason
        (e.g. a transient connection drop).
        """
        self._store.connect()
        self._store.initialise_schema()
        self._memory.connect()
        self._memory.initialise_schema()
        if run_id is not None:
            self._store.create_run(run_id, config_snapshot=config_snapshot or {})
        try:
            self._store.cleanup_old_records(
                log_retention_days=self._s.log_retention_days,
                search_retention_days=self._s.search_retention_days,
            )
        except Exception as exc:
            log.warning("orchestrator.cleanup_failed", error=str(exc))
        self._ml_scorer.load_from_db()
        self._content_scout.set_ml_scorer(self._ml_scorer)

    # ------------------------------------------------------------------
    # Public entry points
    # ------------------------------------------------------------------

    def _mark_approved(self, run_id: str) -> None:
        if not self._s.memory_enabled:
            return
        try:
            self._memory.mark_human_approved(run_id)
        except Exception as exc:
            log.warning("orchestrator.mark_approved_failed", error=str(exc))

    def send_startup_warnings(self) -> None:
        """Email problems that do not stop this run but will stop a later one."""
        warning = github_token_warning(self._gh)
        if warning:
            log.warning("preflight.github_token_expiring", detail=warning)
            self._email.send_warning("GitHub token expires soon", [warning])

    async def publish_approved_run(self, run_id: str) -> None:
        """Resume an approved run: publish, then post_run_analyst."""
        bind_run_context(run_id)
        try:
            self._prepare_connections()

            vdata = self._store.get_agent_output(run_id, "qa_validator")
            if not vdata:
                raise ValueError(f"No qa_validator output in DB for run_id={run_id}")

            run_record = self._store.get_run(run_id)
            config = (run_record.get("config_snapshot") or {}) if run_record else {}
            analyst_data = self._store.get_agent_output(run_id, "repo_analyst") or {}
            scout_data = self._store.get_agent_output(run_id, "content_scout") or {}
            planner_data = self._store.get_agent_output(run_id, "planner") or {}
            # The stored QA output has no change_manifest (see _node_validate);
            # without it the PR's change table and the run metrics were empty.
            synthesis_data = self._store.get_agent_output(run_id, "synthesis_engine") or {}
            vdata = {**vdata, "change_manifest": synthesis_data.get("change_manifest", [])}

            state: PipelineState = {
                "run_id": run_id,
                "repo_url": config.get("repo_url", self._s.github_repo_url),
                "target_branch": config.get("target_branch", self._s.target_branch),
                "prior_knowledge": {},
                "run_plan": planner_data,
                "repo_analyst_data": analyst_data,
                "content_scout_data": scout_data,
                "synthesis_data": synthesis_data,
                "validation_data": vdata,
                "approval_status": ApprovalStatus.APPROVED.value,
                "publisher_data": None,
                "post_run_analysis": None,
                "agent_timings_ms": {},
                "total_tokens": self._store.sum_tokens_for_run(run_id),
                "retry_count": 0,
                "error": None,
                "status": PipelineStatus.PUBLISHING.value,
            }

            self._update_status(run_id, PipelineStatus.PUBLISHING)
            result = await self._node_publish(state)
            if result.get("error"):
                log.error(
                    "orchestrator.publish_failed_on_resume", run_id=run_id, error=result["error"]
                )
                state = {**state, **result}  # type: ignore[typeddict-item]
                state = {**state, **await self._node_handle_failure(state)}  # type: ignore[typeddict-item]
                await self._node_post_run_analyst(state)
            else:
                state = {**state, **result}
                # Learnings were stored before the approval email; writing them
                # again here would count every topic and source twice.
                self._mark_approved(run_id)
                await self._node_post_run_analyst(state)
                log.info(
                    "orchestrator.publish_resumed_ok",
                    run_id=run_id,
                    pr=result.get("publisher_data", {}).get("pr_url"),
                )
        finally:
            self._store.close()
            self._memory.close()
            clear_run_context()

    async def run(self) -> bool:
        """Execute one full pipeline run. Returns False if it failed."""
        run_id = str(uuid.uuid4())
        bind_run_context(run_id)

        try:
            self._prepare_connections(
                run_id,
                config_snapshot={
                    "repo_url": self._s.github_repo_url,
                    "target_branch": self._s.target_branch,
                    "model": self._s.model_name,
                    "quality_threshold": self._s.quality_threshold,
                    "started_at": datetime.utcnow().isoformat(),
                },
            )

            initial_state: PipelineState = {
                "run_id": run_id,
                "repo_url": self._s.github_repo_url,
                "target_branch": self._s.target_branch,
                "prior_knowledge": None,
                "run_plan": None,
                "repo_analyst_data": None,
                "content_scout_data": None,
                "synthesis_data": None,
                "validation_data": None,
                "approval_status": None,
                "publisher_data": None,
                "post_run_analysis": None,
                "agent_timings_ms": {},
                "total_tokens": 0,
                "retry_count": 0,
                "error": None,
                "status": PipelineStatus.INITIALIZED.value,
            }

            log.info("pipeline.started", run_id=run_id, repo=self._s.github_repo_url)

            final_state = await asyncio.wait_for(
                self._app.ainvoke(initial_state),
                timeout=self._s.global_timeout_minutes * 60,
            )
            return final_state.get("status") != PipelineStatus.FAILED.value

        except TimeoutError:
            log.error("pipeline.timeout", run_id=run_id)
            self._update_status(run_id, PipelineStatus.FAILED, error_log="Global timeout exceeded")
            self._email.send_failure_notification(run_id, "Pipeline timed out")
            return False
        except Exception as exc:
            tb = traceback.format_exc()
            log.error("pipeline.unhandled_error", run_id=run_id, error=str(exc), traceback=tb)
            self._update_status(run_id, PipelineStatus.FAILED, error_log=str(exc))
            self._store.log_event(run_id, "unhandled_error", {"error": str(exc), "traceback": tb})
            self._email.send_failure_notification(run_id, str(exc))
            return False
        finally:
            self._store.close()
            self._memory.close()
            clear_run_context()


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------


def main() -> int:
    """Run once; the exit code tells the scheduler whether it worked."""
    configure_logging()
    settings = get_settings()
    register_secrets(settings.secret_values())
    try:
        orchestrator = Orchestrator()
        check_llm(settings)
    except Exception as exc:
        report_startup_failure(settings, str(exc))
        return 1
    orchestrator.send_startup_warnings()
    return 0 if asyncio.run(orchestrator.run()) else 1


if __name__ == "__main__":
    sys.exit(main())

"""Run persistence, events and connection setup shared by the pipeline nodes."""

from __future__ import annotations

import traceback
from abc import ABC, abstractmethod
from typing import Any

from reposentinel.agents.content_scout import ContentScoutAgent
from reposentinel.agents.pipeline_log import log
from reposentinel.config.settings import Settings
from reposentinel.schemas.core import AgentContext, AgentOutput, PipelineStatus
from reposentinel.schemas.pipeline_state import NodeUpdate, PipelineState
from reposentinel.services.memory_store import MemoryStore
from reposentinel.services.ml_scorer import MLScorer
from reposentinel.services.state_store import StateStore


class RunSupport(ABC):
    """State the orchestrator owns, and the helpers every node uses."""

    _s: Settings
    _store: StateStore
    _memory: MemoryStore
    _ml_scorer: MLScorer
    _content_scout: ContentScoutAgent

    @abstractmethod
    def _check_budget(self, run_id: str) -> None:
        """Warn when the run has spent more tokens than budgeted."""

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

    def _save_output(
        self,
        run_id: str,
        output: AgentOutput,
        input_payload: dict[str, Any],
        total_tokens: int = 0,
    ) -> None:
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

    def _error_state(self, state: PipelineState, exc: Exception) -> NodeUpdate:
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

"""Publishing after a human approves a run (called by the API process)."""

from __future__ import annotations

from reposentinel.agents.closing_nodes import ClosingNodes
from reposentinel.agents.pipeline_log import log
from reposentinel.schemas.core import ApprovalStatus, PipelineStatus
from reposentinel.schemas.pipeline_state import PipelineState
from reposentinel.utils.logging import bind_run_context, clear_run_context


class PublishResume(ClosingNodes):
    """Resume an approved run from the outputs stored in the database."""

    def _mark_approved(self, run_id: str) -> None:
        if not self._s.memory_enabled:
            return
        try:
            self._memory.mark_human_approved(run_id)
        except Exception as exc:
            log.warning("orchestrator.mark_approved_failed", error=str(exc))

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
                state = {**state, **result}
                state = {**state, **await self._node_handle_failure(state)}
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
                    pr=(result.get("publisher_data") or {}).get("pr_url"),
                )
        finally:
            self._store.close()
            self._memory.close()
            clear_run_context()

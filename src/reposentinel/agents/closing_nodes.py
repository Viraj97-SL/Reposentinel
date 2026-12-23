"""Pipeline nodes for approval, publishing, run health and failure."""

from __future__ import annotations

import asyncio
from urllib.parse import urlsplit

from reposentinel.agents.memory_update import MemoryUpdateAgent
from reposentinel.agents.pipeline_log import log
from reposentinel.agents.post_run_analyst import PostRunAnalystAgent
from reposentinel.agents.publisher import PublisherAgent
from reposentinel.agents.run_support import RunSupport
from reposentinel.schemas.core import ApprovalStatus, PipelineStatus
from reposentinel.schemas.pipeline_state import NodeUpdate, PipelineState
from reposentinel.services.email_gateway import EmailGateway
from reposentinel.services.run_health import RunHealth, RunVerdict
from reposentinel.services.run_health import evaluate as evaluate_run_health
from reposentinel.utils.markdown_guard import rendered_urls


class ClosingNodes(RunSupport):
    """Nodes that run once the content has been validated, or a step failed."""

    _email: EmailGateway
    _memory_update: MemoryUpdateAgent
    _publisher: PublisherAgent
    _post_run_analyst: PostRunAnalystAgent

    async def _node_await_approval(self, state: PipelineState) -> NodeUpdate:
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

    async def _node_publish(self, state: PipelineState) -> NodeUpdate:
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

    async def _node_post_run_analyst(self, state: PipelineState) -> NodeUpdate:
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

    def _record_run_health(self, state: PipelineState) -> RunHealth:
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

    async def _node_handle_failure(self, state: PipelineState) -> NodeUpdate:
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

"""Orchestrator — LangGraph DAG coordinating the full RepoSentinel v3 pipeline.

Architecture:
  load_memory → plan → analyze_repo → scout_content → synthesize → validate
  → await_approval → [webhook] → publish → update_memory → post_run_analyst → END
  handle_failure → post_run_analyst → END

Modules: pipeline_graph (wiring), analysis_nodes, closing_nodes, publish_resume,
run_support (persistence and events). This module builds, runs and starts it.

Entry point: ``python -m reposentinel.agents.orchestrator``
"""

from __future__ import annotations

import asyncio
import sys
import traceback
import uuid
from datetime import UTC, datetime

from reposentinel.agents.content_scout import ContentScoutAgent
from reposentinel.agents.memory_update import MemoryUpdateAgent
from reposentinel.agents.pipeline_graph import PipelineGraph
from reposentinel.agents.plan_run import PlanRuns
from reposentinel.agents.planner import PlannerAgent
from reposentinel.agents.post_run_analyst import PostRunAnalystAgent
from reposentinel.agents.publish_resume import PublishResume
from reposentinel.agents.publisher import PublisherAgent
from reposentinel.agents.qa_validator import QAValidatorAgent
from reposentinel.agents.repo_analyst import RepoAnalystAgent
from reposentinel.agents.synthesis_engine import SynthesisEngineAgent
from reposentinel.config.settings import Settings, get_settings
from reposentinel.schemas.core import PipelineStatus
from reposentinel.schemas.pipeline_state import PipelineState
from reposentinel.services.email_gateway import EmailGateway
from reposentinel.services.github_client import connect
from reposentinel.services.key_check import run_key_check
from reposentinel.services.memory_store import MemoryStore
from reposentinel.services.ml_scorer import MLScorer
from reposentinel.services.preflight import (
    check_github_auth,
    check_llm,
    github_token_warning,
    validate_settings,
)
from reposentinel.services.startup_report import report_plan_failure, report_startup_failure
from reposentinel.services.state_store import StateStore
from reposentinel.utils.logging import (
    bind_run_context,
    clear_run_context,
    configure_logging,
    get_logger,
)
from reposentinel.utils.redact import register_secrets

log = get_logger(__name__)

_WEDNESDAY = 2


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------


class Orchestrator(PipelineGraph, PublishResume, PlanRuns):
    """Builds and runs the pipeline; owns agent and service lifecycle."""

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
        self._gh = connect(self._s)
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

    def send_startup_warnings(self) -> None:
        """Email problems that do not stop this run but will stop a later one."""
        warning = github_token_warning(self._gh)
        if warning:
            log.warning("preflight.github_token_expiring", detail=warning)
            self._email.send_warning("GitHub token expires soon", [warning])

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
            status: str | None = final_state.get("status")
            return status != PipelineStatus.FAILED.value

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


def is_check_day(run_mode: str, now: datetime) -> bool:
    """Wednesday starts only check the keys (SPEC-002, FR-1)."""
    return run_mode == "check" or (run_mode == "auto" and now.weekday() == _WEDNESDAY)


def plan_next_lesson(settings: Settings) -> None:
    """Never raises: the key check is done, and its result stands (SPEC-006, FR-13)."""
    try:
        asyncio.run(Orchestrator().plan_lesson())
    except Exception as exc:
        log.exception("plan_run.not_started")
        try:
            report_plan_failure(settings, f"{type(exc).__name__}: {exc}")
        except Exception as failed:
            log.error("plan_run.report_failed", error=str(failed)[:300])


def main() -> int:
    """Run once; the exit code tells the scheduler whether it worked."""
    configure_logging()
    settings = get_settings()
    register_secrets(settings.secret_values())
    if is_check_day(settings.run_mode, datetime.now(UTC)):
        exit_code = 0 if run_key_check(settings) else 1
        # A check by hand (RUN_MODE=check) costs no plan.
        if settings.run_mode == "auto" and settings.uses_lesson_plans:
            plan_next_lesson(settings)
        return exit_code
    try:
        orchestrator = Orchestrator()
        check_llm(settings)
    except Exception as exc:
        report_startup_failure(settings, str(exc))
        return 1
    orchestrator.send_startup_warnings()
    is_v2 = settings.workflow_version == "v2"
    return 0 if asyncio.run(orchestrator.run_lesson() if is_v2 else orchestrator.run()) else 1


if __name__ == "__main__":
    sys.exit(main())

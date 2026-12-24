"""Run the v2 lesson workflow with real services (SPEC-001, FR-14)."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from reposentinel.agents.analysis_nodes import AnalysisNodes
from reposentinel.agents.lesson_health import (
    call_signals,
    claim_signals,
    notebook_signals,
    plan_signals,
    recheck_signals,
    stored_plan_signals,
)
from reposentinel.agents.lesson_learning import LEARN_TIMEOUT_SECONDS, Learner
from reposentinel.agents.memory_sync import SYNC_TIMEOUT_SECONDS, read_pr_state, sync_memory
from reposentinel.agents.pipeline_log import log
from reposentinel.curriculum.homes import load_curriculum
from reposentinel.curriculum.models import PlacedOrder
from reposentinel.curriculum.outdated import load_rules
from reposentinel.lessons.claim_review import review_claims
from reposentinel.lessons.claim_tests import ClaimTests
from reposentinel.lessons.draft_pr import DraftPR
from reposentinel.lessons.hub import read_hub
from reposentinel.lessons.llm import BudgetedLLM, LessonLLM
from reposentinel.lessons.models import ExecutionReport, LessonDraft, ResearchNotes
from reposentinel.lessons.progress import LessonProgress
from reposentinel.lessons.recheck import Recheck
from reposentinel.lessons.repairs import RETRY_AFTER_DAYS, Repairs
from reposentinel.lessons.researcher import research
from reposentinel.lessons.resume import SavedLesson
from reposentinel.lessons.reviewer import review
from reposentinel.lessons.rule_model import RULE_TOKEN_LIMIT, RuleModel
from reposentinel.lessons.rules import Rule
from reposentinel.lessons.runner import wait_for_run
from reposentinel.lessons.sources import SourceFinder, WebSourceFinder
from reposentinel.lessons.workflow import LessonWorkflow
from reposentinel.schemas.core import LLMUsage, PipelineStatus
from reposentinel.schemas.pipeline_state import PipelineState
from reposentinel.services.email_gateway import EmailGateway
from reposentinel.services.github_client import GitHubClient
from reposentinel.services.lesson_calls import LessonCallLog, ModelCall
from reposentinel.services.lesson_checks import LessonChecks
from reposentinel.services.lesson_memory import LessonMemory
from reposentinel.services.lesson_plans import LessonPlans
from reposentinel.services.run_health import HealthSignal, evaluate_lesson
from reposentinel.services.state_store import connect_with_retry
from reposentinel.utils.logging import bind_run_context, clear_run_context

_TREND_LIMIT = 8
_TREND_CHARS = 300
_DEFAULT_TRENDS = ("new AI engineering techniques", "new machine learning engineering practice")
_STATUS = {
    "reading the repository": PipelineStatus.ANALYZING,
    "choosing a lesson": PipelineStatus.PLANNING,
    "researching": PipelineStatus.SCOUTING,
    "writing": PipelineStatus.SYNTHESIZING,
    "revising": PipelineStatus.SYNTHESIZING,
    "repairing": PipelineStatus.SYNTHESIZING,
    "reviewing": PipelineStatus.VALIDATING,
    "writing claim tests": PipelineStatus.VALIDATING,
    "running the notebook": PipelineStatus.VALIDATING,
    "checking the claims for the reader": PipelineStatus.VALIDATING,
    "opening the pull request": PipelineStatus.PUBLISHING,
    "asking for review": PipelineStatus.PUBLISHING,
}


async def find_trends(finder: SourceFinder, plan: dict[str, Any]) -> str:
    """Titles and first lines of recent sources on the planner's focus areas."""
    queries = [str(area)[:120] for area in plan.get("focus_areas") or []][:3]
    found = await finder.find(queries or _DEFAULT_TRENDS, _TREND_LIMIT)
    return "\n".join(f"- {s.title}: {' '.join(s.text.split())[:_TREND_CHARS]}" for s in found)


def lesson_record(progress: LessonProgress, usage: LLMUsage) -> dict[str, Any]:
    """The stored evidence for one lesson (NFR-4)."""
    notes = progress.notes
    order = progress.placed.model_dump(mode="json") if progress.placed else None
    if order is not None:
        # Read back by ``StateStore.recent_fixes``.
        order = {**order, "fixes": sorted({f.rule_id for f in progress.fixes})}
        order = {**order, "rules": [rule.id for rule in progress.rules]}
        # Read back by ``LessonChecks``: the notes are not kept.
        order["versions"] = {p.technology: p.version for p in notes.official} if notes else {}
    return {
        "status": "ready" if progress.ready else "stopped",
        "pr_number": progress.pr_number,
        "work_order": order,
        "sources": [{"url": s.url, "title": s.title} for s in notes.sources] if notes else [],
        "review": progress.review.model_dump(mode="json") if progress.review else None,
        "execution": progress.execution.model_dump(mode="json") if progress.execution else None,
        "total_tokens": usage.total_tokens,
        "cost_usd": usage.cost_usd,
        "error": progress.error,
        # Empty: there is a pull request, but its commit is not known.
        "bot_commit": progress.head_sha or ("" if progress.pr_number else None),
    }


class LessonRuns(AnalysisNodes):
    """The v2 run: planner, then one lesson, then one email."""

    _gh: GitHubClient
    _email: EmailGateway

    async def run_lesson(self) -> bool:
        """Execute one v2 run. Returns False if no lesson is ready."""
        run_id = str(uuid.uuid4())
        bind_run_context(run_id)
        deadline = time.monotonic() + self._s.global_timeout_minutes * 60
        calls = self._call_log(run_id)
        llm = BudgetedLLM(self._s, self._s.lesson_token_limit, deadline, record=calls.add_call)
        saved: SavedLesson | None = None
        is_started = False
        signals: list[HealthSignal] = []
        try:
            self._prepare_connections(run_id, self._lesson_config())
            # Before the planner reads memory.
            signals = await self._sync_memory(run_id, deadline)

            def add_rule_call(call: ModelCall) -> None:
                """These calls have a limit of their own, and count for the run's too (NFR-1)."""
                calls.add_call(call)
                llm.usage = llm.usage + call.usage

            signals = [*signals, *await self._learn(deadline, add_rule_call)]
            rules, rule_signals = self._approved_rules()
            signals = [*signals, *rule_signals]
            saved = self._saved_lesson()
            plan: dict[str, Any] = {}
            if saved is None:
                plan, planner_tokens, planner_signals = await self._plan_for_lesson(
                    run_id, deadline, calls
                )
                llm.usage = llm.usage + LLMUsage(total_tokens=planner_tokens)
                signals = [*signals, *planner_signals]
            workflow = self._lesson_workflow(
                run_id,
                llm,
                plan,
                deadline,
                saved,
                rules,
                keep_rejected=lambda draft, reason: calls.add_rejected_draft(
                    draft.path, draft.content, reason
                ),
            )
            left = max(deadline - time.monotonic(), 1.0)
            is_started = True
            progress = await workflow.run(json.dumps(plan), left)
            signals = [*signals, *await self._calls_stored(calls)]
            return self._finish_lesson(run_id, progress, llm.usage, signals)
        except Exception as exc:
            log.exception("lesson_run.failed")
            if saved is not None and not is_started:
                self._save_lesson(run_id, saved)
            error = f"{type(exc).__name__}: {exc}"
            self._update_status(run_id, PipelineStatus.FAILED, error_log=error)
            signals = [*signals, *await self._calls_stored(calls)]
            self._record_health(run_id, error, signals)
            self._email.send_failure_notification(run_id, error)
            return False
        finally:
            self._store.close()
            self._memory.close()
            clear_run_context()

    def _call_log(self, run_id: str) -> LessonCallLog:
        url = self._s.database_url
        return LessonCallLog(run_id, self._s.code_version, lambda: connect_with_retry(url))

    async def _calls_stored(self, calls: LessonCallLog) -> list[HealthSignal]:
        """Wait for the last model calls to be stored, and say what is missing."""
        return call_signals(await asyncio.to_thread(calls.finish))

    async def _sync_memory(self, run_id: str, deadline: float) -> list[HealthSignal]:
        """Remember the lessons a person has merged. A problem never stops this run."""
        if not self._s.memory_enabled:
            return []
        failures = await sync_memory(
            self._store,
            self._memory,
            lambda number: read_pr_state(self._gh.repo, number),
            self._s.github_repo_url,
            min(SYNC_TIMEOUT_SECONDS, deadline - time.monotonic()),
        )
        if not failures:
            return []
        self._store.log_event(run_id, "memory_sync_failed", {"errors": failures})
        return [HealthSignal(name="memory_sync_failed", detail="; ".join(failures)[:1000])]

    async def _learn(
        self, deadline: float, record: Callable[[ModelCall], None]
    ) -> list[HealthSignal]:
        """Corrections and new rules (SPEC-006). A problem never stops this run."""
        if not self._s.memory_enabled:
            return []
        learner = Learner(
            LessonMemory(self._store),
            self._email,
            lambda: self._gh.repo,
            lambda used: RuleModel(self._s, RULE_TOKEN_LIMIT - used, record=record),
            self._s.github_repo_url,
        )
        return await learner.run(min(LEARN_TIMEOUT_SECONDS, deadline - time.monotonic()))

    def _approved_rules(self) -> tuple[tuple[Rule, ...], list[HealthSignal]]:
        if not self._s.memory_enabled:
            return (), []
        try:
            return LessonMemory(self._store).active_rules(self._s.github_repo_url), []
        except Exception as exc:
            log.error("lesson_run.rules_not_read", error=str(exc)[:300])
            detail = f"the lesson was written without them: {type(exc).__name__}: {exc}"
            return (), [HealthSignal(name="rules_not_read", detail=detail[:1000])]

    def _record_health(self, run_id: str, error: str | None, signals: list[HealthSignal]) -> None:
        """One verdict per run. Failing to store it never changes the run's result."""
        health = evaluate_lesson(error, signals)
        try:
            self._store.save_run_health(
                run_id, health.verdict.value, [s.model_dump() for s in health.signals]
            )
        except Exception as exc:
            log.error("lesson_run.health_save_failed", error=str(exc)[:300])

    def _saved_lesson(self) -> SavedLesson | None:
        """A lesson that an earlier run could not finish. A problem here costs only time."""
        try:
            found = self._store.take_lesson_progress()
            saved = SavedLesson.model_validate(found) if found else None
        except Exception as exc:
            log.warning("lesson_run.saved_lesson_unusable", error=str(exc)[:300])
            return None
        if saved is not None and saved.is_too_old:
            log.warning("lesson_run.saved_lesson_too_old", saved_at=saved.saved_at.isoformat())
            return None
        return saved

    def _save_lesson(self, run_id: str, saved: SavedLesson | None) -> None:
        try:
            self._store.save_lesson_progress(run_id, saved.model_dump_json() if saved else None)
        except Exception as exc:
            log.warning("lesson_run.save_steps_failed", error=str(exc)[:300])

    def _lesson_config(self) -> dict[str, Any]:
        return {
            "workflow": "v2",
            "repo_url": self._s.github_repo_url,
            "target_branch": self._s.target_branch,
            "model": self._s.model_name,
            "token_limit": self._s.lesson_token_limit,
            "started_at": datetime.now(UTC).isoformat(),
        }

    async def _plan_for_lesson(
        self, run_id: str, deadline: float, calls: LessonCallLog
    ) -> tuple[dict[str, Any], int, list[HealthSignal]]:
        """The plan, its tokens and what went wrong with it, within the run's time."""
        self._planner.record_call = calls.add_call
        plan, tokens = await asyncio.wait_for(
            self._lesson_plan(run_id), deadline - time.monotonic()
        )
        # Without memory there is no planner, by choice.
        return plan, tokens, plan_signals(plan) if self._s.memory_enabled else []

    async def _lesson_plan(self, run_id: str) -> tuple[dict[str, Any], int]:
        """The planner's focus and the tokens it used. A lesson is possible without it."""
        state: PipelineState = {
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
            "status": PipelineStatus.PLANNING.value,
        }
        state = {**state, **await self._node_load_memory(state)}
        update = await self._node_plan(state)
        plan = update.get("run_plan") or {}
        if not plan:
            self._store.log_event(run_id, "planner_unavailable", {})
        return plan, int(update.get("total_tokens", 0))

    def _lesson_workflow(
        self,
        run_id: str,
        llm: BudgetedLLM,
        plan: dict[str, Any],
        deadline: float,
        saved: SavedLesson | None = None,
        rules: tuple[Rule, ...] = (),
        keep_rejected: Callable[[LessonDraft, str], None] = lambda draft, reason: None,
    ) -> LessonWorkflow:
        repo, branch = self._gh.repo, self._s.target_branch
        curriculum = load_curriculum()
        finder = WebSourceFinder(self._s)
        has_claim_tests = self._s.claim_tests == "on"
        has_advice = self._s.claim_advice == "on" and self._s.lesson_reviewer == "scores"

        async def notes_for(model: LessonLLM, placed: PlacedOrder) -> ResearchNotes:
            return await research(model, finder, placed)

        async def run_notebook(head: str, path: str) -> ExecutionReport:
            return await wait_for_run(
                repo,
                head,
                path,
                deadline,
                time.monotonic,
                asyncio.sleep,
                has_claim_tests=has_claim_tests,
            )

        def on_step(step: str) -> None:
            llm.step = step
            self._update_status(run_id, _STATUS.get(step, PipelineStatus.ANALYZING), step)

        return LessonWorkflow(
            llm=llm,
            usage=lambda: llm.usage,
            curriculum=curriculum,
            snapshot=lambda: read_hub(repo, branch),
            trends=lambda: find_trends(finder, plan),
            research=notes_for,
            review=review_claims if self._s.lesson_reviewer == "claims" else review,
            publisher=DraftPR(repo, branch, curriculum),
            run_notebook=run_notebook,
            save=lambda steps: self._save_lesson(run_id, steps),
            saved=saved,
            repairs=self._repairs(),
            rules=rules,
            recheck=self._recheck(finder),
            on_step=on_step,
            keep_rejected=keep_rejected,
            claim_tests=ClaimTests(self._s.lesson_token_limit, deadline)
            if has_claim_tests
            else None,
            plans=LessonPlans(self._store, self._s.github_repo_url)
            if self._s.uses_lesson_plans
            else None,
            claim_advice=review_claims if has_advice else None,
        )

    def _repairs(self) -> Repairs | None:
        mode = self._s.outdated_lessons
        if mode == "off":
            return None
        return Repairs(
            rules=load_rules(),
            today=datetime.now(UTC).date(),
            tried=self._store.recent_fixes(RETRY_AFTER_DAYS) if mode == "fix" else (),
            is_fixing=mode == "fix",
        )

    def _recheck(self, finder: SourceFinder) -> Recheck | None:
        mode = self._s.lesson_recheck
        if mode == "off":
            return None
        return Recheck(
            store=LessonChecks(self._store, self._s.github_repo_url),
            latest=finder.latest_version,
            today=datetime.now(UTC).date(),
            is_fixing=mode == "fix",
        )

    def _finish_lesson(
        self,
        run_id: str,
        progress: LessonProgress,
        usage: LLMUsage,
        signals: list[HealthSignal],
    ) -> bool:
        """Store the evidence, send exactly one email, then record the run's health."""
        signals = [
            *signals,
            *notebook_signals(progress),
            *recheck_signals(progress),
            *claim_signals(progress),
            *stored_plan_signals(progress),
        ]
        try:
            self._store.save_lesson_run(run_id, lesson_record(progress, usage))
        except Exception as exc:
            log.error("lesson_run.save_failed", error=str(exc))
            self._store.log_event(run_id, "lesson_save_failed", {"error": str(exc)})
            signals = [*signals, HealthSignal(name="lesson_record_not_saved", detail=str(exc))]
        if not progress.ready or progress.placed is None:
            error = progress.error or "the lesson did not finish"
            if progress.pr_number:
                error += f" (draft PR #{progress.pr_number})"
            self._update_status(run_id, PipelineStatus.FAILED, progress.step, error)
            self._record_health(run_id, error, signals)
            if progress.outdated:
                lines = "\n".join(progress.outdated)
                error += f"\n\nOutdated code found, or lessons to re-check:\n{lines}"
            if progress.plan_note:
                error += f"\n\n{progress.plan_note}"
            self._email.send_failure_notification(run_id, error)
            return False
        self._update_status(run_id, PipelineStatus.COMPLETED)
        url = f"https://github.com/{self._s.github_repo_name}/pull/{progress.pr_number}"
        tested = progress.execution.outcome.value if progress.execution else "not a notebook"
        title = progress.placed.order.title
        more = {"plan_note": progress.plan_note} if progress.plan_note else {}
        if not self._email.send_lesson_ready(title, url, tested, progress.outdated, **more):
            self._store.log_event(run_id, "lesson_email_failed", {"pr_url": url})
            signals = [*signals, HealthSignal(name="email_not_sent", detail=url)]
        self._record_health(run_id, None, signals)
        return True

"""Wednesday's plan of the next lesson, after the key check (SPEC-006, FR-11, FR-13).

It has a run row of its own, so it cannot change what the key check stored. Sunday's run
works without a plan, so every failure ends here: stored, sent by email, and not raised.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid

from reposentinel.agents.lesson_run import LessonRuns, find_trends
from reposentinel.agents.pipeline_log import log
from reposentinel.curriculum.homes import load_curriculum
from reposentinel.curriculum.models import PlacedOrder
from reposentinel.curriculum.refusals import refusal
from reposentinel.lessons.draft_pr import DraftPR
from reposentinel.lessons.hub import read_hub
from reposentinel.lessons.lesson_plan import LessonPlan, PlanStatus, choose_lesson, read_shelf
from reposentinel.lessons.llm import BudgetedLLM
from reposentinel.lessons.models import LessonStoppedError
from reposentinel.lessons.sources import WebSourceFinder
from reposentinel.schemas.core import LLMUsage, PipelineStatus
from reposentinel.services.lesson_calls import LessonCallLog
from reposentinel.services.lesson_memory import LessonMemory
from reposentinel.services.lesson_plans import (
    NARROW,
    PLAN_DAYS,
    PLAN_KIND,
    PLAN_WORKFLOW,
    REJECT,
    LessonPlans,
)
from reposentinel.services.run_health import HealthSignal
from reposentinel.services.startup_report import NO_PLAN, SUNDAY_CHOOSES
from reposentinel.utils.logging import bind_run_context, clear_run_context

# NFR-2. The planner's own call counts too.
PLAN_TOKEN_LIMIT = 80_000
PLAN_TIMEOUT_SECONDS = 900.0
# Shorter than on Sunday, so that a second try and the duplicate check fit the limit. Headings
# go first, then whole lessons. The word check in code still sees everything.
PLAN_MAP_CHARS = 40_000


class PlanRuns(LessonRuns):
    """The run that only chooses a lesson. It never writes to GitHub."""

    async def plan_lesson(self) -> bool:
        """Store a plan and email it. Returns False if there is no plan."""
        run_id = str(uuid.uuid4())
        bind_run_context(run_id)
        calls = self._call_log(run_id)
        signals: list[HealthSignal] = []
        error: str | None = None
        try:
            config = {**self._lesson_config(), "workflow": PLAN_WORKFLOW}
            self._prepare_connections(run_id, {**config, "token_limit": PLAN_TOKEN_LIMIT})
            async with asyncio.timeout(PLAN_TIMEOUT_SECONDS):
                signals = await self._make_plan(run_id, calls)
        except TimeoutError:
            error = "planning reached its time limit"
        except Exception as exc:
            log.exception("plan_run.failed")
            error = f"{type(exc).__name__}: {exc}"
        try:
            signals = [*signals, *await self._calls_stored(calls)]
            self._finish_plan(run_id, error, signals)
        finally:
            self._store.close()
            self._memory.close()
            clear_run_context()
        return error is None

    async def _make_plan(self, run_id: str, calls: LessonCallLog) -> list[HealthSignal]:
        """Choose, store and send one plan. Returns what went wrong on the way."""
        plans = LessonPlans(self._store, self._s.github_repo_url)
        waiting = plans.waiting()
        if waiting is not None and waiting.status is PlanStatus.NARROWED:
            return self._keep(waiting)
        deadline = time.monotonic() + PLAN_TIMEOUT_SECONDS
        llm = BudgetedLLM(self._s, PLAN_TOKEN_LIMIT, deadline, record=calls.add_call)
        focus, tokens, signals = await self._plan_for_lesson(run_id, deadline, calls)
        llm.usage = llm.usage + LLMUsage(total_tokens=tokens)
        llm.step = "planning the next lesson"
        finder = WebSourceFinder(self._s)
        trends = await find_trends(finder, focus)
        placed = await self._choose(llm, plans, json.dumps(focus), trends)
        plan = plans.save(run_id, placed, llm.usage.total_tokens)
        if plan is None:
            # The owner narrowed the last plan in the meantime.
            waiting = plans.waiting()
            return [*signals, *(self._keep(waiting) if waiting else [])]
        return [*signals, *self._send_plan(plan)]

    async def _choose(
        self, llm: BudgetedLLM, plans: LessonPlans, focus: str, trends: str
    ) -> PlacedOrder:
        repo, branch, curriculum = self._gh.repo, self._s.target_branch, load_curriculum()
        hub = await asyncio.to_thread(read_hub, repo, branch)
        prs = DraftPR(repo, branch, curriculum)
        shelf = await asyncio.to_thread(read_shelf, hub, curriculum, prs)
        placed = await choose_lesson(
            llm, shelf, focus, trends, plans.refused(), map_chars=PLAN_MAP_CHARS
        )
        # Read again: the owner may have answered the last plan in the meantime.
        if reason := refusal(placed, plans.refused()):
            raise LessonStoppedError(reason)
        return placed

    def _send_plan(self, plan: LessonPlan) -> list[HealthSignal]:
        memory, subject, detail = LessonMemory(self._store), str(plan.id), plan.placed.path
        try:
            links = memory.issue_tokens(PLAN_KIND, subject, (REJECT, NARROW), PLAN_DAYS)
            if self._email.send_plan(plan, links):
                return []
            memory.withdraw_tokens(PLAN_KIND, [subject])
        except Exception as exc:
            # The plan is stored, so this is not a failed plan.
            log.exception("plan_run.links_failed")
            detail = f"{detail}: {type(exc).__name__}: {exc}"[:1000]
        return [HealthSignal(name="plan_email_not_sent", detail=detail)]

    def _keep(self, plan: LessonPlan) -> list[HealthSignal]:
        """A new plan would lose what the owner wrote."""
        log.info("plan_run.kept", plan_id=plan.id)
        lines = [
            f"{plan.placed.order.title}: narrowed with your note, and not written yet.",
            "No new plan was made. Sunday's run takes this one, unless an unfinished lesson, "
            "a repair or a re-check comes first.",
            f"A plan can be used for {PLAN_DAYS} days. After that a new one takes its place, "
            "and your note is not used.",
        ]
        if self._email.send_warning("Your narrowed lesson plan still waits", lines):
            return []
        return [HealthSignal(name="plan_email_not_sent", detail=plan.placed.path)]

    def _finish_plan(self, run_id: str, error: str | None, signals: list[HealthSignal]) -> None:
        status = PipelineStatus.FAILED if error else PipelineStatus.COMPLETED
        self._update_status(run_id, status, "lesson plan", error)
        self._record_health(run_id, error, signals)
        if error:
            self._email.send_warning(NO_PLAN, [error, SUNDAY_CHOOSES])

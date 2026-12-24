"""The health signals of a v2 lesson run (SPEC-001, FR-16)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from reposentinel.lessons.models import RunOutcome
from reposentinel.lessons.progress import LessonProgress
from reposentinel.services.run_health import HealthSignal


def plan_signals(plan: dict[str, Any]) -> list[HealthSignal]:
    """What went wrong with a planner that was asked for a plan."""
    if not plan:
        detail = "the planner gave no plan, so the lesson was chosen without its focus"
        return [HealthSignal(name="planner_unavailable", detail=detail)]
    if plan.get("llm_parse_failures"):
        detail = "the planner's answer could not be used, so its default plan was"
        return [HealthSignal(name="planner_fallback", detail=detail)]
    return []


def notebook_signals(progress: LessonProgress) -> list[HealthSignal]:
    """Code that a passing run does not prove (FR-10)."""
    report, draft = progress.execution, progress.draft
    if report is None:
        return []
    notes = draft.untested_notes if draft else ()
    if report.outcome is not RunOutcome.NOT_FULLY_TESTED and not notes:
        return []
    detail = f"skipped cells: {list(report.skipped_cells)}; author notes: {len(notes)}"
    return [HealthSignal(name="notebook_not_fully_tested", detail=detail)]


def recheck_signals(progress: LessonProgress) -> list[HealthSignal]:
    """Merged lessons could not be looked at again (SPEC-006, NFR-3)."""
    failure = progress.rechecks.failure
    return [HealthSignal(name="recheck_failed", detail=failure)] if failure else []


def stored_plan_signals(progress: LessonProgress) -> list[HealthSignal]:
    """The plan or the refused topics could not be read or used (SPEC-006, FR-13)."""
    failure = progress.plan_failure
    return [HealthSignal(name="lesson_plan_not_used", detail=failure)] if failure else []


def call_signals(failures: Sequence[str]) -> list[HealthSignal]:
    """Model calls or rejected drafts that are missing from the database (SPEC-005, FR-8)."""
    if not failures:
        return []
    detail = f"{len(failures)} problem(s), first: {failures[0]}"
    return [HealthSignal(name="lesson_calls_not_saved", detail=detail)]

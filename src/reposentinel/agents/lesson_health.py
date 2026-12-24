"""The health signals of a v2 lesson run (SPEC-001, FR-16)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from reposentinel.curriculum.models import LessonFormat
from reposentinel.lessons.claim_review import OVER_CAP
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
    """Merged lessons, or new releases, could not be looked at (SPEC-006, NFR-3)."""
    if failure := progress.rechecks.failure:
        return [HealthSignal(name="recheck_failed", detail=failure)]
    if names := progress.rechecks.unchecked:
        return [HealthSignal(name="releases_not_checked", detail=", ".join(names)[:1000])]
    return []


def claim_signals(progress: LessonProgress) -> list[HealthSignal]:
    """Claims that nobody checked, and claim tests that did not run (SPEC-005)."""
    signals = []
    claims = progress.review.claims if progress.review else ()
    left = [claim for claim in claims if claim.is_central and claim.verdict == "unchecked"]
    # The second look has nothing to fall back on, so here smaller claims count as well.
    advised = progress.advice.claims if progress.advice else ()
    left += [c for c in advised if c.verdict == "unchecked" and c.evidence != OVER_CAP]
    if left:
        kind = "central claims" if all(claim.is_central for claim in left) else "claims"
        detail = f"{len(left)} {kind}, first: {left[0].place}: {left[0].evidence}"
        signals.append(HealthSignal(name="claims_not_checked", detail=detail))
    if reason := _why_no_claim_tests(progress):
        signals.append(HealthSignal(name="claim_tests_not_run", detail=reason))
    if progress.advice and progress.advice.failure:
        signals.append(HealthSignal(name="claim_advice_failed", detail=progress.advice.failure))
    return signals


def _why_no_claim_tests(progress: LessonProgress) -> str:
    plan, report = progress.claim_plan, progress.execution
    # A page has no code that runs, so nothing is missing.
    if plan is None or (progress.draft and progress.draft.format is LessonFormat.MARKDOWN):
        return ""
    if plan.reason:
        return plan.reason
    if not plan.is_usable:
        return "no usable test was written"
    if report is None or report.claim_tests and not report.claim_tests.reason:
        return ""
    return report.claim_tests.reason if report.claim_tests else "the runner reported no result"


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

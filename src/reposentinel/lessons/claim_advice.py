"""A second look at the claims of a finished lesson, for the reader only (SPEC-005, FR-16)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from reposentinel.curriculum.models import PlacedOrder
from reposentinel.lessons.llm import LessonLLM
from reposentinel.lessons.models import (
    ClaimAdvice,
    LessonDraft,
    LessonStoppedError,
    ResearchNotes,
    ReviewReport,
)
from reposentinel.utils.logging import get_logger
from reposentinel.utils.redact import redact

log = get_logger(__name__)

_MAX_REASON = 300

ReviewOnce = Callable[
    [LessonLLM, PlacedOrder, LessonDraft, ResearchNotes, str | None], Awaitable[ReviewReport]
]


async def advise(
    review: ReviewOnce,
    llm: LessonLLM,
    placed: PlacedOrder,
    draft: LessonDraft,
    notes: ResearchNotes,
    original: str | None,
    seconds: float,
) -> ClaimAdvice:
    """What *review* says about each claim. A failure is recorded and never raised."""
    limit = asyncio.timeout(seconds)
    try:
        async with limit:
            report = await review(llm, placed, draft, notes, original)
    except LessonStoppedError as exc:
        return no_advice(str(exc))
    except Exception as exc:
        if limit.expired():
            return no_advice(f"the review took too long (limit: {seconds:.0f} seconds)")
        return no_advice(f"{type(exc).__name__}: {exc}")
    if not report.claims:
        return no_advice("the review listed no claims")
    return ClaimAdvice(claims=report.claims)


def no_advice(reason: str) -> ClaimAdvice:
    """The *reason* is shown in the pull request, so it must not hold a secret."""
    short = " ".join(redact(reason).split())[:_MAX_REASON]
    log.warning("claim_advice.failed", reason=short)
    return ClaimAdvice(failure=short or "unknown reason")

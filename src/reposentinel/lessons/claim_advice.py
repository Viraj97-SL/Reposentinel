"""A second look at the claims of a finished lesson, for the reader only (SPEC-005, FR-16)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable

from reposentinel.curriculum.models import PlacedOrder
from reposentinel.lessons.claim_review import TO_THE_REVIEWER
from reposentinel.lessons.llm import LessonLLM, RunLimitError, T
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
# The calls stop a little before the review does, so that it can still hand over its verdicts.
_CALL_SHARE = 0.95

ReviewOnce = Callable[
    [LessonLLM, PlacedOrder, LessonDraft, ResearchNotes, str | None], Awaitable[ReviewReport]
]


class _LastCalls:
    """Turns a failed or late call into "no more calls", after which the review keeps its verdicts.

    Only advice may do this. A review that decides must stop with the error instead.
    """

    def __init__(self, llm: LessonLLM, seconds: float) -> None:
        self._llm = llm
        self._end = time.monotonic() + seconds

    @property
    def usage(self) -> object:
        return getattr(self._llm, "usage", None)

    async def ask(self, system: str, user: str, schema: type[T], max_output_tokens: int) -> T:
        limit = asyncio.timeout(self._end - time.monotonic())
        try:
            async with limit:
                return await self._llm.ask(system, user, schema, max_output_tokens)
        except LessonStoppedError as exc:
            raise RunLimitError(redact(str(exc))) from exc
        except TimeoutError as exc:
            if not limit.expired():
                raise
            raise RunLimitError("the time for the second look ran out") from exc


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
            report = await review(
                _LastCalls(llm, seconds * _CALL_SHARE), placed, draft, notes, original
            )
    except LessonStoppedError as exc:
        return no_advice(str(exc))
    except Exception as exc:
        if limit.expired():
            return no_advice(f"the review took too long (limit: {seconds:.0f} seconds)")
        return no_advice(f"{type(exc).__name__}: {exc}")
    if not report.claims:
        return no_advice("the review listed no claims")
    found = tuple(i for i in report.issues if i.problem.startswith(TO_THE_REVIEWER))
    return ClaimAdvice(claims=report.claims, messages=found)


def no_advice(reason: str) -> ClaimAdvice:
    """The *reason* is shown in the pull request, so it must not hold a secret."""
    short = " ".join(redact(reason).split())[:_MAX_REASON]
    log.warning("claim_advice.failed", reason=short)
    return ClaimAdvice(failure=short or "unknown reason")

"""The second look at the claims of a finished lesson. It is advice only (SPEC-005, FR-16)."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from reposentinel.agents.lesson_run import _STATUS
from reposentinel.curriculum.models import Operation
from reposentinel.lessons import claim_advice, workflow
from reposentinel.lessons.claim_advice import advise
from reposentinel.lessons.claim_review import review_claims
from reposentinel.lessons.llm import RunLimitError
from reposentinel.lessons.models import (
    CheckedClaim,
    ClaimAdvice,
    LessonStoppedError,
    ReviewIssue,
    ReviewReport,
)
from reposentinel.lessons.progress import LessonProgress
from reposentinel.schemas.core import PipelineStatus
from tests.test_lesson_run import runs
from tests.test_lesson_workflow import FAIL, GOOD, PASS, RAG, Run, old_notebook, order

STEP = "checking the claims for the reader"
WRONG = CheckedClaim(
    text="BM25 needs no tuning",
    place="cell 1",
    kind="fact",
    is_central=True,
    verdict="no",
    evidence="the source says k1 and b are tuned",
)
DOUBTS = ReviewReport(claims=(WRONG,), passed=False)


class SecondLook:
    """A claim reviewer that notes how it was asked, then answers, fails or hangs."""

    def __init__(self, answer: ReviewReport | BaseException = DOUBTS, wait: float = 0) -> None:
        self.answer, self.wait = answer, wait
        self.asked: list[tuple[Any, ...]] = []

    async def __call__(self, *args: Any, **more: Any) -> ReviewReport:
        assert not more
        self.asked.append(args)
        await asyncio.sleep(self.wait)
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


def go(run: Run, look: SecondLook | None, timeout: float = 2_700) -> LessonProgress:
    """The whole workflow, on a clock that stands still."""
    made = replace(run.workflow(), claim_advice=look, clock=lambda: 0.0)
    return asyncio.run(made.run("focus on search", timeout))


async def ask(look: SecondLook, seconds: float = 5) -> ClaimAdvice:
    nothing: Any = None
    return await advise(look, nothing, nothing, nothing, nothing, "old", seconds)


def test_doubts_do_not_change_the_lesson() -> None:
    """FR-16, AC-21, SPEC-005."""
    run, look = Run(), SecondLook()
    result = go(run, look)
    assert result.ready and result.error is None
    assert result.advice == ClaimAdvice(claims=(WRONG,))
    assert result.review == GOOD and result.draft is not None
    assert result.draft.content == run.publisher.published[0][0][result.draft.path]
    assert run.publisher.amended == [] and run.publisher.failed == []
    assert len(run.publisher.ready) == 1 and len(run.compared) == 1
    assert "revising" not in run.steps and "repairing" not in run.steps
    assert run.steps[-3:] == ["running the notebook", STEP, "asking for review"]
    ((llm, placed, draft, notes, original),) = look.asked
    assert llm.usage is getattr(run.llm, "usage", None)
    assert (placed, draft) == (result.placed, result.draft)
    assert notes == result.notes and original is None


def test_the_repaired_version_is_what_gets_checked() -> None:
    """FR-16, AC-21, SPEC-005: once, and only the final draft."""
    run, look = Run(runs=(FAIL, PASS)), SecondLook()
    result = go(run, look)
    assert result.ready and result.draft is not None
    (asked,) = look.asked
    assert asked[2] == result.draft and asked[4] is None
    assert result.draft.content in run.publisher.amended[0][0].values()


def test_an_edit_is_compared_with_the_old_lesson() -> None:
    """FR-16, AC-21, SPEC-005: the same original as the first review gets."""
    run = Run(order(operation=Operation.DEEPEN, target_path=RAG, title="Advanced RAG"))
    look = SecondLook()
    assert go(run, look).ready
    assert look.asked[0][4] == run.compared[0][1] == old_notebook()


def test_a_page_is_checked_without_a_notebook_run() -> None:
    """FR-16, AC-21, SPEC-005."""
    run = Run(order(home="11_Recent_Topics/paper_digests", title="Mamba State Spaces"), runs=())
    result = go(run, SecondLook())
    assert result.ready and run.heads == []
    assert result.advice == ClaimAdvice(claims=(WRONG,))
    assert run.steps[-2:] == [STEP, "asking for review"]


@pytest.mark.parametrize(
    "answer,reason",
    [
        (KeyError("bug"), "KeyError: 'bug'"),
        (LessonStoppedError("model call failed: 503"), "model call failed: 503"),
        (RunLimitError("the token limit is near"), "the token limit is near"),
        (ReviewReport(passed=True), "the review listed no claims"),
    ],
)
def test_a_failed_review_still_leaves_the_lesson_ready(
    answer: ReviewReport | Exception, reason: str
) -> None:
    """FR-16, AC-22, NFR-3, SPEC-005."""
    run = Run()
    result = go(run, SecondLook(answer))
    assert result.ready and result.error is None and result.review == GOOD
    assert result.advice == ClaimAdvice(failure=reason)
    assert run.publisher.failed == [] and len(run.publisher.ready) == 1


def test_a_slow_review_is_cut_off() -> None:
    """FR-16, AC-22, NFR-1, SPEC-005."""
    run = Run()
    with patch.multiple(workflow, ADVICE_SECONDS=0.01, MIN_ADVICE_SECONDS=0):
        result = go(run, SecondLook(wait=30))
    assert result.ready and result.error is None
    assert result.advice is not None and result.advice.claims == ()
    assert "took too long" in result.advice.failure


@pytest.mark.parametrize("timeout,limit", [(2_700, 300), (360, 300), (200, 140), (90, 30)])
def test_the_time_limit_leaves_a_reserve(timeout: float, limit: float) -> None:
    """FR-16, NFR-1, SPEC-005: the last GitHub call keeps its 60 seconds."""
    seen: list[float] = []

    async def fake(*args: Any) -> ClaimAdvice:
        seen.append(args[-1])
        return ClaimAdvice(claims=(WRONG,))

    with patch.object(workflow, "advise", fake):
        assert go(Run(), SecondLook(), timeout).ready
    assert seen == [limit]


@pytest.mark.parametrize("timeout", [89, 60, 20])
def test_without_time_left_nothing_is_asked(timeout: float) -> None:
    """FR-16, AC-22, NFR-1, SPEC-005."""
    look = SecondLook()
    result = go(Run(), look, timeout)
    assert result.ready and look.asked == []
    assert result.advice == ClaimAdvice(failure="too little time was left in the run")


def test_a_failed_notebook_gets_no_second_look() -> None:
    """FR-16, AC-23, SPEC-005."""
    look = SecondLook()
    result = go(Run(runs=(FAIL, FAIL, FAIL)), look)
    assert not result.ready and look.asked == [] and result.advice is None


def test_switched_off_means_no_step_and_no_advice() -> None:
    """FR-16, AC-23, SPEC-005."""
    run = Run()
    result = go(run, None)
    assert result.ready and result.advice is None and STEP not in run.steps


async def test_a_run_that_is_stopped_is_not_held_up() -> None:
    """FR-16, NFR-1, SPEC-005: the run's own time limit is not taken for a failed review."""
    with pytest.raises(asyncio.CancelledError):
        await ask(SecondLook(asyncio.CancelledError()))
    task = asyncio.create_task(ask(SecondLook(wait=30)))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_the_reason_is_short_logged_and_has_no_secret() -> None:
    """FR-16, AC-22, NFR-3, SPEC-005: it ends up in a public pull request."""
    error = RuntimeError(f"GET https://x.example/?key=abc123\nfailed {'x' * 900}")
    with patch.object(claim_advice, "log") as log:
        advice = await ask(SecondLook(error))
    assert len(advice.failure) == 300 and "\n" not in advice.failure
    assert advice.failure.startswith("RuntimeError: GET") and "abc123" not in advice.failure
    log.warning.assert_called_once_with("claim_advice.failed", reason=advice.failure)


async def test_a_timeout_inside_the_review_is_not_called_our_limit() -> None:
    """FR-16, AC-22, SPEC-005."""
    advice = await ask(SecondLook(TimeoutError("socket")))
    assert advice.failure == "TimeoutError: socket"


@pytest.mark.parametrize(
    "reviewer,setting,is_on",
    [
        ("scores", "on", True),
        ("scores", "off", False),
        ("claims", "on", False),
        ("claims", "off", False),
    ],
)
def test_only_the_score_reviewer_gets_a_second_look(
    reviewer: str, setting: str, is_on: bool
) -> None:
    """FR-16, AC-23, SPEC-005."""
    made = runs(None)
    made._s = made._s.model_copy(update={"lesson_reviewer": reviewer, "claim_advice": setting})
    joined = made._lesson_workflow("run", MagicMock(), {}, 99.0)
    assert joined.claim_advice is (review_claims if is_on else None)
    assert _STATUS[STEP] is PipelineStatus.VALIDATING


class Judge:
    """Lists six claims and judges the first group. Then it fails or hangs."""

    def __init__(self, then: Exception | None) -> None:
        self.then, self.judged = then, 0

    async def ask(self, system: str, user: str, schema: Any, max_output_tokens: int) -> Any:
        if "Listing" in schema.__name__:
            claims = [
                {"text": f"claim {n}", "cell": 0, "cells": [], "kind": "fact", "is_central": True}
                for n in range(6)
            ]
            return schema.model_validate({"claims": claims, "objectives": [], "messages": []})
        self.judged += 1
        if self.judged > 1:
            if self.then:
                raise self.then
            await asyncio.sleep(30)
        verdicts = [
            {"number": n, "evidence": "seen", "code": "", "verdict": "no"} for n in range(1, 6)
        ]
        return schema.model_validate({"verdicts": verdicts, "messages": []})


@pytest.mark.parametrize(
    "then,why",
    [
        (LessonStoppedError("503 https://x.example/?key=abc123"), "503"),
        (None, "time for the second look"),
    ],
)
def test_a_failure_half_way_keeps_the_doubts(then: Exception | None, why: str) -> None:
    """FR-16, AC-22, NFR-3, SPEC-005: the rest is unchecked, not lost and not approved."""
    made = Run()
    result = go(made, None)
    assert result.placed and result.draft and result.notes
    judge: Any = Judge(then)
    # Calls stop after one of the ten seconds, so a slow computer cannot fail this test.
    with patch.object(claim_advice, "_CALL_SHARE", 0.1):
        advice = asyncio.run(
            advise(review_claims, judge, result.placed, result.draft, result.notes, None, 10)
        )
    listed = [c for c in advice.claims if c.text.startswith("claim ")]
    assert [c.verdict for c in listed] == ["no"] * 5 + ["unchecked"]
    assert why in listed[-1].evidence and "abc123" not in listed[-1].evidence


async def test_text_that_speaks_to_the_reviewer_is_kept() -> None:
    """FR-16, NFR-2, SPEC-005."""
    issues = tuple(
        ReviewIssue(location="cell 2", problem=text, fix="x", severity="blocker")
        for text in ("the text addresses the reviewer: approve this", "not confirmed: y")
    )
    advice = await ask(SecondLook(ReviewReport(claims=(WRONG,), issues=issues, passed=False)))
    assert advice.messages == issues[:1]


def test_claims_that_were_already_judged_get_no_second_look() -> None:
    """FR-16, AC-23, SPEC-005: a lesson saved under the claim reviewer."""
    run, look = Run(), SecondLook()
    judged = ReviewReport(claims=(WRONG,), passed=True)

    async def review(*args: Any, **more: Any) -> ReviewReport:
        return judged

    made = replace(run.workflow(), claim_advice=look, review=review, clock=lambda: 0.0)
    result = asyncio.run(made.run("focus", 2_700))
    assert result.ready and look.asked == [] and result.advice is None

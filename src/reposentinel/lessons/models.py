"""Shared types for writing, checking and publishing a lesson."""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from typing import Literal, Self

from pydantic import Field, model_validator

from reposentinel.curriculum.models import Frozen, LessonFormat


class LessonStoppedError(RuntimeError):
    """This lesson cannot continue. The message is the recorded reason."""


class SourceText(Frozen):
    """Full text of one page or paper. Untrusted."""

    url: str
    title: str
    text: str
    kind: Literal["docs", "paper", "article", "repository", "video"]
    published: str | None = None


class Claim(Frozen):
    text: str
    source_url: str
    # Words copied from the source, checked by code against its text.
    quote: str


UNKNOWN_VERSION = "unknown"


class OfficialPage(Frozen):
    """One page of a technology's own documentation that the lesson is based on (FR-5)."""

    technology: str
    url: str
    # The current release on PyPI, or "unknown".
    version: str = UNKNOWN_VERSION
    checked: date


class ResearchNotes(Frozen):
    # Only sources that a claim rests on.
    sources: tuple[SourceText, ...]
    claims: tuple[Claim, ...]
    # Empty in notes saved before SPEC-005, and where no technology is taught.
    official: tuple[OfficialPage, ...] = ()


class Cell(Frozen):
    kind: Literal["markdown", "code"]
    source: str


class CellEdit(Frozen):
    """One change to an existing notebook, addressed by the original cell index."""

    action: Literal["replace", "insert_after"]
    index: int = Field(ge=0)
    cells: tuple[Cell, ...] = Field(min_length=1)


class SectionEdit(Frozen):
    """One change to an existing Markdown page, addressed by its exact heading line."""

    action: Literal["replace", "insert_after"]
    heading: str
    markdown: str


class LessonDraft(Frozen):
    path: str
    format: LessonFormat
    # Complete file content, ready to commit.
    content: str
    # Code that is mocked or never called, so a passing run does not prove it.
    untested_notes: tuple[str, ...] = ()
    packages: tuple[str, ...] = ()


class ContractViolation(Frozen):
    rule: str
    detail: str


class ReviewIssue(Frozen):
    location: str
    problem: str
    fix: str
    severity: Literal["blocker", "minor"]


# "unchecked" was never judged, for example because the tokens ran out.
Verdict = Literal["yes", "no", "unclear", "unchecked"]


class CheckedClaim(Frozen):
    """One claim of a lesson and what the claim reviewer found (SPEC-005)."""

    text: str
    # A cell, a heading of a page, "whole lesson" or "research notes".
    place: str
    kind: Literal["code", "fact", "comparison", "safety", "objective", "quote"]
    source: str | None = None
    is_central: bool
    verdict: Verdict = "unchecked"
    evidence: str = ""
    # The line said to prove it, only if the lesson's code really has it.
    code: str = ""


class ReviewReport(Frozen):
    # Each score is 1 to 5, or all four are None: the claim reviewer gives no scores.
    accuracy: int | None = Field(default=None, ge=1, le=5)
    depth: int | None = Field(default=None, ge=1, le=5)
    teaching: int | None = Field(default=None, ge=1, le=5)
    grounding: int | None = Field(default=None, ge=1, le=5)
    issues: tuple[ReviewIssue, ...] = ()
    # Empty for the score reviewer, and in lessons saved by older versions.
    claims: tuple[CheckedClaim, ...] = ()
    passed: bool

    @property
    def is_scored(self) -> bool:
        return self.accuracy is not None

    @model_validator(mode="after")
    def _all_scores_or_none(self) -> Self:
        scores = (self.accuracy, self.depth, self.teaching, self.grounding)
        if len({score is None for score in scores}) > 1:
            raise ValueError("give all four scores or none")
        return self


class ClaimAdvice(Frozen):
    """A second look at a lesson that already passed, for the reader only (SPEC-005, FR-16)."""

    claims: tuple[CheckedClaim, ...] = ()
    # Text in the lesson that speaks to the reviewer, which may have influenced the judge.
    messages: tuple[ReviewIssue, ...] = ()
    # Why there is no second look. Shown, so that it never looks like "nothing was found".
    failure: str = ""


class RunOutcome(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    NOT_FULLY_TESTED = "not fully tested"
    TIMED_OUT = "timed out"


class ClaimOutcome(StrEnum):
    """What a hidden test found out about one claim (SPEC-005, FR-13)."""

    HELD = "held"
    BROKEN = "broken"
    NOT_PROVEN = "not proven"
    INVALID = "invalid"
    NOT_RUN = "not run"


class ClaimTestResult(Frozen):
    """One claim test in the runner's result file. Mirrors ``claim_tests.py``."""

    id: int = Field(ge=0, le=100)
    outcome: ClaimOutcome
    detail: str = Field(default="", max_length=500)
    # Which of the test's mutations was tried last.
    mutation: int | None = Field(default=None, ge=0, le=100)


class ClaimTestReport(Frozen):
    # Why no test ran at all, if so.
    reason: str = Field(default="", max_length=300)
    results: tuple[ClaimTestResult, ...] = Field(default=(), max_length=5)


class ExecutionReport(Frozen):
    outcome: RunOutcome
    run_url: str | None = None
    failed_cell: int | None = None
    error: str | None = None
    skipped_cells: tuple[int, ...] = ()
    # Advice only (FR-14). None if claim tests were not asked for.
    claim_tests: ClaimTestReport | None = None

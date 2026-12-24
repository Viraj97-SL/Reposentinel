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


class RunOutcome(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    NOT_FULLY_TESTED = "not fully tested"
    TIMED_OUT = "timed out"


class ExecutionReport(Frozen):
    outcome: RunOutcome
    run_url: str | None = None
    failed_cell: int | None = None
    error: str | None = None
    skipped_cells: tuple[int, ...] = ()

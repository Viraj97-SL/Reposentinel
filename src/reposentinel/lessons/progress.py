"""The state of one lesson run, and what the run needs from GitHub."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from reposentinel.curriculum.models import PlacedOrder
from reposentinel.curriculum.outdated import Finding
from reposentinel.lessons.claim_tests import ClaimPlan
from reposentinel.lessons.models import (
    ClaimAdvice,
    ExecutionReport,
    LessonDraft,
    ResearchNotes,
    ReviewReport,
)
from reposentinel.lessons.recheck import Rechecks
from reposentinel.lessons.rules import Rule
from reposentinel.schemas.core import LLMUsage


class Publisher(Protocol):
    """The parts of ``DraftPR`` that the workflow uses. None of them can merge."""

    def open_paths(self) -> frozenset[str]: ...

    def open_lessons(self) -> dict[str, str | None]: ...

    def publish(
        self, files: dict[str, str], base_sha: str, title: str, body: str, branch: str
    ) -> int: ...

    def amend(
        self, pr_number: int, files: dict[str, str], expected_head: str, base_sha: str
    ) -> str: ...

    def update_body(self, pr_number: int, body: str) -> None: ...

    def head_sha(self, pr_number: int) -> str: ...

    def mark_ready(self, pr_number: int, body: str | None = None) -> None: ...

    def mark_failed(self, pr_number: int, reason: str, body: str | None = None) -> None: ...


@dataclass
class LessonProgress:
    """What has happened so far, kept so that a stopped run is still explained."""

    step: str = "starting"
    placed: PlacedOrder | None = None
    notes: ResearchNotes | None = None
    draft: LessonDraft | None = None
    review: ReviewReport | None = None
    execution: ExecutionReport | None = None
    pr_number: int | None = None
    ready: bool = False
    published: set[str] = field(default_factory=set)
    new_packages: tuple[str, ...] = ()
    error: str | None = None
    # The lesson before an edit, or None for a new one.
    original: str | None = None
    original_hash: str | None = None
    # The reviewer turned the lesson down, so continuing it is pointless.
    is_rejected: bool = False
    # Whether the saved lesson, if any, was continued or dropped.
    is_choice_made: bool = False
    # 2 when this run continues an earlier one, which used *earlier*.
    runs: int = 1
    earlier: LLMUsage = field(default_factory=LLMUsage)
    # Outdated code that this lesson must fix (SPEC-004), and lines for the email.
    fixes: tuple[Finding, ...] = ()
    outdated: tuple[str, ...] = ()
    # The bot's last commit in the pull request, and the approved rules used (SPEC-006).
    head_sha: str | None = None
    rules: tuple[Rule, ...] = ()
    # The numbers of the rules that the passed review knew.
    reviewed_rules: tuple[int, ...] = ()
    # None if claim tests are off (SPEC-005).
    claim_plan: ClaimPlan | None = None
    # None if there was no second look at the claims (SPEC-005, FR-16).
    advice: ClaimAdvice | None = None
    # Merged lessons to look at again (SPEC-006). Their lines are in *outdated* too.
    rechecks: Rechecks = field(default_factory=Rechecks)
    # Why the plan of this week was not written, and what went wrong with it (SPEC-006).
    plan_note: str = ""
    plan_failure: str = ""

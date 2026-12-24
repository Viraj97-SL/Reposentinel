"""What code checks in every review, whichever reviewer asked the model (FR-11, AC-20, AC-21)."""

from __future__ import annotations

from collections.abc import Iterator, Sequence

from reposentinel.curriculum.models import Frozen, PlacedOrder
from reposentinel.curriculum.outdated import KEEP_THE_REST
from reposentinel.lessons.code_lines import LessonCode, missing_exercise_names
from reposentinel.lessons.models import ReviewIssue

MAX_LESSON_CHARS = 100_000
NO_LINE = "no line of code was found that does it"
NO_ASSERT = "no assert checks the result, so it may be false"
CODE_FIX = "make the code do it, or say plainly what the code does and does not do"
COMPARISON_FIX = "measure every side in the same way, and assert the result the lesson claims"


class ObjectiveCheck(Frozen):
    # The evidence comes first, so that the verdict follows from it.
    number: int
    evidence: str
    is_met: bool


class PromiseCheck(Frozen):
    promise: str
    location: str
    code: str
    evidence: str
    is_new: bool
    is_comparison: bool
    is_kept: bool


def teaching_objectives(placed: PlacedOrder) -> list[str]:
    """The objectives that a reviewer can judge: it never sees the lesson before an edit.

    Those of a re-check only tell the author how to edit, and no cell can "do" them.
    """
    if placed.is_recheck:
        return []
    return [text for text in placed.order.objectives if text != KEEP_THE_REST]


def unmet(answers: Sequence[ObjectiveCheck], objectives: Sequence[str]) -> Iterator[ReviewIssue]:
    for number, objective in enumerate(objectives, 1):
        checks = [check for check in answers if check.number == number]
        if checks and all(check.is_met for check in checks):
            continue
        why = "; ".join(c.evidence for c in checks if not c.is_met) or "the reviewer found nothing"
        yield ReviewIssue(
            location="whole lesson",
            problem=f"objective not met: {objective} ({why})",
            fix="teach it with code that does it",
            severity="blocker",
        )


def proof_problem(line: str, code: LessonCode, is_comparison: bool) -> str | None:
    """Why *line*, said to do what the lesson claims, proves nothing. None if it may."""
    if is_comparison and not line.lstrip().startswith("assert"):
        return NO_ASSERT
    return None if code.has(line) else NO_LINE


def broken_promises(
    promises: Sequence[PromiseCheck], code: LessonCode, is_edit: bool
) -> Iterator[ReviewIssue]:
    """A promise is kept only if the code said to keep it is really in the lesson."""
    for check in promises:
        problem = proof_problem(check.code, code, check.is_comparison)
        if check.is_kept and problem is None:
            continue
        is_untested = problem == NO_ASSERT
        why = problem if check.is_kept or is_untested else check.evidence
        yield ReviewIssue(
            location=check.location,
            problem=f"the code does not do this: {check.promise} ({why})",
            fix=COMPARISON_FIX if is_untested else CODE_FIX,
            # An edit is not refused for what it left alone.
            severity="minor" if is_edit and not check.is_new else "blocker",
        )


def unsolved(content: str, original: str | None) -> Iterator[ReviewIssue]:
    if names := missing_exercise_names(content, original):
        yield ReviewIssue(
            location="Exercises",
            problem=f"the exercises ask for names that no code has: {', '.join(names)}",
            fix="make each solution do exactly what its exercise asks, or change the exercise",
            severity="blocker",
        )

"""Finished steps of a lesson, so that a later run can continue it (SPEC-002, FR-4)."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

from pydantic import AwareDatetime, Field

from reposentinel.curriculum.models import Curriculum, Frozen, PlacedOrder, PlacementError
from reposentinel.curriculum.outdated import Finding
from reposentinel.curriculum.placement import place
from reposentinel.curriculum.repo_map import build_repo_map
from reposentinel.lessons.hub import HubSnapshot
from reposentinel.lessons.models import LessonDraft, ResearchNotes, ReviewReport
from reposentinel.schemas.core import LLMUsage

# The first run and one more: a lesson that fails twice needs a new idea.
MAX_RUNS = 2
# Two weekly runs. Older research may be out of date.
CONTINUE_WITHIN = timedelta(days=15)


class SavedLesson(Frozen):
    placed: PlacedOrder
    # The lesson being deepened, as it was. The draft contains a copy of it.
    original_hash: str | None = None
    notes: ResearchNotes | None = None
    draft: LessonDraft | None = None
    # One that failed is kept too: the next run revises the draft, and does not just ask again.
    review: ReviewReport | None = None
    runs: int = 1
    usage: LLMUsage = LLMUsage()
    # The outdated code that the lesson was chosen to fix.
    fixes: tuple[Finding, ...] = ()
    # The approved rules that its review knew. A newer one needs a new review (SPEC-006, FR-5).
    reviewed_rules: tuple[int, ...] = ()
    # Stays the same when an outage makes a run put the lesson back.
    saved_at: AwareDatetime = Field(default_factory=lambda: datetime.now(UTC))

    @property
    def is_too_old(self) -> bool:
        return datetime.now(UTC) - self.saved_at > CONTINUE_WITHIN


def content_hash(text: str | None) -> str | None:
    return None if text is None else hashlib.sha256(text.encode()).hexdigest()


def reason_not_to_continue(
    saved: SavedLesson,
    hub: HubSnapshot,
    curriculum: Curriculum,
    open_paths: frozenset[str],
    waiting: Mapping[str, str | None],
) -> str | None:
    """Why *saved* no longer fits the repository, or None if it still does.

    *waiting* holds the lessons in open pull requests: they counted when it was placed.
    """
    if saved.original_hash != content_hash(hub.files.get(saved.placed.path)):
        return "the lesson's file changed since"
    try:
        repo_map = build_repo_map({**waiting, **hub.files}, hub.sha, curriculum)
        now = place(saved.placed.order, repo_map, curriculum, open_paths)
    except PlacementError as exc:
        return str(exc)
    if now.path != saved.placed.path:
        return f"it would now belong at {now.path}"
    return None

"""Topic memory follows the person's decision on each lesson PR (SPEC-001, FR-15).

A ready pull request is not a lesson yet: a person may close it. So memory is written
when GitHub says the PR was merged, at the start of a later run.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from enum import StrEnum
from typing import Any, Protocol

from github.Repository import Repository
from pydantic import BaseModel, Field

from reposentinel.curriculum.models import Operation
from reposentinel.lessons.models import CheckedClaim
from reposentinel.utils.logging import get_logger
from reposentinel.utils.redact import redact

log = get_logger(__name__)

# The pull requests checked in one run. The ones checked longest ago come first.
MAX_PRS_PER_SYNC = 20
# The sync must not eat the lesson's time.
SYNC_TIMEOUT_SECONDS = 120.0
# Enough to find the row that an interrupted run already wrote.
_HISTORY_LOOKBACK = 100
# Review scores are 1 to 5; memory uses 0 to 100.
_POINTS_PER_SCORE = 20.0


class PRState(StrEnum):
    MERGED = "merged"
    CLOSED = "closed"
    OPEN = "open"


class LessonStore(Protocol):
    def pending_lesson_prs(self, repo_url: str, limit: int) -> list[dict[str, Any]]: ...

    def set_lesson_pr_outcome(self, repo_url: str, pr_number: int, outcome: str) -> None: ...

    def mark_lesson_pr_checked(self, repo_url: str, pr_number: int) -> None: ...


class TopicMemory(Protocol):
    def get_topic_history(self, topic: str, limit: int = 5) -> list[dict[str, Any]]: ...

    def record_topic_history(
        self, run_id: str, topic: str, file_path: str, action: str, quality_score: float
    ) -> None: ...

    def upsert_topic_coverage(
        self, run_id: str, topic: str, file_path: str, action: str, quality_score: float
    ) -> None: ...


class _Order(BaseModel):
    title: str = Field(min_length=1)
    operation: Operation


class _PlacedLesson(BaseModel):
    """The parts of a stored ``work_order_json`` that memory needs."""

    path: str = Field(min_length=1)
    order: _Order


class _Review(BaseModel):
    """The parts of a stored ``review_json`` that memory needs."""

    accuracy: int | None = Field(default=None, ge=1, le=5)
    depth: int | None = Field(default=None, ge=1, le=5)
    teaching: int | None = Field(default=None, ge=1, le=5)
    grounding: int | None = Field(default=None, ge=1, le=5)
    claims: tuple[CheckedClaim, ...] = ()

    @property
    def quality(self) -> float:
        """The mean score, or the share of central claims that were confirmed."""
        scores = (self.accuracy, self.depth, self.teaching, self.grounding)
        if given := [score for score in scores if score is not None]:
            return sum(given) / len(given) * _POINTS_PER_SCORE
        central = [claim.verdict for claim in self.claims if claim.is_central]
        return 100 * central.count("yes") / len(central) if central else 0.0


def read_pr_state(repo: Repository, number: int) -> PRState:
    """Blocking GitHub read."""
    pr = repo.get_pull(number)
    if pr.merged:
        return PRState.MERGED
    return PRState.CLOSED if pr.state == "closed" else PRState.OPEN


def _remember(memory: TopicMemory, row: dict[str, Any]) -> None:
    """Write one merged lesson. Safe to repeat: history gets no second row."""
    lesson = _PlacedLesson.model_validate(row["work_order_json"])
    review = row["review_json"]
    if review is None:
        log.warning("memory_sync.no_review", pr_number=row["pr_number"])
    # No review: the topic is recorded, but never counts as well covered.
    quality = 0.0 if review is None else _Review.model_validate(review).quality
    run_id, topic = str(row["run_id"]), redact(lesson.order.title)
    action = "create" if lesson.order.operation is Operation.CREATE else "update"
    written = memory.get_topic_history(topic, limit=_HISTORY_LOOKBACK)
    if not any(h["run_id"] == run_id and h["file_path"] == lesson.path for h in written):
        memory.record_topic_history(
            run_id=run_id,
            topic=topic,
            file_path=lesson.path,
            action=action,
            quality_score=quality,
        )
    memory.upsert_topic_coverage(
        run_id=run_id, topic=topic, file_path=lesson.path, action=action, quality_score=quality
    )


def _settle(
    store: LessonStore, memory: TopicMemory, row: dict[str, Any], state: PRState, repo_url: str
) -> str | None:
    """Act on one answer from GitHub. Returns a failure that trying again cannot fix."""
    number = row["pr_number"]
    if state is PRState.OPEN:
        store.mark_lesson_pr_checked(repo_url, number)
        return None
    failure = None
    if state is PRState.MERGED:
        try:
            _remember(memory, row)
        except ValueError as exc:  # pydantic: the stored record is unusable
            failure = f"PR #{number}: its lesson record cannot be read: {exc}"
            log.error("memory_sync.bad_record", pr_number=number, error=str(exc)[:300])
    # Last, so that an interrupted run repeats the writes instead of losing them.
    store.set_lesson_pr_outcome(repo_url, number, state.value)
    log.info("memory_sync.settled", pr_number=number, outcome=state.value)
    return failure


def _note_failed_check(store: LessonStore, repo_url: str, number: int) -> None:
    """Move a failing PR to the back of the queue, so it cannot hide the others."""
    try:
        store.mark_lesson_pr_checked(repo_url, number)
    except Exception as exc:
        log.warning("memory_sync.mark_failed", pr_number=number, error=str(exc)[:300])


async def sync_memory(
    store: LessonStore,
    memory: TopicMemory,
    read_state: Callable[[int], PRState],
    repo_url: str,
    timeout: float,
) -> list[str]:
    """Bring memory up to date with merged and closed PRs. Never raises: returns failures."""
    end = time.monotonic() + timeout
    try:
        rows = store.pending_lesson_prs(repo_url, MAX_PRS_PER_SYNC)
    except Exception as exc:
        log.error("memory_sync.list_failed", error=str(exc)[:300])
        return [f"could not list the lesson PRs: {type(exc).__name__}: {exc}"]
    failures: list[str] = []
    for row in rows:
        number = row["pr_number"]
        left = end - time.monotonic()
        if left <= 0:
            failures.append("ran out of time before every PR was checked")
            break
        try:
            state = await asyncio.wait_for(asyncio.to_thread(read_state, number), left)
            failure = _settle(store, memory, row, state, repo_url)
        except Exception as exc:
            failure = f"PR #{number}: {type(exc).__name__}: {exc}"
            log.error("memory_sync.pr_failed", pr_number=number, error=str(exc)[:300])
            _note_failed_check(store, repo_url, number)
        if failure:
            failures.append(failure)
    return failures

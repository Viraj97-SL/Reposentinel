"""Look again at merged lessons, by age and after new releases (SPEC-006, FR-9 and FR-10).

Plain code decides which lessons are due and writes the order. A model only makes the edit.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Literal, NamedTuple, Protocol

from reposentinel.curriculum.models import (
    Curriculum,
    Frozen,
    Operation,
    PlacedOrder,
    RepoMap,
    WorkOrder,
)
from reposentinel.curriculum.official_docs import OfficialDocs, Technology, load_official_docs
from reposentinel.curriculum.placement import place
from reposentinel.lessons.hub import HubSnapshot
from reposentinel.lessons.models import UNKNOWN_VERSION
from reposentinel.lessons.resume import content_hash
from reposentinel.utils.logging import get_logger

log = get_logger(__name__)

# Half a year: documentation changes without a new major release too, and the protocols
# taught here publish a new version about that often.
LISTED_AFTER_DAYS = 180
# Below 1.0 a minor release may break things, but some packages have one every two weeks.
MINOR_AFTER_DAYS = 90
SLOT_EVERY_DAYS = 28
# A lesson that was tried lets the others go first. Runs are kept for 90 days.
RETRY_AFTER_DAYS = 84
# One PyPI answer can be 6 MB or more.
MAX_LOOKUPS = 20
_PARALLEL_LOOKUPS = 4
LOOKUP_SECONDS = 60.0
MAX_LISTED = 10
_MAX_CHANGES = 5
_MAX_QUERIES = 6
_MAX_TITLE = 120
_VERSION = re.compile(r"(?:\d+!)?(\d+)(?:\.(\d+))?")


class TrackedLesson(Frozen):
    """A merged lesson, as it was when it was last written, edited or checked again."""

    path: str
    checked_on: date
    # The release of each technology at that time, or "unknown".
    versions: Mapping[str, str]
    # None until the merged text was seen once.
    content_hash: str | None = None


class CheckStore(Protocol):
    def track_merged(self) -> None:
        """Add the lessons that were merged since the last time."""
        ...

    def lessons(self) -> tuple[TrackedLesson, ...]: ...

    def save(self, lessons: Iterable[TrackedLesson]) -> None: ...

    def attempts(self, days: int) -> dict[str, date]:
        """The last re-check of each lesson within *days*, whatever came of it."""
        ...


class Moved(NamedTuple):
    technology: str
    written: str
    current: str
    is_major: bool


class DueLesson(NamedTuple):
    lesson: TrackedLesson
    days: int
    moved: tuple[Moved, ...]

    @property
    def path(self) -> str:
        return self.lesson.path

    @property
    def urgency(self) -> tuple[int, int, str]:
        """New major releases, then minor ones below 1.0, then age. Oldest first."""
        kind = 0 if any(m.is_major for m in self.moved) else 1 if self.moved else 2
        return kind, -self.days, self.path

    @property
    def reason(self) -> str:
        if not self.moved:
            return f"last checked on {self.lesson.checked_on}, {self.days} days ago"
        return "; ".join(
            f"written for {m.technology} {m.written}, now {m.current}" for m in self.moved
        )


@dataclass(frozen=True)
class Rechecks:
    """What one run found out about the merged lessons."""

    due: tuple[DueLesson, ...] = ()
    # Technologies whose current release is not known, so they say nothing about a lesson.
    unchecked: tuple[str, ...] = ()
    attempts: Mapping[str, date] = field(default_factory=dict)
    failure: str | None = None

    @property
    def lines(self) -> tuple[str, ...]:
        """For the run email."""
        if self.failure:
            return (f"Lessons were not checked for age or new releases: {self.failure}",)
        lines = [f"Lesson to re-check: {d.path}: {d.reason}" for d in self.due[:MAX_LISTED]]
        if len(self.due) > MAX_LISTED:
            lines.append(f"and {len(self.due) - MAX_LISTED} more lessons to re-check")
        if self.unchecked:
            lines.append(f"New releases not checked this time: {', '.join(self.unchecked)}")
        return tuple(lines)


def move(written: str, current: str) -> Literal["major", "minor"] | None:
    """The kind of new release since *written*. A minor one only counts below 1.0."""
    old, new = _release(written), _release(current)
    if old is None or new is None or new <= old:
        return None
    if new[0] > old[0]:
        return "major"
    return "minor" if new[0] == 0 else None


def _release(version: str) -> tuple[int, int] | None:
    found = _VERSION.match(version)
    return (int(found[1]), int(found[2] or 0)) if found else None


@dataclass(frozen=True)
class Recheck:
    store: CheckStore
    # The current release of a technology, or "unknown".
    latest: Callable[[Technology], Awaitable[str]]
    today: date
    # False: only report what is due.
    is_fixing: bool = False
    lookup_seconds: float = LOOKUP_SECONDS

    async def inspect(self, hub: HubSnapshot) -> Rechecks:
        """Every lesson that is due, most urgent first. Never raises (NFR-3)."""
        try:
            return await self._inspect(hub)
        except Exception as exc:
            log.exception("recheck.failed")
            return Rechecks(failure=f"{type(exc).__name__}: {exc}"[:300])

    async def _inspect(self, hub: HubSnapshot) -> Rechecks:
        self.store.track_merged()
        lessons = [item for item in self.store.lessons() if hub.files.get(item.path) is not None]
        current, unchecked = await self._current({n for item in lessons for n in item.versions})
        seen = [
            self._as_seen(item, content_hash(hub.files[item.path]), current) for item in lessons
        ]
        self.store.save(now for old, now in zip(lessons, seen, strict=True) if now != old)
        found = (self._due(item, current) for item in seen)
        due = tuple(sorted((d for d in found if d is not None), key=lambda d: d.urgency))
        log.info("recheck.inspected", lessons=len(lessons), due=len(due), unchecked=len(unchecked))
        attempts = self.store.attempts(RETRY_AFTER_DAYS) if self.is_fixing else {}
        return Rechecks(due=due, unchecked=unchecked, attempts=attempts)

    def _as_seen(
        self, lesson: TrackedLesson, now: str | None, current: Mapping[str, str]
    ) -> TrackedLesson:
        """An edited lesson counts from today. A release that is not known stays as it was."""
        if lesson.content_hash in (None, now):
            return lesson.model_copy(update={"content_hash": now})
        versions = {name: current.get(name, old) for name, old in lesson.versions.items()}
        return lesson.model_copy(
            update={"checked_on": self.today, "versions": versions, "content_hash": now}
        )

    def _due(self, lesson: TrackedLesson, current: Mapping[str, str]) -> DueLesson | None:
        days = (self.today - lesson.checked_on).days
        moved = []
        for name, written in lesson.versions.items():
            kind = move(written, current.get(name, UNKNOWN_VERSION))
            if kind == "major" or (kind == "minor" and days >= MINOR_AFTER_DAYS):
                moved.append(Moved(name, written, current[name], kind == "major"))
        if not moved and days < LISTED_AFTER_DAYS:
            return None
        return DueLesson(lesson, days, tuple(sorted(moved, key=lambda m: not m.is_major)))

    async def _current(self, names: Iterable[str]) -> tuple[dict[str, str], tuple[str, ...]]:
        """The known current releases, and the technologies that could not be checked."""
        docs = load_official_docs()
        listed = {name: docs.get(name) for name in sorted(names)}
        # Without a package there is no release to look up, so nothing is missing.
        wanted = [t for t in listed.values() if t is not None and t.package]
        found = await self._look_up(self._this_week(wanted))
        gone = [name for name, technology in listed.items() if technology is None]
        missing = [t.name for t in wanted if t.name not in found]
        return found, tuple(sorted((*gone, *missing)))

    def _this_week(self, wanted: Sequence[Technology]) -> Sequence[Technology]:
        """At most ``MAX_LOOKUPS``, taking turns from week to week."""
        if len(wanted) <= MAX_LOOKUPS:
            return wanted
        start = self.today.toordinal() // 7 * MAX_LOOKUPS % len(wanted)
        return [*wanted[start:], *wanted[:start]][:MAX_LOOKUPS]

    async def _look_up(self, wanted: Sequence[Technology]) -> dict[str, str]:
        """The releases found in time. Failed lookups are left out."""
        if not wanted:
            return {}
        slots = asyncio.Semaphore(_PARALLEL_LOOKUPS)

        async def one(technology: Technology) -> str:
            async with slots:
                return await self.latest(technology)

        tasks = {t.name: asyncio.create_task(one(t)) for t in wanted}
        try:
            await asyncio.wait(tasks.values(), timeout=self.lookup_seconds)
        finally:
            for task in tasks.values():
                task.cancel()
        answers = await asyncio.gather(*tasks.values(), return_exceptions=True)
        found = {}
        for name, answer in zip(tasks, answers, strict=True):
            if isinstance(answer, BaseException):
                log.warning("recheck.lookup_failed", technology=name, error=repr(answer)[:300])
            elif answer != UNKNOWN_VERSION:
                found[name] = answer
        return found

    def choose(
        self,
        rechecks: Rechecks,
        repo_map: RepoMap,
        curriculum: Curriculum,
        open_paths: frozenset[str],
    ) -> PlacedOrder | None:
        """The order for the most urgent lesson that can be edited now, if the slot is free."""
        if not self.is_fixing:
            return None
        if any((self.today - day).days < SLOT_EVERY_DAYS for day in rechecks.attempts.values()):
            return None
        for item in rechecks.due:
            if item.path in rechecks.attempts:
                continue
            try:
                order = _work_order(item, repo_map, load_official_docs())
                placed = place(order, repo_map, curriculum, open_paths)
            except ValueError as exc:  # PlacementError, or a title that no order can hold
                log.info("recheck.not_now", path=item.path, reason=str(exc)[:300])
                continue
            if not placed.read_first:
                log.info("recheck.not_now", path=item.path, reason="no official documentation")
                continue
            log.info("recheck.chosen", path=item.path, reason=item.reason)
            return placed.model_copy(update={"is_recheck": True})
        return None


def _work_order(item: DueLesson, repo_map: RepoMap, docs: OfficialDocs) -> WorkOrder:
    """A ``deepen`` order. ``place`` adds the official pages of its technologies."""
    lesson = repo_map.get(item.path)
    if lesson is None:
        raise ValueError(f"no lesson at {item.path!r}")
    title = "".join(c for c in f"Check again: {lesson.title}" if c.isprintable())[:_MAX_TITLE]
    names = [name for name in item.lesson.versions if docs.get(name) is not None]
    changes = [
        f"Correct what changed in {m.technology} between {m.written} and {m.current}"
        for m in item.moved[:_MAX_CHANGES]
    ]
    guides = [f"{m.technology} {m.current} migration guide breaking changes" for m in item.moved]
    news = [f"{name} release notes" for name in names]
    return WorkOrder(
        operation=Operation.DEEPEN,
        target_path=item.path,
        title=title,
        objectives=(
            *changes,
            "Correct what the official documentation no longer says",
            "Keep everything that is still correct unchanged",
        ),
        closest_lessons=(item.path,),
        rationale=f"Re-check of a merged lesson: {item.reason}.",
        search_queries=tuple([*guides, *news, title][:_MAX_QUERIES]),
        technologies=tuple(names),
    )

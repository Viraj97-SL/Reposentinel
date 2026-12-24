"""Choosing the next lesson, and the plan that waits for the owner (SPEC-006, FR-11 to FR-13).

Wednesday's run stores what ``choose_lesson`` returns. ``use_plan`` takes it on Sunday, after
the same checks in code, unless the owner turned it down.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from reposentinel.curriculum.architect import NoValidOrderError, OwnerWish, propose
from reposentinel.curriculum.coverage import CoverageError, redirect_if_covered
from reposentinel.curriculum.models import (
    Curriculum,
    Frozen,
    Operation,
    PlacedOrder,
    PlacementError,
    RepoMap,
)
from reposentinel.curriculum.placement import place
from reposentinel.curriculum.refusals import RefusedTopic, refusal
from reposentinel.curriculum.repo_map import build_repo_map, render_repo_map
from reposentinel.lessons.hub import HubSnapshot
from reposentinel.lessons.llm import LessonLLM
from reposentinel.utils.logging import get_logger
from reposentinel.utils.untrusted import clean_text

log = get_logger(__name__)

REPO_MAP_CHARS = 60_000
# A longer note is refused, never cut: half a wish can say the opposite.
MAX_NOTE_CHARS = 400
# The duplicate check can turn a new title into an edit of a refused lesson.
_CHOICES = 2
# The owner may answer between reading a plan and using it. An answer is final.
_READS = 3
_MAX_REASON_CHARS = 500


class PlanStatus(StrEnum):
    PROPOSED = "proposed"
    NARROWED = "narrowed"
    REJECTED = "rejected"
    USED = "used"
    # It no longer fits the repository.
    DROPPED = "dropped"
    REPLACED = "replaced"


class LessonPlan(Frozen):
    id: int
    placed: PlacedOrder
    status: PlanStatus
    owner_note: str | None = None

    def shown(self) -> tuple[tuple[str, str], ...]:
        """Everything the owner decides on, for the email and the confirmation page."""
        order, placed = self.placed.order, self.placed
        is_new = order.operation is Operation.CREATE
        lines = (
            ("Lesson", order.title),
            ("New lesson" if is_new else "Changes the lesson", placed.path),
            ("Objectives", "; ".join(order.objectives)),
            ("Official pages", "; ".join(placed.read_first) or "none"),
            ("Closest lessons", "; ".join(order.closest_lessons)),
            ("Why", order.rationale),
            ("Note", placed.note or ""),
        )
        return tuple((name, clean_text(value)) for name, value in lines if value)


class OwnerNoteError(ValueError):
    """The owner's note cannot be used. The message is safe to show."""


def clean_note(text: str) -> str:
    """The note on one line, without invisible characters. Raises ``OwnerNoteError``."""
    # Before cleaning, which would join the words around a lone carriage return.
    note = " ".join(clean_text(" ".join(text.split())).split())
    if len(note) > MAX_NOTE_CHARS:
        raise OwnerNoteError(f"The note is too long: at most {MAX_NOTE_CHARS} characters.")
    return note


class PlanStore(Protocol):
    def waiting(self) -> LessonPlan | None:
        """The plan that can still be used, answered or not."""

    def refused(self) -> tuple[RefusedTopic, ...]:
        """The topics that the owner turned down lately."""

    def close(self, plan: LessonPlan, status: PlanStatus, reason: str | None = None) -> bool:
        """End *plan*. False if its status changed since it was read."""


class OpenPullRequests(Protocol):
    def open_paths(self) -> frozenset[str]: ...

    def open_lessons(self) -> Mapping[str, str | None]: ...


@dataclass(frozen=True)
class Shelf:
    """What exists already: a lesson that waits for a merge counts as written."""

    repo_map: RepoMap
    curriculum: Curriculum
    open_paths: frozenset[str]


def read_shelf(hub: HubSnapshot, curriculum: Curriculum, prs: OpenPullRequests) -> Shelf:
    files = {**prs.open_lessons(), **hub.files}
    return Shelf(build_repo_map(files, hub.sha, curriculum), curriculum, prs.open_paths())


async def choose_lesson(
    llm: LessonLLM,
    shelf: Shelf,
    focus: str,
    trends: str,
    refused: tuple[RefusedTopic, ...] = (),
    wish: OwnerWish | None = None,
    map_chars: int = REPO_MAP_CHARS,
) -> PlacedOrder:
    """Ask the architect for one lesson, and check it in code."""
    text = render_repo_map(shelf.repo_map, map_chars)
    reason: str | None = None
    for _ in range(_CHOICES):
        [order] = await propose(
            llm,
            text,
            shelf.repo_map,
            shelf.curriculum,
            focus,
            trends,
            1,
            shelf.open_paths,
            refused,
            wish,
        )
        placed = await redirect_if_covered(
            llm, order, shelf.repo_map, shelf.curriculum, shelf.open_paths
        )
        reason = refusal(placed, refused)
        if reason is None:
            return placed
        # Under its new title too, or the next answer could be the same.
        refused = (*refused, RefusedTopic(title=order.order.title, path=order.path))
    raise NoValidOrderError(f"no valid work order: {reason}")


@dataclass(frozen=True)
class PlanUse:
    """What came of the stored plan. All empty: there was none."""

    placed: PlacedOrder | None = None
    # Why the plan was not written, for the owner.
    note: str = ""
    # A problem that the run's health must show.
    failure: str = ""


async def use_plan(store: PlanStore, llm: LessonLLM, shelf: Shelf) -> PlanUse:
    """The stored plan if it still fits. Never raises: a new choice is always possible (FR-13)."""
    try:
        for _ in range(_READS):
            plan = store.waiting()
            if plan is None:
                return PlanUse()
            try:
                placed = await _fit(plan, llm, shelf, store.refused())
            except CoverageError:
                # Not the plan's fault, so it is kept, with the owner's note.
                raise
            except (PlacementError, NoValidOrderError) as exc:
                reason = str(exc)[:_MAX_REASON_CHARS]
                if store.close(plan, PlanStatus.DROPPED, reason):
                    log.info("lesson_plan.dropped", plan_id=plan.id, reason=reason)
                    title = plan.placed.order.title
                    return PlanUse(note=f"The plan {title!r} was not used: {reason}")
                continue
            if store.close(plan, PlanStatus.USED):
                log.info("lesson_plan.used", plan_id=plan.id, path=placed.path)
                return PlanUse(placed=placed)
        return PlanUse(failure="the plan changed each time it was read")
    except Exception as exc:
        log.exception("lesson_plan.not_used")
        return PlanUse(failure=f"{type(exc).__name__}: {exc}"[:_MAX_REASON_CHARS])


def _as_planned(plan: LessonPlan, narrowed: PlacedOrder) -> PlacedOrder:
    """*narrowed*, if it is still the lesson that the owner saw, for the reason they saw."""
    planned = plan.placed
    is_new = planned.order.operation is Operation.CREATE
    is_same = narrowed.order.operation is planned.order.operation and (
        narrowed.home.path == planned.home.path if is_new else narrowed.path == planned.path
    )
    if not is_same:
        raise PlacementError(f"the narrowed version is {narrowed.path}, not the planned lesson")
    # The reason goes into a public pull request, and a model may quote the owner's note there.
    order = narrowed.order.model_copy(update={"rationale": planned.order.rationale})
    return narrowed.model_copy(update={"order": order})


async def _fit(
    plan: LessonPlan, llm: LessonLLM, shelf: Shelf, refused: tuple[RefusedTopic, ...]
) -> PlacedOrder:
    """The plan in today's repository. Only a narrowed one needs the model."""
    order = plan.placed.order
    if plan.status is PlanStatus.NARROWED:
        wish = OwnerWish(plan=order, note=plan.owner_note or "")
        return _as_planned(plan, await choose_lesson(llm, shelf, "", "", refused, wish))
    placed = place(order, shelf.repo_map, shelf.curriculum, shelf.open_paths)
    if reason := refusal(placed, refused):
        raise PlacementError(reason)
    if placed.order.operation is not order.operation:
        raise PlacementError(placed.note or f"{placed.path} already covers it")
    return placed.model_copy(update={"note": plan.placed.note})

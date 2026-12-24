"""Plans and their links in a real Postgres (SPEC-006, FR-11, FR-12).

Skipped where no database is configured.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from typing import Any

import psycopg2
import pytest

from reposentinel.lessons.lesson_plan import LessonPlan, OwnerNoteError, PlanStatus
from reposentinel.services.lesson_memory import LessonMemory
from reposentinel.services.lesson_plans import (
    NARROW,
    PLAN_DAYS,
    PLAN_KIND,
    REFUSED_DAYS,
    REJECT,
    LessonPlans,
)
from reposentinel.services.state_store import StateStore
from tests.test_lesson_plan import OTHER_TITLE, placed

URL = os.environ.get("TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL is not set")


class Desk:
    """The plans of one repository, and the links that the owner gets."""

    def __init__(self, store: StateStore) -> None:
        self.store = store
        self.repo = f"https://github.com/o/{uuid.uuid4().hex}"
        self.plans = LessonPlans(store, f"{self.repo}.git")
        self.memory = LessonMemory(store)

    def plan(self, **changes: Any) -> tuple[LessonPlan, dict[str, str]]:
        plan = self.plans.save("run-1", placed(**changes), 123)
        assert plan is not None
        links = self.memory.issue_tokens(PLAN_KIND, str(plan.id), (REJECT, NARROW), PLAN_DAYS)
        return plan, links

    def row(self, plan: LessonPlan) -> dict[str, Any]:
        with self.store._cursor_tx() as cur:
            cur.execute("SELECT * FROM lesson_plans WHERE plan_id = %s", (plan.id,))
            found = cur.fetchone()
        assert found is not None
        return dict(found)

    def age(self, plan: LessonPlan, days: int, column: str = "created_at") -> None:
        with self.store._cursor_tx() as cur:
            cur.execute(
                f"UPDATE lesson_plans SET {column} = NOW() - make_interval(days => %s) "
                "WHERE plan_id = %s",
                (days, plan.id),
            )


@pytest.fixture()
def desk() -> Iterator[Desk]:
    store = StateStore(URL)
    store.connect()
    store.initialise_schema()
    store.initialise_schema()
    yield Desk(store)
    store.close()


def test_a_stored_plan_comes_back_as_it_was(desk: Desk) -> None:
    """FR-11."""
    plan, _ = desk.plan()
    assert desk.plans.waiting() == plan and plan.placed == placed()
    assert plan.status is PlanStatus.PROPOSED and desk.row(plan)["total_tokens"] == 123
    assert LessonPlans(desk.store, desk.repo + "-other").waiting() is None


def test_opening_a_link_changes_nothing(desk: Desk) -> None:
    """FR-12, AC-4."""
    plan, links = desk.plan()
    for action, token in links.items():
        found = desk.memory.open_decision(token)
        assert found is not None and (found.kind, found.action) == (PLAN_KIND, action)
        assert desk.memory.get_plan(int(found.subject)) == plan
    assert desk.plans.waiting() == plan


def test_a_rejected_plan_is_refused_for_eight_weeks(desk: Desk) -> None:
    """FR-12, AC-14."""
    plan, links = desk.plan()
    assert desk.memory.decide(links[REJECT])
    assert desk.plans.waiting() is None
    [topic] = desk.plans.refused()
    assert (topic.title, topic.path) == (plan.placed.order.title, plan.placed.path)
    desk.age(plan, REFUSED_DAYS - 1, "decided_at")
    assert desk.plans.refused() == (topic,)
    desk.age(plan, REFUSED_DAYS, "decided_at")
    assert desk.plans.refused() == () and REFUSED_DAYS == 56


def test_a_narrowed_plan_keeps_the_redacted_note(desk: Desk) -> None:
    """FR-12, NFR-1."""
    _, links = desk.plan()
    key = "ghp_" + "a" * 30
    assert desk.memory.decide(links[NARROW], f"Only BM25 {key} me@example.com")
    plan = desk.plans.waiting()
    assert plan is not None and plan.status is PlanStatus.NARROWED
    assert plan.owner_note is not None and plan.owner_note.startswith("Only BM25 ")
    assert "me@example.com" not in plan.owner_note
    assert key not in plan.owner_note and desk.plans.refused() == ()


def test_one_answer_ends_every_link_of_the_plan(desk: Desk) -> None:
    """FR-12."""
    for first, second in ((REJECT, NARROW), (NARROW, REJECT)):
        _, links = desk.plan()
        assert desk.memory.decide(links[first], "Only BM25")
        for token in (links[first], links[second]):
            assert desk.memory.open_decision(token) is None
            assert desk.memory.decide(token, "Only BM25") is None
        waiting = desk.plans.waiting()
        assert waiting is None or desk.plans.close(waiting, PlanStatus.USED)


def test_narrowing_without_a_note_leaves_the_link_open(desk: Desk) -> None:
    """FR-12."""
    plan, links = desk.plan()
    with pytest.raises(OwnerNoteError):
        desk.memory.decide(links[NARROW])
    assert desk.plans.waiting() == plan
    assert desk.memory.decide(links[NARROW], "Only BM25")


@pytest.mark.parametrize("status", [PlanStatus.USED, PlanStatus.DROPPED])
def test_links_stop_when_the_plan_is_used_or_dropped(desk: Desk, status: PlanStatus) -> None:
    """FR-12."""
    plan, links = desk.plan()
    assert desk.plans.close(plan, status, "why") and not desk.plans.close(plan, status)
    for token in links.values():
        assert desk.memory.decide(token, "Only BM25") is None
    assert desk.memory.get_plan(plan.id) is None
    assert desk.row(plan)["status"] == status.value and desk.row(plan)["reason"] == "why"
    assert desk.plans.refused() == ()


def test_a_new_plan_replaces_the_old_one_and_its_links(desk: Desk) -> None:
    """FR-11, FR-12."""
    old, links = desk.plan()
    new, _ = desk.plan(title=OTHER_TITLE)
    assert desk.plans.waiting() == new and desk.row(old)["status"] == "replaced"
    assert desk.memory.decide(links[REJECT]) is None and desk.plans.refused() == ()


def test_a_narrowed_plan_is_not_replaced(desk: Desk) -> None:
    """FR-12: until it is too old."""
    old, links = desk.plan()
    desk.memory.decide(links[NARROW], "Only BM25")
    assert desk.plans.save("run-2", placed(title=OTHER_TITLE), 1) is None
    desk.age(old, PLAN_DAYS)
    assert desk.plans.waiting() is None
    assert desk.plans.save("run-2", placed(title=OTHER_TITLE), 1) is not None


def test_an_old_plan_is_not_used_and_its_links_are_dead(desk: Desk) -> None:
    """FR-12: two Sundays."""
    plan, links = desk.plan()
    desk.age(plan, PLAN_DAYS - 1)
    assert desk.plans.waiting() is not None
    desk.age(plan, PLAN_DAYS)
    assert desk.plans.waiting() is None and desk.memory.decide(links[REJECT]) is None


def test_an_answer_beats_a_run_that_read_the_plan_before(desk: Desk) -> None:
    """FR-12, AC-14."""
    plan, links = desk.plan()
    desk.memory.decide(links[REJECT])
    assert not desk.plans.close(plan, PlanStatus.USED)
    assert len(desk.plans.refused()) == 1


def test_only_one_plan_of_a_repository_can_wait(desk: Desk) -> None:
    """FR-11: two jobs at the same time."""
    plan, _ = desk.plan()
    with pytest.raises(psycopg2.errors.UniqueViolation), desk.store._cursor_tx() as cur:
        cur.execute(
            """INSERT INTO lesson_plans (repo, run_id, placed_json, total_tokens)
               SELECT repo, run_id, placed_json, 0 FROM lesson_plans WHERE plan_id = %s""",
            (plan.id,),
        )


def test_plans_outlive_the_logs_of_their_run(desk: Desk) -> None:
    """Section 8."""
    run_id = str(uuid.uuid4())
    desk.store.create_run(run_id, {"workflow": "lesson-plan"})
    plan = desk.plans.save(run_id, placed(), 1)
    with desk.store._cursor_tx() as cur:
        cur.execute("DELETE FROM pipeline_runs WHERE run_id = %s", (run_id,))
    assert desk.plans.waiting() == plan

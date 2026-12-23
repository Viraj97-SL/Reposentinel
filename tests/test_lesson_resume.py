"""Continuing a lesson after a failure (SPEC-002, FR-4, AC-5)."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from reposentinel.curriculum.coverage import CoverageAnswer
from reposentinel.curriculum.models import Operation
from reposentinel.lessons.author import CellEditPlan
from reposentinel.lessons.models import Cell, LessonStoppedError
from reposentinel.lessons.notebook_edit import build_notebook
from reposentinel.lessons.resume import CONTINUE_WITHIN, SavedLesson
from reposentinel.schemas.core import LLMUsage
from tests.test_lesson_run import runs
from tests.test_lesson_workflow import BAD, FAIL, GOOD, NEW, PASS, RAG, Run, order


def failed_at_publishing(
    waiting: dict[str, str | None] | None = None, **changes: Any
) -> tuple[Run, SavedLesson]:
    first = Run(order(**changes)) if changes else Run()
    first.publisher.waiting = waiting or {}

    def refuse(*args: Any) -> int:
        raise LessonStoppedError("GitHub is down")

    first.publisher.publish = refuse  # type: ignore[method-assign]
    result = first.go()
    assert "GitHub is down" in str(result.error)
    saved = first.saves[-1]
    assert saved is not None
    # What the database gives back.
    return first, SavedLesson.model_validate_json(saved.model_dump_json())


def second_run(saved: SavedLesson) -> Run:
    run = Run()
    run.saved = saved
    return run


def test_continuing_after_a_publishing_failure_repeats_no_model_call() -> None:
    """AC-5: and exactly one pull request exists."""
    _, saved = failed_at_publishing()
    run = second_run(saved)
    run.research = AsyncMock(side_effect=AssertionError)
    result = run.go()
    assert result.ready, result.error
    assert run.llm.prompts == [] and len(run.reviews) == 3
    assert len(run.publisher.published) == 1
    # The cost of both runs is shown, not only the second.
    assert "2,468" in run.publisher.published[0][3]


def test_a_finished_lesson_leaves_nothing_to_continue() -> None:
    run = Run()
    assert run.go().ready and run.saves[-1] is None


def test_a_failed_notebook_is_not_continued() -> None:
    """Its draft pull request already holds the work."""
    run = Run(runs=(FAIL, FAIL, FAIL))
    run.go()
    assert run.saves[-1] is None


def test_a_rejected_lesson_is_not_continued() -> None:
    run = Run(reviews=(BAD, BAD))
    run.go()
    assert run.publisher.published == [] and run.saves[-1] is None


def test_research_is_kept_when_writing_fails() -> None:
    first = Run()
    first.llm.answers.clear()
    first_order = Run()
    first.llm.answers.update(
        {k: v for k, v in first_order.llm.answers.items() if "Order" in k.__name__}
    )
    first.llm.answers.update(
        {k: v for k, v in first_order.llm.answers.items() if "Coverage" in k.__name__}
    )
    first.go()
    saved = first.saves[-1]
    assert saved is not None and saved.notes is not None and saved.draft is None
    run = second_run(saved)
    run.research = AsyncMock(side_effect=AssertionError)
    assert run.go().ready


def test_a_lesson_is_continued_only_once() -> None:
    _, saved = failed_at_publishing()
    run = second_run(saved)
    run.publisher.publish = lambda *a: (_ for _ in ()).throw(LessonStoppedError("still down"))  # type: ignore[method-assign]
    assert not run.go().ready
    assert run.saves == []


def test_a_lesson_someone_else_added_meanwhile_is_dropped() -> None:
    _, saved = failed_at_publishing()
    run = second_run(saved)
    run.files[NEW] = run.files[RAG]
    result = run.go()
    # It started again, and the new choice became an edit that keeps the other text.
    assert result.runs == 1 and run.llm.prompts
    assert result.placed is not None and result.placed.order.operation is Operation.DEEPEN
    assert "Old text" in run.publisher.published[0][0][NEW]


def test_an_edited_original_is_never_overwritten() -> None:
    _, saved = failed_at_publishing(
        operation=Operation.DEEPEN, target_path=RAG, title="Advanced RAG"
    )
    assert saved.placed.path == RAG
    run = second_run(saved)
    run.files[RAG] = str(run.files[RAG]).replace("Old text", "Corrected text")
    run.go()
    assert all(RAG not in files for files, *_ in run.publisher.published)


def test_an_open_pull_request_for_the_lesson_blocks_a_second_one() -> None:
    """AC-5."""
    _, saved = failed_at_publishing()
    run = second_run(saved)
    run.publisher.open_paths = lambda: frozenset({NEW})  # type: ignore[method-assign]
    run.go()
    assert all(NEW not in files for files, *_ in run.publisher.published)


def test_saved_lesson_skips_the_planner() -> None:
    _, saved = failed_at_publishing()
    made = runs(second_run(saved).workflow())
    made._store.take_lesson_progress.return_value = saved.model_dump(mode="json")
    assert asyncio.run(made.run_lesson())
    made._lesson_plan.assert_not_awaited()
    assert made._lesson_workflow.call_args.args[4] == saved


def test_broken_storage_does_not_stop_a_lesson() -> None:
    made = runs(Run().workflow())
    made._store.take_lesson_progress.side_effect = RuntimeError("gone")
    made._store.save_lesson_progress.side_effect = RuntimeError("gone")
    made._save_lesson("run", None)
    assert asyncio.run(made.run_lesson())
    made._lesson_plan.assert_awaited_once()


def test_unreadable_saved_lesson_is_ignored() -> None:
    made = runs(Run().workflow())
    made._store.take_lesson_progress.return_value = {"placed": "from an older version"}
    assert asyncio.run(made.run_lesson())


def test_an_outage_while_revising_keeps_the_work() -> None:
    first = Run(reviews=(BAD,))
    first.llm.answers[CellEditPlan] = []
    result = first.go()
    assert result.step == "revising" and not result.is_rejected
    saved = first.saves[-1]
    assert saved is not None and saved.draft is not None and saved.review == BAD


def test_a_rejected_draft_is_revised_and_not_simply_reviewed_again() -> None:
    """FR-11: live run 7 passed the draft that run 6 had rejected, by asking once more."""
    first = Run(reviews=(BAD,))
    first.llm.answers[CellEditPlan] = []
    first.go()
    saved = first.saves[-1]
    assert saved is not None and saved.review == BAD
    run = second_run(SavedLesson.model_validate_json(saved.model_dump_json()))
    run.reviews = [GOOD]
    assert run.go().ready and run.reviews == []
    assert "wrong idf" in run.llm.prompts[0]
    assert saved.draft is not None and run.compared[0][0] != saved.draft.content


def test_an_outage_before_continuing_keeps_the_saved_lesson() -> None:
    """GitHub was down when publishing, and is still down a week later."""
    _, saved = failed_at_publishing()
    run = second_run(saved)
    run.publisher.open_paths = lambda: (_ for _ in ()).throw(LessonStoppedError("down"))  # type: ignore[method-assign]
    assert not run.go().ready
    assert run.saves == [saved]


def test_nothing_is_left_to_continue_while_the_notebook_runs() -> None:
    """A crash in that wait must not lead to a second pull request."""
    run = Run()
    seen: list[SavedLesson | None] = []

    async def notebook(head: str, path: str) -> Any:
        seen.append(run.saves[-1])
        return PASS

    run._notebook = notebook  # type: ignore[method-assign]
    assert run.go().ready and seen == [None]


def test_setup_failure_puts_the_saved_lesson_back() -> None:
    _, saved = failed_at_publishing()
    made = runs(None)
    made._store.take_lesson_progress.return_value = saved.model_dump(mode="json")
    made._lesson_workflow = MagicMock(side_effect=RuntimeError("bad setting"))
    assert not asyncio.run(made.run_lesson())
    stored = made._store.save_lesson_progress.call_args.args[1]
    assert SavedLesson.model_validate_json(stored) == saved


def test_a_lesson_not_yet_checked_for_duplicates_is_not_saved() -> None:
    """Continuing it would skip that check and could repeat an existing lesson."""
    first = Run()
    first.llm.answers[CoverageAnswer] = []
    result = first.go()
    assert result.step == "choosing a lesson" and result.error
    assert first.saves == []


def test_the_cost_of_the_step_that_failed_is_kept() -> None:
    first = Run()
    first.llm.answers[CellEditPlan] = []
    first.reviews = [BAD]
    spent = iter(range(100, 10_000, 100))
    workflow = replace(first.workflow(), usage=lambda: LLMUsage(total_tokens=next(spent)))
    asyncio.run(workflow.run("focus", 2_700))
    totals = [saved.usage.total_tokens for saved in first.saves if saved]
    # Chosen, researched and written, and then once more when revising failed.
    assert totals == [100, 200, 300, 400]


def test_a_crash_while_reviewing_leaves_the_draft_saved() -> None:
    """A killed process runs no clean-up, so the draft must already be stored."""
    first = Run()
    seen: list[SavedLesson | None] = []

    async def crash(*args: Any) -> Any:
        seen.extend(first.saves)
        raise RuntimeError("killed")

    first._review = crash  # type: ignore[method-assign]
    first.go()
    assert seen[-1] is not None and seen[-1].draft is not None


def test_the_real_workflow_receives_the_saved_lesson() -> None:
    _, saved = failed_at_publishing()
    made = runs(None)
    assert made._lesson_workflow("run", MagicMock(), {}, 99.0, saved).saved == saved


def test_putting_a_lesson_back_does_not_make_it_younger() -> None:
    _, saved = failed_at_publishing()
    old = saved.model_copy(update={"saved_at": datetime.now(UTC) - timedelta(days=8)})
    run = second_run(old)
    run.publisher.open_paths = lambda: (_ for _ in ()).throw(LessonStoppedError("down"))  # type: ignore[method-assign]
    run.go()
    back = run.saves[-1]
    assert back is not None and back.saved_at == old.saved_at


def test_old_research_is_not_continued() -> None:
    _, saved = failed_at_publishing()
    long_ago = datetime.now(UTC) - CONTINUE_WITHIN - timedelta(hours=1)
    made = runs(Run().workflow())
    old = saved.model_copy(update={"saved_at": long_ago})
    made._store.take_lesson_progress.return_value = old.model_dump(mode="json")
    assert asyncio.run(made.run_lesson())
    made._lesson_plan.assert_awaited_once()
    assert made._lesson_workflow.call_args.args[4] is None


def test_a_lesson_numbered_after_a_waiting_one_can_be_continued() -> None:
    """It was dropped, because the check did not count the lesson in the open pull request."""
    path = "03_AI_Engineer/intermediate/02_prompt_caching.ipynb"
    cell = Cell(kind="markdown", source="# Prompt Caching\n\nCosts.")
    waiting: dict[str, str | None] = {path: build_notebook([cell], path)}
    _, saved = failed_at_publishing(waiting)
    assert saved.placed.path.endswith("/03_retrieval_from_scratch.ipynb")
    run = second_run(saved)
    run.publisher.waiting = waiting
    result = run.go()
    assert result.ready and result.runs == 2

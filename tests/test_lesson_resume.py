"""Continuing a lesson after a failure (SPEC-002, FR-4, AC-5)."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock

from reposentinel.curriculum.models import Operation
from reposentinel.lessons.models import LessonStoppedError
from reposentinel.lessons.resume import SavedLesson
from tests.test_lesson_run import runs
from tests.test_lesson_workflow import BAD, FAIL, NEW, RAG, Run, order


def failed_at_publishing(**changes: Any) -> tuple[Run, SavedLesson]:
    first = Run(order(**changes)) if changes else Run()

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

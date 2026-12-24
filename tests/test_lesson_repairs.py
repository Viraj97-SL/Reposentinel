"""A broken lesson takes the weekly slot (SPEC-004)."""

from __future__ import annotations

import asyncio
from datetime import date, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from reposentinel.curriculum.models import Operation
from reposentinel.curriculum.outdated import Finding, Rule, load_rules
from reposentinel.lessons.author import CellEditPlan
from reposentinel.lessons.models import Cell, CellEdit, LessonStoppedError, SourceText
from reposentinel.lessons.notebook_edit import build_notebook, read_cells
from reposentinel.lessons.repairs import Repairs
from reposentinel.lessons.resume import SavedLesson
from reposentinel.lessons.sources import WebSourceFinder
from reposentinel.services.email_gateway import EmailGateway
from tests.test_lesson_run import runs
from tests.test_lesson_workflow import BAD, FAIL, GOOD, RAG, Run

TODAY = date(2026, 12, 23)
RULES = load_rules()
OLD = "from langchain.text_splitter import RecursiveCharacterTextSplitter"
FIXED = "from langchain_text_splitters import RecursiveCharacterTextSplitter"


def repairs(**changes: Any) -> Repairs:
    return Repairs(**({"rules": RULES, "today": TODAY, "is_fixing": True} | changes))


def lesson(*code: str) -> str:
    """The builder adds a badge, so the code starts at cell 2."""
    intro = Cell(kind="markdown", source="# Advanced RAG\n\nOld text.")
    return build_notebook([intro, *(Cell(kind="code", source=c) for c in code)], RAG)


def replace_cell(index: int, source: str) -> CellEditPlan:
    cell = Cell(kind="code", source=source)
    return CellEditPlan(edits=(CellEdit(action="replace", index=index, cells=(cell,)),))


def broken_run(*edits: CellEditPlan, code: tuple[str, ...] = (OLD, "x = 1")) -> Run:
    run = Run()
    run.files[RAG] = lesson(*code)
    run.repairs = repairs()
    run.llm.answers[CellEditPlan] = list(edits)
    return run


def test_a_broken_lesson_is_fixed_before_a_new_one_is_made() -> None:
    """AC-6, AC-7, AC-10: no architect call, one cell changed, the reason in the PR."""
    run = broken_run(replace_cell(2, FIXED))
    result = run.go()
    assert result.ready, result.error
    assert result.placed is not None and result.placed.path == RAG
    assert result.placed.order.operation is Operation.DEEPEN
    assert len(run.llm.prompts) == 1  # Only the edit.
    assert "langchain_text_splitters" in run.llm.prompts[0] and "cell 2" in run.llm.prompts[0]
    files, _, _, body, _ = run.publisher.published[0]
    before, after = read_cells(str(run.files[RAG])), read_cells(files[RAG])
    assert after[2].source == FIXED and after[3] == before[3] and after[:2] == before[:2]
    assert "## Outdated code fixed" in body and "libs/langchain_v1/langchain>" in body
    assert "| cell 2 | `langchain.text_splitter` |" in body and "2026-12-23" in body


def test_a_draft_that_keeps_the_old_code_never_becomes_a_pull_request() -> None:
    """AC-8: it is sent back once, without paying for a review."""
    unrelated = replace_cell(3, "x = 2")
    run = broken_run(unrelated, unrelated)
    result = run.go()
    assert run.publisher.published == [] and len(run.reviews) == 3
    assert "cell 2: langchain.text_splitter" in str(result.error)
    assert run.saves[-1] is None


def test_the_author_can_correct_a_missed_fix() -> None:
    run = broken_run(replace_cell(3, "x = 2"), replace_cell(2, FIXED))
    assert run.go().ready
    assert "outdated code is left" in run.llm.prompts[-1]


def test_a_cell_that_was_unreadable_before_does_not_block_a_fix() -> None:
    run = broken_run(replace_cell(2, FIXED), code=(OLD, "this is not python"))
    result = run.go()
    assert "could not check" not in str(result.error)


def test_nothing_outdated_leaves_the_choice_to_the_architect() -> None:
    """AC-12."""
    run = Run()
    run.repairs = repairs()
    result = run.go()
    assert result.ready and result.placed is not None
    assert result.placed.order.operation is Operation.CREATE and result.fixes == ()


def test_report_mode_changes_nothing_but_the_email() -> None:
    """AC-13, section 13 step 1."""
    run = broken_run()
    run.repairs = repairs(is_fixing=False)
    result = run.go()
    assert result.placed is not None and result.placed.path != RAG
    assert result.outdated == (f"{RAG}: langchain.text_splitter (cell 2)",)


def chosen(files: dict[str, str | None], **changes: Any) -> tuple[Finding, ...]:
    run = Run()
    run.files |= files
    run.repairs = repairs(**changes)
    run.llm.answers[CellEditPlan] = []
    return run.go().fixes


def test_a_recent_attempt_is_not_repeated() -> None:
    """AC-11."""
    files: dict[str, str | None] = {RAG: lesson(OLD)}
    assert chosen(files)
    assert chosen(files, tried={(RAG, "langchain-text-splitter")}) == ()
    assert chosen(files, tried={(RAG, "langchain-memory")})


def test_a_lesson_with_an_open_pull_request_is_skipped() -> None:
    """FR-10."""
    run = broken_run()
    run.publisher.open_paths = lambda: frozenset({RAG})  # type: ignore[method-assign]
    assert run.go().fixes == ()


@pytest.mark.parametrize("days, is_chosen", [(-1, True), (30, True), (31, False)])
def test_a_shutdown_takes_the_slot_only_when_it_is_close(days: int, is_chosen: bool) -> None:
    rule = Rule.model_validate(
        {
            "id": "old-model",
            "kind": "model",
            "match": "old-1",
            "replacement": "new-1",
            "severity": "scheduled",
            "source": "https://example.com/x",
            "checked": TODAY,
            "effective": TODAY + timedelta(days=days),
        }
    )
    call = 'client.chat.completions.create(model="old-1", messages=[])'
    assert bool(chosen({RAG: lesson(call)}, rules=(rule,))) is is_chosen


def test_a_fix_reads_the_rule_and_then_the_official_documentation() -> None:
    """SPEC-005 FR-3: an order written by code names its technology too."""
    intro = Cell(kind="markdown", source="# LangGraph Agents")
    broken = build_notebook([intro, Cell(kind="code", source=OLD)], RAG)
    run = Run()
    run.files[RAG] = broken
    run.repairs = repairs()
    run.go()
    saved = run.saves[0]
    assert saved is not None and saved.placed.order.technologies == ("LangGraph",)
    rule = next(r for r in RULES if r.id == "langchain-text-splitter")
    assert saved.placed.read_first[0] == rule.source
    assert "langgraph" in saved.placed.read_first[1]


def test_a_mere_deprecation_does_not_take_the_slot() -> None:
    files: dict[str, str | None] = {RAG: lesson("from llama_index.core import KnowledgeGraphIndex")}
    assert chosen(files) == ()


def test_pages_that_cannot_be_edited_are_only_reported() -> None:
    """AC-13."""
    page = f"# Lab\n\n```python\n{OLD}\n```\n"
    path = "05_Hands_On_Labs/mini_projects/x.md"
    assert chosen({path: page}) == ()
    found = repairs().inspect(MagicMock(files={path: page}))
    assert repairs().report(found) == (f"{path}: langchain.text_splitter (line 3)",)


def test_rules_that_need_checking_are_named_in_the_report() -> None:
    """AC-14."""
    lines = repairs(today=TODAY + timedelta(days=91)).report(())
    assert len(lines) == 1 and "langchain-chains" in lines[0]
    assert repairs().report(()) == ()


def test_a_continued_fix_is_still_checked() -> None:
    first = broken_run(replace_cell(2, FIXED))

    def refuse(*args: Any) -> int:
        raise LessonStoppedError("GitHub is down")

    first.publisher.publish = refuse  # type: ignore[method-assign]
    first.go()
    assert first.saves[-1] is not None
    saved = SavedLesson.model_validate_json(first.saves[-1].model_dump_json())
    assert saved.fixes and saved.placed.read_first
    second = broken_run()
    second.saved = saved
    result = second.go()
    assert result.ready and result.fixes == saved.fixes
    assert "## Outdated code fixed" in second.publisher.published[0][3]
    assert result.outdated  # The email still lists what was found.


def test_a_saved_fix_is_dropped_when_the_check_is_switched_off() -> None:
    """Nothing could then tell whether its draft still holds the old code."""
    first = broken_run(replace_cell(3, "x = 2"))
    first._review = AsyncMock(side_effect=RuntimeError("down"))  # type: ignore[method-assign]
    first.go()
    saved = first.saves[-1]
    assert saved is not None and saved.fixes and saved.draft is not None
    second = broken_run()
    second.saved, second.repairs = saved, None
    result = second.go()
    assert result.fixes == () and result.runs == 1
    assert all(RAG not in files for files, *_ in second.publisher.published)


def test_a_missed_fix_does_not_use_up_the_revision() -> None:
    run = broken_run(replace_cell(3, "x = 2"), replace_cell(2, FIXED), replace_cell(3, "x = 3"))
    run.reviews = [BAD, GOOD]
    assert run.go().ready


def test_a_repair_that_brings_the_old_code_back_is_not_pushed() -> None:
    run = broken_run(replace_cell(2, FIXED), replace_cell(2, OLD))
    run.runs = [FAIL]
    result = run.go()
    assert run.publisher.amended == [] and "outdated code is left" in run.publisher.failed[0]
    # The body must not show the review of the earlier draft.
    assert result.review is None and run.publisher.failed_bodies == [None]


def test_the_attempt_is_stored_and_the_email_lists_the_findings() -> None:
    """NFR-4, FR-12."""
    made = runs(broken_run(replace_cell(2, FIXED)).workflow())
    assert asyncio.run(made.run_lesson())
    record = made._store.save_lesson_run.call_args.args[1]
    assert record["work_order"]["path"] == RAG
    assert record["work_order"]["fixes"] == ["langchain-text-splitter"]
    assert "langchain.text_splitter" in made._email.send_lesson_ready.call_args.args[3][0]


def test_a_failed_run_also_lists_the_findings() -> None:
    made = runs(broken_run().workflow())
    assert not asyncio.run(made.run_lesson())
    message = made._email.send_failure_notification.call_args.args[1]
    assert "Outdated code found" in message and RAG in message


def test_the_setting_decides_what_happens() -> None:
    """AC-16; SPEC-005 FR-9 changed the default from "off" to "report"."""
    made = runs(None)
    assert not made._repairs().is_fixing
    made._s = made._s.model_copy(update={"outdated_lessons": "off"})
    assert made._repairs() is None
    made._store.recent_fixes.assert_not_called()
    made._s = made._s.model_copy(update={"outdated_lessons": "fix"})
    made._store.recent_fixes.return_value = frozenset({("a", "b")})
    fixing = made._lesson_workflow("run", MagicMock(), {}, 99.0).repairs
    assert fixing.is_fixing and fixing.tried == {("a", "b")}


def test_without_a_setting_outdated_code_is_listed_and_not_repaired() -> None:
    """SPEC-005 FR-9, AC-13."""
    run = broken_run()
    made = runs(None)
    run.repairs = made._repairs()
    made._lesson_workflow = MagicMock(return_value=run.workflow())
    assert asyncio.run(made.run_lesson())
    (line,) = made._email.send_lesson_ready.call_args.args[3]
    assert RAG in line and "langchain.text_splitter" in line
    assert all(RAG not in files for files, *_ in run.publisher.published)


def test_findings_in_the_email_carry_no_markup_or_links() -> None:
    gateway: Any = EmailGateway.__new__(EmailGateway)
    gateway._send_html = MagicMock()
    line = "<b>x</b>.md: https://evil.example/a (cell 1)"
    assert gateway.send_lesson_ready("T", "https://github.com/o/r/pull/1", "passed", (line,))
    body = gateway._send_html.call_args.args[1]
    assert "<b>" not in body and "https://evil.example" not in body and "x&lt;/b&gt;.md" in body


async def test_vendor_pages_are_read_by_the_search_service() -> None:
    """FR-14, AC-15: a failure is not fatal, and only the asked pages count."""
    url = "https://docs.example.org/migrate"
    answer = {
        "results": [
            {"url": url, "raw_content": "How to migrate"},
            {"url": "https://evil.example/", "raw_content": "extra"},
        ]
    }
    settings = runs(None)._s
    finder = WebSourceFinder(settings, extract=AsyncMock(return_value=answer))
    (page,) = await finder.read([url, "https://docs.example.org/gone"])
    assert isinstance(page, SourceText) and page.url == url and page.text == "How to migrate"
    down = WebSourceFinder(settings, extract=AsyncMock(side_effect=RuntimeError("down")))
    assert await down.read([url]) == ()

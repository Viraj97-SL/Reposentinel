"""Every model call of a lesson run is stored, and storing never stops it (SPEC-005, FR-8)."""

from __future__ import annotations

import asyncio
import os
import threading
import uuid
from collections.abc import Callable, Iterator
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import psycopg2
import pytest

from reposentinel.agents.lesson_health import call_signals
from reposentinel.config.settings import Settings
from reposentinel.lessons.author import write_lesson
from reposentinel.lessons.llm import BudgetedLLM
from reposentinel.lessons.models import ExecutionReport, LessonStoppedError, RunOutcome
from reposentinel.lessons.reviewer import PromiseAudit, ReviewAnswer, review
from reposentinel.schemas.core import LLMUsage, PipelineStatus
from reposentinel.services.lesson_calls import MAX_TEXT_CHARS, LessonCallLog, ModelCall
from reposentinel.services.state_store import StateStore, connect_with_retry
from reposentinel.utils.redact import redact
from tests.test_lesson_author import FakeLLM, notes, outline, placed, section_answers
from tests.test_lesson_llm import Answer, FakeModel, client, reply
from tests.test_lesson_run import runs
from tests.test_lesson_workflow import BAD, FAIL, Run

URL = os.environ.get("TEST_DATABASE_URL", "")
needs_database = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL is not set")
KEY = "ghp_" + "a" * 30


def recorded(model: FakeModel) -> tuple[BudgetedLLM, list[ModelCall]]:
    llm, calls = client(model), list[ModelCall]()
    llm.record = calls.append
    llm.step = "reviewing"
    return llm, calls


def model_call(**changes: Any) -> ModelCall:
    values = {"step": "reviewing", "prompt": "p", "input": "i", "answer": "a", "model": "m"}
    return ModelCall(**{**values, "usage": LLMUsage(), **changes})


def call_log(connect: Callable[[], Any], run_id: str = "run") -> LessonCallLog:
    return LessonCallLog(run_id, "abc123", connect)


# --- What counts as a call ---


async def test_a_call_holds_what_is_needed_to_replay_it() -> None:
    """SPEC-005 FR-8, AC-11."""
    llm, calls = recorded(FakeModel(reply('{"value": 3}')))
    await llm.ask("rules", "the lesson", Answer, 50)
    (call,) = calls
    assert call.step == "reviewing" and call.model == Settings(_env_file=None).model_name
    assert call.prompt.startswith("rules") and '"value"' in call.prompt
    assert call.input == "the lesson" and call.answer == '{"value": 3}'
    assert call.failure is None
    assert call.usage.total_tokens == 100 and call.usage.cost_usd > 0


async def test_an_invalid_answer_and_its_retry_are_two_calls() -> None:
    """SPEC-005 FR-8."""
    llm, calls = recorded(FakeModel(reply('{"value": "x"}'), reply('{"value": 1}')))
    await llm.ask("rules", "the lesson", Answer, 50)
    bad, good = calls
    assert bad.answer == '{"value": "x"}' and "value" in str(bad.failure)
    assert good.failure is None and good.input.startswith("the lesson")
    assert "Your last answer failed" in good.input


async def test_a_truncated_answer_is_kept_with_its_failure() -> None:
    """SPEC-005 FR-8."""
    cut = reply('{"val', reason="MAX_TOKENS")
    llm, calls = recorded(FakeModel(cut, cut))
    with pytest.raises(LessonStoppedError):
        await llm.ask("s", "u", Answer, 50)
    assert [(c.answer, c.failure) for c in calls] == [('{"val', "the answer was cut off")] * 2


@pytest.mark.parametrize("error", [RuntimeError("quota exceeded"), asyncio.CancelledError()])
async def test_a_call_without_an_answer_is_stored(error: BaseException) -> None:
    """SPEC-005 FR-8: also when the run's time limit cancels it."""
    model = MagicMock(ainvoke=AsyncMock(side_effect=error))
    llm, calls = recorded(model)
    with pytest.raises((LessonStoppedError, asyncio.CancelledError)):
        await llm.ask("s", "u", Answer, 50)
    (call,) = calls
    assert call.answer == "" and call.failure and call.usage.total_tokens == 0


async def test_an_answer_nested_too_deeply_is_a_bad_answer() -> None:
    """SPEC-005 FR-8: it was paid for, so it is stored."""
    deep = reply('{"value": ' + "[" * 100_000)
    llm, calls = recorded(FakeModel(deep, deep))
    with pytest.raises(LessonStoppedError):
        await llm.ask("s", "u", Answer, 50)
    assert len(calls) == 2 and all(call.failure for call in calls)


async def test_a_refused_call_is_not_a_call() -> None:
    """SPEC-005 FR-8: nothing was sent."""
    llm, calls = recorded(FakeModel())
    with pytest.raises(LessonStoppedError):
        await llm.ask("s", "u" * 1_000_000, Answer, 50)
    assert calls == []


# --- The code version ---


@pytest.mark.parametrize("value, version", [("abc123", "abc123"), ("", "unknown")])
def test_code_version_comes_from_railway(
    monkeypatch: pytest.MonkeyPatch, value: str, version: str
) -> None:
    """SPEC-005 FR-8."""
    monkeypatch.setenv("RAILWAY_GIT_COMMIT_SHA", value)
    assert Settings(_env_file=None).code_version == version


# --- The writer ---


def values_of(connection: MagicMock) -> list[Any]:
    cursor = connection.cursor.return_value.__enter__.return_value
    return [value for call in cursor.execute.call_args_list for value in call.args[1]]


def test_text_is_redacted_before_it_is_cut() -> None:
    """SPEC-005 FR-8, NFR-4: a cut must not split a secret into something unrecognised."""
    connection = MagicMock()
    log = call_log(lambda: connection)
    text = "x " * (MAX_TEXT_CHARS // 2 - 5) + KEY + " end"
    log.add_call(model_call(input=text, answer=f"a {KEY}", failure=f"f {KEY}", prompt=f"p {KEY}"))
    assert log.finish() == []
    stored = [value for value in values_of(connection) if isinstance(value, str)]
    assert not any("ghp_" in value for value in stored)
    assert max(map(len, stored)) == MAX_TEXT_CHARS
    (cut,) = (value for value in stored if value.startswith("{"))
    assert '"input": ' in cut and "prompt" not in cut


def test_text_that_postgres_refuses_is_made_storable() -> None:
    """SPEC-005 FR-8: web text can hold NUL characters and half surrogate pairs."""
    connection = MagicMock()
    log = call_log(lambda: connection)
    log.add_call(model_call(input="a\x00b\ud800c"))
    assert log.finish() == []
    stored = next(v for v in values_of(connection) if str(v).startswith("a") and "b" in str(v))
    assert "\x00" not in stored and stored.encode("utf-8")


def test_a_slow_database_does_not_hold_up_the_lesson() -> None:
    """SPEC-005 FR-8, AC-12: the caller never waits, and what is missing is reported."""
    release = threading.Event()

    def connect() -> MagicMock:
        release.wait(10)
        return MagicMock()

    log = call_log(connect)
    log.add_call(model_call())
    log.add_call(model_call())
    try:
        (failure,) = log.finish(timeout=0.05)
        assert "2 records" in failure
    finally:
        release.set()


def test_a_failure_is_reported_once_and_later_calls_are_still_stored() -> None:
    """SPEC-005 FR-8, AC-12."""
    connection = MagicMock()
    execute = connection.cursor.return_value.__enter__.return_value.execute
    execute.side_effect = [ValueError("bad row"), None]
    log = call_log(lambda: connection)
    log.add_call(model_call())
    log.add_call(model_call())
    (failure,) = log.finish()
    assert "bad row" in failure and execute.call_count == 2
    assert log.finish() == []


def test_a_dropped_connection_is_opened_again() -> None:
    """SPEC-005 FR-8: a run waits up to half an hour for GitHub without a model call."""
    dead, fresh = MagicMock(), MagicMock()
    execute = dead.cursor.return_value.__enter__.return_value.execute
    execute.side_effect = [None, psycopg2.OperationalError("server closed the connection")]
    connections = iter([dead, fresh])
    log = call_log(lambda: next(connections))
    log.add_call(model_call())
    log.add_call(model_call())
    assert log.finish() == []
    assert values_of(fresh) and dead.close.called and fresh.close.called


def test_a_record_after_the_end_is_reported() -> None:
    """SPEC-005 NFR-3: nothing is lost silently."""
    log = call_log(MagicMock)
    log.finish()
    log.add_call(model_call())
    assert len(log.finish()) == 1


@pytest.mark.parametrize("text", ["a" * 200_000, "http://a.io:80/p," * 12_000])
def test_redaction_stays_fast_on_long_text_without_spaces(text: str) -> None:
    """SPEC-005 FR-8: a page can hold such text, and redaction holds the GIL for over a minute."""
    done = threading.Event()
    threading.Thread(target=lambda: (redact(text), done.set()), daemon=True).start()
    assert done.wait(10)
    assert redact("postgresql://user:hunter2@host") == "postgresql://user:[REDACTED]@host"


# --- The run around it ---


def joined_run(log: LessonCallLog, workflow_run: Run) -> Any:
    """A mocked run whose workflow really reports its rejected drafts to *log*."""
    made = runs(None)
    made._call_log = MagicMock(return_value=log)

    def workflow(*args: Any, keep_rejected: Any, **kwargs: Any) -> Any:
        workflow_run.keep_rejected = keep_rejected
        return workflow_run.workflow()

    made._lesson_workflow = workflow
    return made


def health(made: Any) -> tuple[str, dict[str, str]]:
    _, verdict, signals = made._store.save_run_health.call_args.args
    return verdict, {s["name"]: s["detail"] for s in signals}


def test_a_storage_failure_marks_the_run_degraded_and_the_lesson_goes_on() -> None:
    """SPEC-005 FR-8, AC-12."""
    log = call_log(MagicMock(side_effect=psycopg2.OperationalError("database gone")))
    log.add_call(model_call())
    made = joined_run(log, Run())
    assert asyncio.run(made.run_lesson())
    verdict, signals = health(made)
    assert verdict == "degraded" and "database gone" in signals["lesson_calls_not_saved"]
    made._email.send_lesson_ready.assert_called_once()


def test_a_storage_failure_is_also_reported_when_the_run_crashes() -> None:
    """SPEC-005 FR-8, AC-12."""
    log = call_log(MagicMock(side_effect=psycopg2.OperationalError("database gone")))
    log.add_call(model_call())
    made = joined_run(log, Run())
    made._lesson_plan.side_effect = RuntimeError("no plan")
    assert not asyncio.run(made.run_lesson())
    verdict, signals = health(made)
    assert verdict == "failed" and "lesson_calls_not_saved" in signals


def test_many_failures_make_one_signal() -> None:
    """SPEC-005 FR-8, AC-12."""
    assert call_signals([]) == []
    (signal,) = call_signals(["first", "second", "third"])
    assert "first" in signal.detail and "3" in signal.detail


def test_each_rejected_draft_is_kept_although_the_saved_lesson_is_deleted() -> None:
    """SPEC-005 FR-8, AC-11: the first version and its revision."""
    kept: list[tuple[str, str]] = []
    run = Run(reviews=(BAD, BAD))
    run.keep_rejected = lambda draft, reason: kept.append((draft.content, reason))
    result = run.go()
    assert result.is_rejected and run.saves[-1] is None
    assert len(kept) == 2 and kept[0][0] != kept[1][0]
    assert result.draft is not None and kept[1][0] == result.draft.content
    assert all("wrong idf" in reason for _, reason in kept)


@pytest.mark.parametrize(
    "report, reason",
    [
        (FAIL, "NameError"),
        (ExecutionReport(outcome=RunOutcome.PASSED, skipped_cells=tuple(range(50))), "ran in full"),
    ],
)
def test_a_draft_whose_notebook_run_is_not_accepted_is_kept(
    report: ExecutionReport, reason: str
) -> None:
    """SPEC-005 FR-8."""
    kept: list[str] = []
    run = Run(runs=(report, FAIL, FAIL))
    run.keep_rejected = lambda draft, why: kept.append(why)
    assert not run.go().ready
    assert kept and reason in kept[0]


async def test_the_real_workflow_names_the_step_of_each_call() -> None:
    """SPEC-005 FR-8: later steps are covered without extra code."""
    made, llm, keep = runs(None), MagicMock(), MagicMock()
    workflow = made._lesson_workflow("run", llm, {}, 99.0, keep_rejected=keep)
    workflow.on_step("revising")
    assert llm.step == "revising" and workflow.keep_rejected is keep
    made._update_status.assert_called_with("run", PipelineStatus.SYNTHESIZING, "revising")


async def test_the_planner_call_of_a_lesson_run_is_stored() -> None:
    """SPEC-005 FR-8: the planner has its own model client."""
    made, log = runs(None), MagicMock()
    await made._plan_for_lesson("run", 1e12, log)
    assert made._planner.record_call is log.add_call


# --- With a real database ---


@pytest.fixture()
def store() -> Iterator[StateStore]:
    item = StateStore(URL)
    item.connect()
    item.initialise_schema()
    yield item
    item.close()


def new_run(store: StateStore) -> tuple[str, LessonCallLog]:
    run_id = str(uuid.uuid4())
    store.create_run(run_id, {"workflow": "v2"})
    return run_id, call_log(lambda: connect_with_retry(URL), run_id)


def rows(store: StateStore, table: str, run_id: str) -> list[dict[str, Any]]:
    order = {"lesson_calls": "call_number", "lesson_drafts": "draft_number"}[table]
    with store._cursor_tx() as cur:
        cur.execute(f"SELECT * FROM {table} WHERE run_id = %s ORDER BY {order}", (run_id,))
        return [dict(row) for row in cur.fetchall()]


@needs_database
async def test_a_rejected_lesson_can_be_replayed_from_the_database(store: StateStore) -> None:
    """SPEC-005 FR-8, AC-11: the real reviewer, model client, log and tables."""
    run_id, log = new_run(store)
    draft = await write_lesson(FakeLLM(outline(), *section_answers()), placed(), notes(), None)
    answer = ReviewAnswer(objectives=(), issues=(), accuracy=1, depth=1, teaching=1, grounding=1)
    promise = {
        "promise": "ranks",
        "location": "cell 3",
        "code": "",
        "evidence": f"no {KEY}",
        "is_new": True,
        "is_comparison": False,
        "is_kept": False,
    }
    audit = PromiseAudit.model_validate({"promises": [promise] * 3})
    model = FakeModel(reply(answer.model_dump_json()), reply(audit.model_dump_json()))
    llm = client(model, limit=400_000)
    llm.record, llm.step = log.add_call, "reviewing"
    report = await review(llm, placed(), draft, notes(f"Counter counts. {KEY}"))
    assert not report.passed
    log.add_rejected_draft(draft.path, draft.content, "the reviewer rejected the lesson")
    assert log.finish() == []

    first, second = rows(store, "lesson_calls", run_id)
    assert "You check whether" in second["prompt"] and "JSON schema" in first["prompt"]
    assert "BM25" in first["input"] and "BM25" in second["input"]
    assert '"accuracy":1' in first["answer"] and '"promises"' in second["answer"]
    assert {r["step"] for r in (first, second)} == {"reviewing"}
    assert first["code_version"] == "abc123" and first["total_tokens"] == 100
    assert first["cost_usd"] > 0 and first["cut_json"] == {} and first["failure"] is None
    assert "ghp_" not in str([first, second])
    (kept,) = rows(store, "lesson_drafts", run_id)
    assert kept["content"] == draft.content and kept["path"] == draft.path
    assert "rejected" in kept["reason"]


@needs_database
def test_calls_and_drafts_go_with_their_run(store: StateStore) -> None:
    """SPEC-005 FR-8."""
    run_id, log = new_run(store)
    log.add_call(model_call())
    log.add_rejected_draft("a.ipynb", "{}", "no")
    assert log.finish() == []
    assert rows(store, "lesson_calls", run_id) and rows(store, "lesson_drafts", run_id)
    with store._cursor_tx() as cur:
        cur.execute("DELETE FROM pipeline_runs WHERE run_id = %s", (run_id,))
    assert not rows(store, "lesson_calls", run_id) and not rows(store, "lesson_drafts", run_id)


@needs_database
def test_calls_are_kept_for_90_days_even_if_runs_are_kept_longer(store: StateStore) -> None:
    """SPEC-005 FR-8: also those of a run that crashed, which is never cleaned up."""
    run_id, log = new_run(store)
    for _ in range(2):
        log.add_call(model_call())
        log.add_rejected_draft("a.ipynb", "{}", "no")
    assert log.finish() == []
    with store._cursor_tx() as cur:
        for table, number in (("lesson_calls", "call_number"), ("lesson_drafts", "draft_number")):
            cur.execute(
                f"UPDATE {table} SET created_at = NOW() - INTERVAL '91 days' "
                f"WHERE run_id = %s AND {number} = 1",
                (run_id,),
            )
    store.cleanup_old_records(log_retention_days=365)
    assert [r["call_number"] for r in rows(store, "lesson_calls", run_id)] == [2]
    assert [r["draft_number"] for r in rows(store, "lesson_drafts", run_id)] == [2]
    assert store.get_run(run_id)


@needs_database
def test_a_run_that_is_not_in_the_database_is_reported(store: StateStore) -> None:
    """SPEC-005 FR-8, AC-12: with the error of the real database."""
    log = call_log(lambda: connect_with_retry(URL), str(uuid.uuid4()))
    log.add_call(model_call())
    (failure,) = log.finish()
    assert "ForeignKeyViolation" in failure

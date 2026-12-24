"""The v2 run around the lesson workflow: switch, storage, status and email (FR-14)."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from reposentinel.agents import lesson_run
from reposentinel.agents import orchestrator as orchestrator_module
from reposentinel.agents.lesson_run import LessonRuns, find_trends, lesson_record
from reposentinel.config.settings import Settings
from reposentinel.lessons.models import ExecutionReport, RunOutcome, SourceText
from reposentinel.lessons.progress import LessonProgress
from reposentinel.schemas.core import LLMUsage, PipelineStatus
from reposentinel.services.lesson_calls import ModelCall
from reposentinel.services.run_health import HealthSignal
from tests.test_lesson_rules import rule
from tests.test_lesson_workflow import FAIL, Run


class Runs(LessonRuns):
    def _check_budget(self, run_id: str) -> None:
        """The lesson workflow has its own hard limit."""


def runs(workflow: Any) -> Any:
    """A ``LessonRuns`` with every service replaced by a mock."""
    made: Any = Runs.__new__(Runs)
    made._s = Settings(_env_file=None, github_repo_url="https://github.com/o/hub")
    made._store, made._memory, made._gh, made._email = (MagicMock() for _ in range(4))
    made._store.take_lesson_progress.return_value = None
    made._prepare_connections = MagicMock()
    made._planner = MagicMock()
    made._update_status = MagicMock()
    made._lesson_plan = AsyncMock(return_value=({"focus_areas": ["agents"]}, 40))
    if workflow is not None:
        made._lesson_workflow = MagicMock(return_value=workflow)
    return made


def last_status(made: Any) -> PipelineStatus:
    status: PipelineStatus = made._update_status.call_args.args[1]
    return status


def test_ready_lesson_is_stored_and_announced_once() -> None:
    """AC-14, NFR-4."""
    made = runs(Run().workflow())
    assert asyncio.run(made.run_lesson())
    record = made._store.save_lesson_run.call_args.args[1]
    assert record["status"] == "ready" and record["pr_number"] == 7
    assert record["work_order"] and record["sources"] and record["review"] and record["execution"]
    made._email.send_lesson_ready.assert_called_once_with(
        "Retrieval from Scratch", "https://github.com/o/hub/pull/7", "passed", ()
    )
    made._email.send_failure_notification.assert_not_called()
    assert last_status(made) is PipelineStatus.COMPLETED
    made._store.close.assert_called_once()


def test_stopped_lesson_sends_one_failure_email_with_the_reason() -> None:
    """AC-16."""
    made = runs(Run(runs=(FAIL, FAIL, FAIL)).workflow())
    assert not asyncio.run(made.run_lesson())
    reason = made._email.send_failure_notification.call_args.args[1]
    assert "NameError" in reason and "draft PR #7" in reason
    made._email.send_failure_notification.assert_called_once()
    made._email.send_lesson_ready.assert_not_called()
    assert last_status(made) is PipelineStatus.FAILED


def test_unexpected_error_is_reported_and_connections_closed() -> None:
    """NFR-3."""
    made = runs(None)
    made._lesson_plan.side_effect = RuntimeError("database gone")
    assert not asyncio.run(made.run_lesson())
    assert "database gone" in made._email.send_failure_notification.call_args.args[1]
    made._store.close.assert_called_once()
    made._memory.close.assert_called_once()


def test_failure_to_store_does_not_hide_a_ready_lesson() -> None:
    made = runs(Run().workflow())
    made._store.save_lesson_run.side_effect = RuntimeError("disk full")
    assert asyncio.run(made.run_lesson())
    made._email.send_lesson_ready.assert_called_once()
    assert made._store.log_event.call_args.args[1] == "lesson_save_failed"


def test_unsent_email_is_recorded() -> None:
    made = runs(Run().workflow())
    made._email.send_lesson_ready.return_value = False
    assert asyncio.run(made.run_lesson())
    assert made._store.log_event.call_args.args[1] == "lesson_email_failed"


async def test_real_services_are_joined_correctly() -> None:
    """Every callable that the workflow receives reaches the right function."""
    made = runs(None)
    found = SourceText(url="https://e.example/a", title="New", text="long  text", kind="docs")
    done = ExecutionReport(outcome=RunOutcome.PASSED)
    with (
        patch.object(lesson_run, "research", AsyncMock(return_value="notes")) as research,
        patch.object(lesson_run, "wait_for_run", AsyncMock(return_value=done)) as wait,
        patch.object(lesson_run, "read_hub", return_value="hub") as read,
        patch.object(lesson_run, "WebSourceFinder") as finder,
    ):
        finder.return_value.find = AsyncMock(return_value=(found,))
        workflow = made._lesson_workflow("run", MagicMock(), {"focus_areas": ["agents"]}, 99.0)
        assert workflow.snapshot() == "hub"
        assert await workflow.trends() == "- New: long text"
        assert await workflow.research("llm", "placed") == "notes"
        assert await workflow.run_notebook("sha", "a.ipynb") is done
    read.assert_called_once_with(made._gh.repo, made._s.target_branch)
    research.assert_awaited_once_with("llm", finder.return_value, "placed")
    assert wait.await_args is not None and wait.await_args.args[1:4] == ("sha", "a.ipynb", 99.0)
    workflow.save(None)
    made._store.save_lesson_progress.assert_called_once_with("run", None)
    workflow.on_step("writing")
    made._update_status.assert_called_with("run", PipelineStatus.SYNTHESIZING, "writing")


async def test_plan_comes_from_memory_and_the_planner() -> None:
    made = runs(None)
    del made._lesson_plan
    made._node_load_memory = AsyncMock(return_value={"prior_knowledge": {"runs": 3}})
    made._node_plan = AsyncMock(
        return_value={"run_plan": {"focus_areas": ["x"]}, "total_tokens": 7}
    )
    assert await made._lesson_plan("run") == ({"focus_areas": ["x"]}, 7)
    assert made._node_plan.await_args.args[0]["prior_knowledge"] == {"runs": 3}


async def test_trends_have_default_queries() -> None:
    finder = MagicMock(find=AsyncMock(return_value=()))
    assert await find_trends(finder, {}) == ""
    assert len(finder.find.await_args.args[0]) == 2


def test_record_of_a_run_that_stopped_early() -> None:
    record = lesson_record(LessonProgress(error="no"), LLMUsage(total_tokens=5))
    assert record["status"] == "stopped" and record["sources"] == [] and record["total_tokens"] == 5


@pytest.mark.parametrize(
    "version,used,unused", [("v1", "run", "run_lesson"), ("v2", "run_lesson", "run")]
)
def test_the_flag_chooses_the_workflow(version: str, used: str, unused: str) -> None:
    """FR-14, AC-14: v2 is the default since the supervised live runs."""
    assert Settings(_env_file=None).workflow_version == "v2"
    made = MagicMock(run=AsyncMock(return_value=True), run_lesson=AsyncMock(return_value=True))
    settings = Settings(_env_file=None, run_mode="run", workflow_version=version)
    with (
        patch.object(orchestrator_module, "get_settings", return_value=settings),
        patch.object(orchestrator_module, "configure_logging"),
        patch.object(orchestrator_module, "check_llm"),
        patch.object(orchestrator_module, "Orchestrator", return_value=made),
    ):
        assert orchestrator_module.main() == 0
    getattr(made, used).assert_awaited_once()
    getattr(made, unused).assert_not_awaited()


async def test_missing_planner_is_recorded() -> None:
    """NFR-3: the lesson goes on, but not silently."""
    made = runs(None)
    del made._lesson_plan
    made._node_load_memory = AsyncMock(return_value={})
    made._node_plan = AsyncMock(return_value={"run_plan": {}})
    assert await made._lesson_plan("run") == ({}, 0)
    assert made._store.log_event.call_args.args[1] == "planner_unavailable"


def test_memory_problems_degrade_the_run_but_do_not_stop_it() -> None:
    """SPEC-006 FR-8, AC-8, NFR-3."""
    made = runs(Run().workflow())
    problem = HealthSignal(name="correction_not_stored", detail="PR #6: 502")
    with (
        patch.object(lesson_run.Learner, "run", AsyncMock(return_value=[problem])),
        patch.object(lesson_run.LessonMemory, "active_rules", side_effect=RuntimeError("gone")),
    ):
        assert asyncio.run(made.run_lesson())
    _, verdict, signals = made._store.save_run_health.call_args.args
    assert verdict == "degraded"
    assert [s["name"] for s in signals] == ["correction_not_stored", "rules_not_read"]


def test_approved_rules_reach_the_workflow() -> None:
    """SPEC-006 FR-5."""
    made = runs(Run().workflow())
    with patch.object(lesson_run.LessonMemory, "active_rules", return_value=(rule(3),)):
        assert asyncio.run(made.run_lesson())
    assert made._lesson_workflow.call_args.args[-1] == (rule(3),)
    del made._lesson_workflow
    assert made._lesson_workflow("r", MagicMock(), {}, 9.0, None, (rule(3),)).rules == (rule(3),)


def test_without_memory_no_rule_is_read_or_learned() -> None:
    """SPEC-006 FR-5."""
    made = runs(Run().workflow())
    made._s.memory_enabled = False
    with patch.object(lesson_run, "LessonMemory", side_effect=AssertionError):
        assert asyncio.run(made.run_lesson())


async def test_rule_model_gets_what_is_left_of_the_lessons_limit() -> None:
    """SPEC-006 NFR-2."""
    made = runs(None)
    with patch.object(lesson_run, "Learner") as learner:
        learner.return_value.run = AsyncMock(return_value=[])
        await made._learn(float("inf"), lambda call: None)
    _, _, repo, model, url = learner.call_args.args
    assert repo() is made._gh.repo and url == made._s.github_repo_url
    assert model(15_000)._left == 5_000


def test_tokens_for_rules_count_for_the_run() -> None:
    """SPEC-005 NFR-1: they were missing from the limit and from the cost."""
    made = runs(Run().workflow())
    call = ModelCall("learning", "p", "i", "m", usage=LLMUsage(total_tokens=7_000))

    async def learn(deadline: float, record: Any) -> list[Any]:
        record(call)
        return []

    made._learn = learn
    assert asyncio.run(made.run_lesson())
    assert made._lesson_workflow.call_args.args[1].usage.total_tokens >= 7_000

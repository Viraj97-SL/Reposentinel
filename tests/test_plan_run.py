"""The Wednesday run that makes a plan (SPEC-006, FR-11, FR-13)."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime
from html import unescape
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from reposentinel.agents import orchestrator, plan_run
from reposentinel.agents.plan_run import PLAN_TOKEN_LIMIT, PlanRuns
from reposentinel.config.settings import Settings
from reposentinel.curriculum.refusals import RefusedTopic
from reposentinel.lessons.hub import HubSnapshot
from reposentinel.lessons.lesson_plan import LessonPlan
from reposentinel.lessons.models import LessonStoppedError
from reposentinel.schemas.core import PipelineStatus
from reposentinel.services import startup_report
from reposentinel.services.email_gateway import EmailGateway
from reposentinel.services.lesson_plans import PLAN_WORKFLOW
from tests.test_integrator import hub
from tests.test_lesson_plan import OTHER_TITLE, a_plan, proposing
from tests.test_lesson_run import runs
from tests.test_lesson_workflow import NEW, RAG, FakePublisher, Run, old_notebook

WEDNESDAY = datetime(2026, 12, 30, 8, tzinfo=UTC)


class Planner(PlanRuns):
    def _check_budget(self, run_id: str) -> None: ...


class Wednesday:
    """One planning run. The model, GitHub, the web and the tables are faked."""

    def __init__(self) -> None:
        self.made: Any = runs(None)
        self.made.__class__ = Planner
        self.scripted = Run()
        self.llm: Any = self.scripted.llm
        self.llm.usage = MagicMock(total_tokens=30_000)
        self.llm.usage.__add__.return_value = self.llm.usage
        self.plans = MagicMock()
        self.plans.waiting.return_value = None
        self.plans.refused.return_value = ()
        self.plans.save.side_effect = self._save
        self.memory = MagicMock()
        self.memory.issue_tokens.return_value = {"reject": "T1", "narrow": "T2"}
        self.publisher = MagicMock(wraps=FakePublisher())
        self.made._email.send_plan.return_value = True

    def _save(self, run_id: str, placed: Any, tokens: int) -> LessonPlan:
        return a_plan().model_copy(update={"placed": placed})

    def go(self) -> bool:
        files: dict[str, str | None] = {**hub(), RAG: old_notebook()}
        with (
            patch.object(plan_run, "BudgetedLLM", return_value=self.llm) as self.model,
            patch.object(plan_run, "LessonPlans", return_value=self.plans),
            patch.object(plan_run, "LessonMemory", return_value=self.memory),
            patch.object(plan_run, "DraftPR", return_value=self.publisher),
            patch.object(plan_run, "read_hub", return_value=HubSnapshot("base", files)),
            patch.object(plan_run, "WebSourceFinder", return_value=MagicMock()),
            patch.object(plan_run, "find_trends", AsyncMock(return_value="BM25 is back")),
        ):
            return asyncio.run(self.made.plan_lesson())

    @property
    def health(self) -> tuple[str, list[str]]:
        _, verdict, signals = self.made._store.save_run_health.call_args.args
        return verdict, [s["name"] for s in signals]


def test_one_email_holds_the_plan_and_nothing_is_written_to_github() -> None:
    """FR-11, AC-12."""
    day = Wednesday()
    assert day.go()
    _, placed, tokens = day.plans.save.call_args.args
    assert placed.path == NEW and tokens == 30_000
    day.made._email.send_plan.assert_called_once()
    plan, links = day.made._email.send_plan.call_args.args
    assert plan.placed == placed and links == {"reject": "T1", "narrow": "T2"}
    day.made._email.send_warning.assert_not_called()
    assert {call[0] for call in day.publisher.method_calls} == {"open_lessons", "open_paths"}
    assert day.made._gh.method_calls == [] and day.health == ("healthy", [])
    assert day.made._update_status.call_args.args[1] is PipelineStatus.COMPLETED
    day.made._store.close.assert_called_once()


def test_the_plan_has_its_own_run_and_its_own_limit() -> None:
    """NFR-2, FR-13: the row of the key check is not touched."""
    day = Wednesday()
    day.go()
    snapshot = day.made._prepare_connections.call_args.args[1]
    assert snapshot["workflow"] == PLAN_WORKFLOW and snapshot["token_limit"] == PLAN_TOKEN_LIMIT
    assert day.model.call_args.args[1] == PLAN_TOKEN_LIMIT == 80_000
    # The planner's own call counts, and every call is stored.
    assert day.llm.usage.__add__.call_args.args[0].total_tokens == 40
    assert "record" in day.model.call_args.kwargs


def test_a_rejected_topic_is_not_planned_again() -> None:
    """FR-12, AC-14."""
    day = Wednesday()
    day.plans.refused.return_value = (RefusedTopic(title="Retrieval from Scratch", path=NEW),)
    proposing(day.scripted, "Retrieval from Scratch", OTHER_TITLE)
    assert day.go()
    assert day.plans.save.call_args.args[1].order.title == OTHER_TITLE


def test_a_narrowed_plan_that_still_waits_is_kept() -> None:
    """FR-12: a new plan would lose what the owner wrote."""
    day = Wednesday()
    day.plans.waiting.return_value = a_plan("narrowed", "Only BM25.")
    assert day.go()
    day.plans.save.assert_not_called()
    assert day.llm.prompts == []
    day.made._email.send_plan.assert_not_called()
    title, lines = day.made._email.send_warning.call_args.args
    assert "still waits" in title and "Retrieval from Scratch" in lines[0]


def test_a_plan_narrowed_while_choosing_is_kept() -> None:
    """FR-12."""
    day = Wednesday()
    day.plans.save.side_effect = None
    day.plans.save.return_value = None
    day.plans.waiting.side_effect = [a_plan(), a_plan("narrowed", "Only BM25.")]
    assert day.go()
    day.made._email.send_plan.assert_not_called()
    assert "still waits" in day.made._email.send_warning.call_args.args[0]


def test_an_unsent_plan_withdraws_its_links_and_is_visible() -> None:
    """FR-11, NFR-3: Sunday still uses it, as if there was no answer."""
    day = Wednesday()
    day.made._email.send_plan.return_value = False
    assert day.go()
    day.memory.withdraw_tokens.assert_called_once()
    assert day.health == ("degraded", ["plan_email_not_sent"])


def test_a_stored_plan_without_links_is_not_reported_as_no_plan() -> None:
    """FR-13, NFR-3: Sunday uses it, so an email that denies it would be wrong."""
    day = Wednesday()
    day.memory.issue_tokens.side_effect = RuntimeError("connection lost")
    assert day.go()
    day.made._email.send_plan.assert_not_called()
    day.made._email.send_warning.assert_not_called()
    assert day.health == ("degraded", ["plan_email_not_sent"])


def test_links_that_cannot_be_withdrawn_are_not_reported_as_no_plan() -> None:
    """FR-13, NFR-3: the plan is stored, and Sunday uses it."""
    day = Wednesday()
    day.made._email.send_plan.return_value = False
    day.memory.withdraw_tokens.side_effect = RuntimeError("connection lost")
    assert day.go()
    day.made._email.send_warning.assert_not_called()
    assert day.health == ("degraded", ["plan_email_not_sent"])


def test_a_topic_rejected_while_choosing_is_not_sent_again() -> None:
    """FR-12, AC-14."""
    day = Wednesday()
    turned_down = RefusedTopic(title="Retrieval from Scratch", path=NEW)
    day.plans.refused.side_effect = [(), (turned_down,)]
    assert not day.go()
    day.plans.save.assert_not_called()
    day.made._email.send_plan.assert_not_called()
    assert "turned down" in day.made._email.send_warning.call_args.args[1][0]


def test_the_emails_promise_only_what_sunday_does() -> None:
    """FR-13, NFR-3: an older plan may still wait, and a narrowed one ends after 12 days."""
    assert "plan that still waits" in startup_report.SUNDAY_CHOOSES
    day = Wednesday()
    day.plans.waiting.return_value = a_plan("narrowed", "Only BM25.")
    assert day.go()
    text = " ".join(day.made._email.send_warning.call_args.args[1])
    assert "12 days" in text and "comes first" in text


@pytest.mark.parametrize("broken", ["model", "database"])
def test_a_failed_plan_is_stored_and_reported(broken: str) -> None:
    """FR-13, AC-15."""
    day = Wednesday()
    error = LessonStoppedError("model call failed: 503")
    if broken == "model":
        day.llm.ask = AsyncMock(side_effect=error)
    else:
        day.made._prepare_connections.side_effect = error
    assert not day.go()
    day.plans.save.assert_not_called()
    title, lines = day.made._email.send_warning.call_args.args
    assert "No lesson plan" in title and "503" in lines[0] and "Sunday" in lines[1]
    assert day.health[0] == "failed"
    assert day.made._update_status.call_args.args[1] is PipelineStatus.FAILED
    day.made._store.close.assert_called_once()
    day.made._memory.close.assert_called_once()


def test_planning_has_a_time_limit() -> None:
    """FR-13."""
    day = Wednesday()

    async def hang(*args: Any) -> Any:
        await asyncio.sleep(60)

    day.llm.ask = hang
    with patch.object(plan_run, "PLAN_TIMEOUT_SECONDS", 0.05):
        assert not day.go()
    assert "time limit" in day.made._email.send_warning.call_args.args[1][0]


# -- After the key check ------------------------------------------------------


class Job:
    """``main()`` on a Wednesday."""

    def __init__(self, **settings: Any) -> None:
        self.settings = Settings(_env_file=None, **{"run_mode": "auto", **settings})
        self.order: list[str] = []
        self.works = True
        self.run = MagicMock()
        self.run.plan_lesson = AsyncMock(side_effect=lambda: self.order.append("plan"))
        self.build = MagicMock(return_value=self.run)
        self.report = MagicMock()

    def check(self, settings: Settings) -> bool:
        self.order.append("check")
        return self.works

    def go(self) -> int:
        with (
            patch.object(orchestrator, "get_settings", return_value=self.settings),
            patch.object(orchestrator, "configure_logging"),
            patch.object(orchestrator, "datetime", MagicMock(now=lambda zone: WEDNESDAY)),
            patch.object(orchestrator, "run_key_check", self.check),
            patch.object(orchestrator, "Orchestrator", self.build),
            patch.object(orchestrator, "report_plan_failure", self.report),
        ):
            return orchestrator.main()


@pytest.mark.parametrize("works, code", [(True, 0), (False, 1)])
def test_the_plan_comes_after_the_key_check(works: bool, code: int) -> None:
    """FR-11: also when an optional key is broken. The exit code is the key check's."""
    job = Job()
    job.works = works
    assert job.go() == code and job.order == ["check", "plan"]


@pytest.mark.parametrize("where", ["start", "run", "report"])
def test_a_broken_plan_never_changes_the_key_checks_result(where: str) -> None:
    """FR-13, AC-15."""
    job = Job()
    error = RuntimeError("GitHub refused the sign-in")
    if where == "run":
        job.run.plan_lesson.side_effect = error
    else:
        job.build.side_effect = error
    if where == "report":
        job.report.side_effect = OSError("smtp")
    assert job.go() == 0 and job.order == ["check"]
    assert "GitHub refused" in job.report.call_args.args[1]


@pytest.mark.parametrize(
    "settings",
    [
        {"lesson_plan": "off"},
        {"workflow_version": "v1"},
        {"memory_enabled": False},
        {"run_mode": "check"},
    ],
)
def test_when_no_plan_is_made(settings: dict[str, Any]) -> None:
    """FR-11, section 12: a check by hand costs no plan."""
    job = Job(**settings)
    assert job.go() == 0 and job.order == ["check"]
    job.build.assert_not_called()


def test_plans_are_on_by_default_and_reach_sunday() -> None:
    """FR-12, section 8."""
    assert Settings(_env_file=None).lesson_plan == "on"
    made = runs(None)
    assert made._lesson_workflow("r", MagicMock(), {}, 9.0).plans is not None
    made._s.lesson_plan = "off"
    assert made._lesson_workflow("r", MagicMock(), {}, 9.0).plans is None


def test_a_plan_that_cannot_start_is_stored_and_reported(settings: Settings) -> None:
    """FR-13, AC-15."""
    with (
        patch.object(startup_report, "StateStore") as store,
        patch.object(startup_report, "EmailGateway") as email,
    ):
        startup_report.report_plan_failure(settings, "dead token")
    run_id, snapshot = store.return_value.create_run.call_args.args
    assert snapshot["workflow"] == PLAN_WORKFLOW
    stored = store.return_value.save_run_health.call_args
    assert stored.args == (run_id,) and stored.kwargs["verdict"] == "failed"
    title, lines = email.return_value.send_warning.call_args.args
    assert "No lesson plan" in title and "dead token" in lines[0]


# -- The email ----------------------------------------------------------------


@pytest.fixture()
def gateway(settings: Settings) -> Iterator[Any]:
    made = EmailGateway(settings, MagicMock())
    made._send_html = MagicMock()  # type: ignore[method-assign]
    yield made


def test_the_email_shows_the_plan_and_both_links(gateway: Any, settings: Settings) -> None:
    """FR-11, AC-12, NFR-1."""
    evil = 'See <a href="x">www.evil.example</a>\u202e'
    plan = a_plan(objectives=(evil, "Measure retrieval quality"), rationale=evil)
    assert gateway.send_plan(plan, {"reject": "T1", "narrow": "T2"})
    subject, body = gateway._send_html.call_args.args
    assert "Retrieval from Scratch" in subject and "\n" not in subject
    text = unescape(body)
    for part in ("Retrieval from Scratch", NEW, "Measure retrieval quality", RAG):
        assert part in text
    for token in ("T1", "T2"):
        assert f"{settings.api_base_url}/decide?token={token}" in body
    assert '<a href="x"' not in body and "www.evil" not in body and "\u202e" not in body


def test_an_unsent_plan_email_is_reported(gateway: Any) -> None:
    """NFR-3."""
    gateway._send_html.side_effect = OSError("smtp")
    assert not gateway.send_plan(a_plan(), {"reject": "a", "narrow": "b"})


def test_the_lesson_email_names_a_dropped_plan(gateway: Any) -> None:
    """FR-12."""
    note = "The plan <b>X</b> was not used"
    assert gateway.send_lesson_ready("T", "https://github.com/o/r/pull/1", "passed", plan_note=note)
    body = gateway._send_html.call_args.args[1]
    assert note in unescape(body) and "<b>X" not in body

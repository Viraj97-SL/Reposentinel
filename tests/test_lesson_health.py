"""Each full v2 run has one health verdict (SPEC-001, FR-16)."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any
from unittest.mock import patch

import pytest

from reposentinel.agents import lesson_run
from reposentinel.agents.lesson_health import claim_signals
from reposentinel.agents.memory_sync import PRState
from reposentinel.lessons.claim_review import OVER_CAP
from reposentinel.lessons.models import (
    CheckedClaim,
    ClaimAdvice,
    ExecutionReport,
    RunOutcome,
)
from reposentinel.lessons.progress import LessonProgress
from reposentinel.services.run_health import HealthSignal, RunVerdict, evaluate_lesson
from tests.test_claim_advice import SecondLook
from tests.test_lesson_run import runs
from tests.test_lesson_workflow import FAIL, Run


def health(made: Any) -> tuple[str, dict[str, str]]:
    made._store.save_run_health.assert_called_once()
    _, verdict, signals = made._store.save_run_health.call_args.args
    return verdict, {s["name"]: s["detail"] for s in signals}


def test_verdict_rules() -> None:
    """FR-16."""
    signal = HealthSignal(name="x", detail="y")
    assert evaluate_lesson(None, []).verdict is RunVerdict.HEALTHY
    assert evaluate_lesson(None, [signal]).verdict is RunVerdict.DEGRADED
    failed = evaluate_lesson("boom", [signal])
    assert failed.verdict is RunVerdict.FAILED
    assert [s.name for s in failed.signals] == ["lesson_not_ready", "x"]


def test_ready_lesson_is_healthy() -> None:
    """FR-16, AC-30."""
    made = runs(Run().workflow())
    assert asyncio.run(made.run_lesson())
    assert health(made) == ("healthy", {})


def test_stopped_lesson_is_failed_with_the_reason() -> None:
    """FR-16, AC-28."""
    made = runs(Run(runs=(FAIL, FAIL, FAIL)).workflow())
    assert not asyncio.run(made.run_lesson())
    verdict, signals = health(made)
    assert verdict == "failed" and "NameError" in signals["lesson_not_ready"]


def test_unexpected_error_is_failed_with_the_reason() -> None:
    """FR-16, AC-28."""
    made = runs(None)
    made._lesson_plan.side_effect = RuntimeError("database gone")
    assert not asyncio.run(made.run_lesson())
    verdict, signals = health(made)
    assert verdict == "failed" and "database gone" in signals["lesson_not_ready"]


@pytest.mark.parametrize(
    "plan,name",
    [({}, "planner_unavailable"), ({"llm_parse_failures": 1}, "planner_fallback")],
)
def test_planner_problem_is_degraded(plan: dict[str, Any], name: str) -> None:
    """FR-16, AC-29."""
    made = runs(Run().workflow())
    made._lesson_plan.return_value = (plan, 0)
    assert asyncio.run(made.run_lesson())
    verdict, signals = health(made)
    assert verdict == "degraded" and list(signals) == [name]


def test_planner_switched_off_with_memory_is_not_a_problem() -> None:
    """FR-16: a setting is not a failure."""
    made = runs(Run().workflow())
    made._s = made._s.model_copy(update={"memory_enabled": False})
    made._lesson_plan.return_value = ({}, 0)
    assert asyncio.run(made.run_lesson())
    assert health(made) == ("healthy", {})


def test_notebook_not_fully_tested_is_degraded() -> None:
    """FR-16, AC-29."""
    partial = ExecutionReport(outcome=RunOutcome.NOT_FULLY_TESTED)
    made = runs(Run(runs=(partial,)).workflow())
    assert asyncio.run(made.run_lesson())
    assert list(health(made)[1]) == ["notebook_not_fully_tested"]


def test_unsaved_record_is_degraded() -> None:
    """FR-16, AC-29."""
    made = runs(Run().workflow())
    made._store.save_lesson_run.side_effect = RuntimeError("disk full")
    assert asyncio.run(made.run_lesson())
    assert list(health(made)[1]) == ["lesson_record_not_saved"]


def test_unsent_email_is_degraded() -> None:
    """FR-16, AC-29."""
    made = runs(Run().workflow())
    made._email.send_lesson_ready.return_value = False
    assert asyncio.run(made.run_lesson())
    assert list(health(made)[1]) == ["email_not_sent"]


def test_memory_sync_failure_is_recorded_and_the_lesson_goes_on() -> None:
    """FR-15, FR-16, AC-25, AC-29: and still exactly one email."""
    made = runs(Run().workflow())
    made._store.pending_lesson_prs.side_effect = RuntimeError("database gone")
    assert asyncio.run(made.run_lesson())
    verdict, signals = health(made)
    assert verdict == "degraded" and "database gone" in signals["memory_sync_failed"]
    events = [c.args[1] for c in made._store.log_event.call_args_list]
    assert "memory_sync_failed" in events
    made._email.send_lesson_ready.assert_called_once()
    made._email.send_failure_notification.assert_not_called()


def test_memory_is_synced_before_the_planner_reads_it() -> None:
    """FR-15, AC-23."""
    made = runs(Run().workflow())
    order: list[str] = []
    made._store.pending_lesson_prs.side_effect = lambda *a: order.append("sync") or []
    made._lesson_plan.side_effect = lambda run_id: order.append("plan") or ({"a": 1}, 0)
    assert asyncio.run(made.run_lesson())
    assert order == ["sync", "plan"]


def test_memory_disabled_reads_no_pull_request() -> None:
    """FR-15, AC-27."""
    made = runs(Run().workflow())
    made._s = made._s.model_copy(update={"memory_enabled": False})
    assert asyncio.run(made.run_lesson())
    made._store.pending_lesson_prs.assert_not_called()


def test_sync_uses_the_signed_in_client_and_the_configured_repo() -> None:
    """FR-15, AC-23."""
    made = runs(Run().workflow())
    made._store.pending_lesson_prs.return_value = [{"run_id": "r", "pr_number": 3}]
    with patch.object(lesson_run, "read_pr_state", return_value=PRState.OPEN) as read:
        assert asyncio.run(made.run_lesson())
    read.assert_called_once_with(made._gh.repo, 3)
    assert made._store.pending_lesson_prs.call_args.args[0] == made._s.github_repo_url


def test_failure_to_store_health_changes_nothing() -> None:
    """FR-16, AC-30."""
    made = runs(Run().workflow())
    made._store.save_run_health.side_effect = RuntimeError("no table")
    assert asyncio.run(made.run_lesson())
    made._email.send_lesson_ready.assert_called_once()
    made._email.send_failure_notification.assert_not_called()


def test_a_failed_second_look_is_degraded() -> None:
    """FR-16, AC-22, NFR-3, SPEC-005: the lesson is ready, but the failure is not silent."""
    look = SecondLook(RuntimeError("model gone"))
    made = runs(replace(Run().workflow(), claim_advice=look))
    assert asyncio.run(made.run_lesson())
    expected = {"claim_advice_failed": "RuntimeError: model gone"}
    assert health(made) == ("degraded", expected)


def test_doubts_of_the_second_look_are_healthy() -> None:
    """FR-16, AC-21, SPEC-005: the check worked, whatever it found."""
    made = runs(replace(Run().workflow(), claim_advice=SecondLook()))
    assert asyncio.run(made.run_lesson())
    assert health(made) == ("healthy", {})


def test_a_second_look_that_stopped_half_way_is_reported() -> None:
    """FR-16, AC-22, SPEC-005: a central claim that was not checked must not look healthy."""
    claim = CheckedClaim(
        text="x is fast",
        place="cell 3",
        kind="comparison",
        is_central=True,
        verdict="unchecked",
        evidence="not checked: no tokens left",
    )
    signals = claim_signals(LessonProgress(advice=ClaimAdvice(claims=(claim,))))
    assert [s.name for s in signals] == ["claims_not_checked"]
    assert "cell 3" in signals[0].detail and "no tokens left" in signals[0].detail

    small = claim.model_copy(update={"is_central": False})
    assert claim_signals(LessonProgress(advice=ClaimAdvice(claims=(small,))))
    capped = claim.model_copy(update={"evidence": OVER_CAP})
    assert claim_signals(LessonProgress(advice=ClaimAdvice(claims=(capped,)))) == []

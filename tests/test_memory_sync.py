"""Topic memory follows the person's decision on each lesson PR (SPEC-001, FR-15)."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from reposentinel.agents.memory_sync import (
    MAX_PRS_PER_SYNC,
    PRState,
    read_pr_state,
    sync_memory,
)
from reposentinel.lessons.models import ReviewReport

REPO = "https://github.com/o/hub"


def row(number: int = 7, **changed: Any) -> dict[str, Any]:
    order = {"path": "a/01_x.ipynb", "order": {"title": "Retrieval", "operation": "create"}}
    return {
        "run_id": f"run-{number}",
        "pr_number": number,
        "work_order_json": order,
        "review_json": {"accuracy": 5, "depth": 4, "teaching": 5, "grounding": 4},
        **changed,
    }


class Store:
    def __init__(self, *rows: dict[str, Any]) -> None:
        self.rows = rows
        self.outcomes: dict[int, str] = {}
        self.checked: list[int] = []
        self.asked: tuple[str, int] | None = None

    def pending_lesson_prs(self, repo_url: str, limit: int) -> list[dict[str, Any]]:
        self.asked = (repo_url, limit)
        return [r for r in self.rows if r["pr_number"] not in self.outcomes]

    def set_lesson_pr_outcome(self, repo_url: str, pr_number: int, outcome: str) -> None:
        self.outcomes[pr_number] = outcome

    def mark_lesson_pr_checked(self, repo_url: str, pr_number: int) -> None:
        self.checked.append(pr_number)


class Memory:
    def __init__(self) -> None:
        self.history: list[dict[str, Any]] = []
        self.coverage: list[dict[str, Any]] = []

    def get_topic_history(self, topic: str, limit: int = 5) -> list[dict[str, Any]]:
        return [h for h in self.history if h["topic"] == topic][:limit]

    def record_topic_history(self, **entry: Any) -> None:
        self.history.append(entry)

    def upsert_topic_coverage(self, **entry: Any) -> None:
        self.coverage.append(entry)


async def sync(store: Any, memory: Any, *states: Any, timeout: float = 30) -> list[str]:
    read = MagicMock(side_effect=list(states))
    return await sync_memory(store, memory, read, REPO, timeout)


async def test_merged_pr_is_remembered() -> None:
    """FR-15, AC-23: title, placed path, action and the mean review score."""
    store, memory = Store(row()), Memory()
    assert await sync(store, memory, PRState.MERGED) == []
    expected = {
        "run_id": "run-7",
        "topic": "Retrieval",
        "file_path": "a/01_x.ipynb",
        "action": "create",
        "quality_score": 90.0,
    }
    assert memory.history == [expected] and memory.coverage == [expected]
    assert store.outcomes == {7: "merged"}
    assert store.asked == (REPO, MAX_PRS_PER_SYNC)


async def test_deepened_lesson_uses_the_memory_word_update() -> None:
    """FR-15, AC-23."""
    order = {"path": "a.ipynb", "order": {"title": "Deeper", "operation": "deepen"}}
    store, memory = Store(row(work_order_json=order)), Memory()
    await sync(store, memory, PRState.MERGED)
    assert memory.history[0]["action"] == "update"


async def test_closed_pr_is_not_covered() -> None:
    """FR-15, AC-24."""
    store, memory = Store(row()), Memory()
    assert await sync(store, memory, PRState.CLOSED) == []
    assert store.outcomes == {7: "closed"}
    assert memory.history == [] and memory.coverage == []


async def test_open_pr_waits() -> None:
    """FR-15, AC-25."""
    store, memory = Store(row()), Memory()
    assert await sync(store, memory, PRState.OPEN) == []
    assert store.outcomes == {} and store.checked == [7] and memory.coverage == []


async def test_one_failing_pr_does_not_block_the_others() -> None:
    """FR-15, AC-25."""
    store, memory = Store(row(1), row(2)), Memory()
    failures = await sync(store, memory, RuntimeError("GitHub 502"), PRState.MERGED)
    assert len(failures) == 1 and "#1" in failures[0] and "GitHub 502" in failures[0]
    assert store.outcomes == {2: "merged"} and store.checked == [1]


async def test_missing_review_counts_as_covered_but_not_strong() -> None:
    """FR-15, AC-23: a person merged a draft that was never reviewed."""
    store, memory = Store(row(review_json=None)), Memory()
    assert await sync(store, memory, PRState.MERGED) == []
    assert memory.coverage[0]["quality_score"] == 0.0 and store.outcomes == {7: "merged"}


@pytest.mark.parametrize(
    ("verdicts", "quality"), [(["yes", "yes", "unclear", "unchecked"], 50.0), ([], 0.0)]
)
async def test_a_claim_review_has_no_scores_but_is_remembered(
    verdicts: list[str], quality: float
) -> None:
    """FR-15, SPEC-005 FR-12: quality is the share of central claims that were confirmed."""
    claim = {"text": "t", "place": "cell 1", "kind": "code", "evidence": ""}
    claims = [{**claim, "is_central": True, "verdict": verdict} for verdict in verdicts]
    aside = {**claim, "is_central": False, "verdict": "no"}
    review = ReviewReport.model_validate({"claims": [*claims, aside], "passed": True})
    store, memory = Store(row(review_json=review.model_dump(mode="json"))), Memory()
    assert await sync(store, memory, PRState.MERGED) == []
    assert memory.coverage[0]["quality_score"] == quality


async def test_unusable_record_is_reported_once() -> None:
    """FR-15: trying again cannot repair a stored record."""
    store, memory = Store(row(work_order_json=None)), Memory()
    failures = await sync(store, memory, PRState.MERGED)
    assert "#7" in failures[0] and store.outcomes == {7: "merged"} and memory.history == []


async def test_repeat_after_interruption_adds_no_second_history_row() -> None:
    """FR-15, AC-26: the outcome is written last."""
    store, memory = Store(row()), Memory()
    working = memory.upsert_topic_coverage
    memory.upsert_topic_coverage = MagicMock(side_effect=RuntimeError("lost"))  # type: ignore[method-assign]
    assert await sync(store, memory, PRState.MERGED)
    assert store.outcomes == {} and len(memory.history) == 1
    memory.upsert_topic_coverage = working  # type: ignore[method-assign]
    assert await sync(store, memory, PRState.MERGED) == []
    assert len(memory.history) == 1 and len(memory.coverage) == 1
    assert store.outcomes == {7: "merged"}


async def test_two_prs_with_one_title_are_both_in_history() -> None:
    """FR-15, AC-26."""
    store, memory = Store(row(1), row(2)), Memory()
    await sync(store, memory, PRState.MERGED, PRState.MERGED)
    assert [h["run_id"] for h in memory.history] == ["run-1", "run-2"]


async def test_unreadable_list_is_a_failure_not_a_crash() -> None:
    """FR-15, AC-25."""
    store = MagicMock()
    store.pending_lesson_prs.side_effect = RuntimeError("database gone")
    failures = await sync(store, Memory())
    assert "database gone" in failures[0]


async def test_stops_when_its_time_is_used_up() -> None:
    """FR-15, NFR-1."""
    store = Store(row(1), row(2))
    failures = await sync(store, Memory(), timeout=0)
    assert "time" in failures[0] and store.outcomes == {} and store.checked == []


async def test_failure_to_note_the_check_is_not_fatal() -> None:
    """FR-15, AC-25."""
    store = Store(row())
    store.mark_lesson_pr_checked = MagicMock(side_effect=RuntimeError("no"))  # type: ignore[method-assign]
    assert len(await sync(store, Memory(), RuntimeError("502"))) == 1


@pytest.mark.parametrize(
    "merged,state,expected",
    [
        (True, "closed", PRState.MERGED),
        (False, "closed", PRState.CLOSED),
        (False, "open", PRState.OPEN),
    ],
)
def test_state_of_a_pull_request(merged: bool, state: str, expected: PRState) -> None:
    """FR-15."""
    repo = MagicMock()
    repo.get_pull.return_value = MagicMock(merged=merged, state=state)
    assert read_pr_state(repo, 7) is expected
    repo.get_pull.assert_called_once_with(7)

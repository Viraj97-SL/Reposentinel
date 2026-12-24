"""Lesson records in a real Postgres (NFR-4). Skipped where none is configured."""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import Iterator

import pytest

from reposentinel.agents.memory_sync import PRState, sync_memory
from reposentinel.schemas.core import PipelineStatus
from reposentinel.services.memory_store import MemoryStore
from reposentinel.services.state_store import StateStore

URL = os.environ.get("TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL is not set")


@pytest.fixture()
def store() -> Iterator[StateStore]:
    item = StateStore(URL)
    item.connect()
    item.initialise_schema()
    yield item
    item.close()


def test_schema_can_be_created_twice(store: StateStore) -> None:
    store.initialise_schema()


def test_lesson_record_is_complete_and_goes_with_its_run(store: StateStore) -> None:
    """AC-19: work order, sources, scores, run result and cost are all stored."""
    run_id = str(uuid.uuid4())
    store.create_run(run_id, {"workflow": "v2"})
    record = {
        "status": "ready",
        "pr_number": 7,
        "work_order": {"path": "a.ipynb"},
        "sources": [{"url": "https://example.com", "title": "é"}],
        "review": {"accuracy": 5},
        "execution": {"outcome": "passed"},
        "total_tokens": 10,
        "cost_usd": 0.5,
    }
    store.save_lesson_run(run_id, record)
    store.save_lesson_run(run_id, {"status": "stopped", "error": "no sources"})
    with store._cursor_tx() as cur:
        cur.execute("SELECT * FROM lesson_runs WHERE run_id=%s ORDER BY lesson_id", (run_id,))
        ready, stopped = cur.fetchall()
        cur.execute("DELETE FROM pipeline_runs WHERE run_id=%s", (run_id,))
        cur.execute("SELECT COUNT(*) AS n FROM lesson_runs WHERE run_id=%s", (run_id,))
        left = cur.fetchone()
    assert (
        ready["work_order_json"] == {"path": "a.ipynb"} and ready["sources_json"][0]["title"] == "é"
    )
    assert ready["review_json"] and ready["execution_json"] and ready["cost_usd"] == 0.5
    assert stopped["error"] == "no sources" and stopped["work_order_json"] is None
    assert left["n"] == 0


def failed_run(store: StateStore, saved: str) -> str:
    run_id = str(uuid.uuid4())
    store.create_run(run_id, {"workflow": "v2"})
    store.save_lesson_progress(run_id, saved)
    store.update_run_status(run_id, PipelineStatus.FAILED)
    return run_id


def test_saved_steps_are_replaced_and_used_once(store: StateStore) -> None:
    """SPEC-002 AC-5."""
    store.take_lesson_progress()
    failed_run(store, '{"step": 1}')
    newest = failed_run(store, '{"step": 0}')
    store.save_lesson_progress(newest, '{"step": 2}')
    assert store.take_lesson_progress() == {"step": 2}
    assert store.take_lesson_progress() is None


def test_removed_or_completed_steps_are_not_offered(store: StateStore) -> None:
    store.take_lesson_progress()
    done = failed_run(store, '{"step": 3}')
    store.update_run_status(done, PipelineStatus.COMPLETED)
    with store._cursor_tx() as cur:
        cur.execute(
            "UPDATE lesson_progress SET updated_at = NOW() - INTERVAL '4 hours' WHERE run_id = %s",
            (done,),
        )
    assert store.take_lesson_progress() is None
    store.save_lesson_progress(failed_run(store, '{"step": 4}'), None)
    assert store.take_lesson_progress() is None


def test_a_run_that_is_still_working_keeps_its_lesson(store: StateStore) -> None:
    """Two overlapping runs must not publish the same lesson."""
    store.take_lesson_progress()
    run_id = str(uuid.uuid4())
    store.create_run(run_id, {"workflow": "v2"})
    store.save_lesson_progress(run_id, '{"step": 5}')
    assert store.take_lesson_progress() is None
    with store._cursor_tx() as cur:
        cur.execute(
            "UPDATE lesson_progress SET updated_at = NOW() - INTERVAL '4 hours' WHERE run_id = %s",
            (run_id,),
        )
    assert store.take_lesson_progress() == {"step": 5}


def test_recent_fixes_are_read_back(store: StateStore) -> None:
    """SPEC-004 FR-10, AC-11."""
    run_id = str(uuid.uuid4())
    store.create_run(run_id, {"workflow": "v2"})
    lesson = f"{run_id}.ipynb"
    order = {"path": lesson, "fixes": ["langchain-chains", "langchain-memory"]}
    store.save_lesson_run(run_id, {"status": "stopped", "work_order": order})
    store.save_lesson_run(run_id, {"status": "stopped", "work_order": {"path": "b.ipynb"}})
    store.save_lesson_run(run_id, {"status": "stopped"})
    found = {item for item in store.recent_fixes(28) if item[0] == lesson}
    assert found == {(lesson, "langchain-chains"), (lesson, "langchain-memory")}
    with store._cursor_tx() as cur:
        cur.execute(
            "UPDATE lesson_runs SET created_at = NOW() - INTERVAL '29 days' WHERE run_id = %s",
            (run_id,),
        )
    assert not {item for item in store.recent_fixes(28) if item[0] == lesson}


def lesson_pr(store: StateStore, repo_url: str, number: int, **record: object) -> str:
    run_id = str(uuid.uuid4())
    store.create_run(run_id, {"workflow": "v2", "repo_url": repo_url})
    store.save_lesson_run(run_id, {"status": "stopped", "pr_number": number, **record})
    return run_id


def numbers(store: StateStore, repo_url: str, limit: int = 10) -> list[int]:
    return [row["pr_number"] for row in store.pending_lesson_prs(repo_url, limit)]


def test_pull_requests_wait_for_an_outcome(store: StateStore) -> None:
    """SPEC-001 FR-15, AC-23, AC-24: one row per PR, of this repository only."""
    repo = f"https://github.com/o/{uuid.uuid4().hex}"
    lesson_pr(store, repo, 1, review={"accuracy": 4})
    lesson_pr(store, f"{repo}.git/", 1)
    lesson_pr(store, repo, 2)
    lesson_pr(store, f"{repo}-other", 3)
    store.save_lesson_run(lesson_pr(store, repo, 4), {"status": "stopped"})
    rows = {row["pr_number"]: row for row in store.pending_lesson_prs(repo, 10)}
    assert sorted(rows) == [1, 2, 4] and rows[1]["review_json"] == {"accuracy": 4}
    store.set_lesson_pr_outcome(repo, 1, "merged")
    store.set_lesson_pr_outcome(repo, 4, "closed")
    assert numbers(store, repo) == [2]
    assert numbers(store, f"{repo}-other") == [3]


def test_checked_pull_requests_go_to_the_back(store: StateStore) -> None:
    """SPEC-001 FR-15, AC-25: PRs left open must not hide the newer ones."""
    repo = f"https://github.com/o/{uuid.uuid4().hex}"
    lesson_pr(store, repo, 1)
    lesson_pr(store, repo, 2)
    assert numbers(store, repo, 1) == [1]
    store.mark_lesson_pr_checked(repo, 1)
    assert numbers(store, repo, 1) == [2]


def test_merged_lesson_reaches_memory_once(store: StateStore) -> None:
    """SPEC-001 FR-15, AC-23, AC-26: with the real memory tables."""
    repo = f"https://github.com/o/{uuid.uuid4().hex}"
    title = f"Retrieval {uuid.uuid4().hex}"
    order = {"path": "a.ipynb", "order": {"title": title, "operation": "create"}}
    review = {"accuracy": 5, "depth": 5, "teaching": 4, "grounding": 4}
    lesson_pr(store, repo, 9, work_order=order, review=review)
    memory = MemoryStore(URL)
    try:
        for _ in range(2):
            found = asyncio.run(sync_memory(store, memory, lambda n: PRState.MERGED, repo, 30))
            assert found == []
        assert len(memory.get_topic_history(title)) == 1
        assert memory.get_repo_knowledge([title])[title]["best_quality_score"] == 90.0
    finally:
        memory.close()


def test_run_health_is_stored_redacted(store: StateStore) -> None:
    """SPEC-001 FR-16, AC-28."""
    run_id = str(uuid.uuid4())
    store.create_run(run_id, {"workflow": "v2"})
    signal = {"name": "lesson_not_ready", "detail": "bad key ghp_" + "a" * 30}
    store.save_run_health(run_id, "failed", [signal])
    found = store.get_run_health(run_id)
    assert found is not None and found["verdict"] == "failed"
    assert "ghp_" not in found["signals_json"][0]["detail"]

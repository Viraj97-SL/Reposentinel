"""Lesson records in a real Postgres (NFR-4). Skipped where none is configured."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator

import pytest

from reposentinel.schemas.core import PipelineStatus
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

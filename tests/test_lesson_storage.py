"""Lesson records in a real Postgres (NFR-4). Skipped where none is configured."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator

import pytest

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

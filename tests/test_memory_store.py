"""Unit tests for MemoryStore — previously had zero dedicated test coverage
despite being the only thing that ever writes to repo_knowledge,
topic_history, source_quality, and run_metrics."""

from __future__ import annotations

from datetime import UTC
from unittest.mock import MagicMock, patch

import psycopg2
import pytest


@pytest.fixture()
def mock_conn():
    conn = MagicMock()
    conn.closed = False
    cursor = MagicMock()
    cursor.__enter__ = MagicMock(return_value=cursor)
    cursor.__exit__ = MagicMock(return_value=False)
    cursor.fetchone.return_value = None
    cursor.fetchall.return_value = []
    conn.cursor.return_value = cursor
    return conn


@pytest.fixture()
def store(mock_conn):
    with patch("psycopg2.connect", return_value=mock_conn):
        from reposentinel.services.memory_store import MemoryStore

        s = MemoryStore("postgresql://fake/test")
        s.connect()
        return s


class TestCursorTxRollback:
    """Same rollback-on-failure contract as StateStore — MemoryStore shares
    the connection's transaction, so a poisoned transaction here is just as
    capable of silently breaking every later write in the run."""

    def test_commits_on_success(self, store, mock_conn):
        store.record_topic_history("run-1", "Deep Learning", "docs/dl/README.md", "create", 90.0)
        mock_conn.commit.assert_called()
        mock_conn.rollback.assert_not_called()

    def test_rolls_back_and_reraises_on_failure(self, store, mock_conn):
        cursor = mock_conn.cursor.return_value
        cursor.execute.side_effect = psycopg2.errors.ForeignKeyViolation("boom")
        with pytest.raises(psycopg2.errors.ForeignKeyViolation):
            store.record_topic_history(
                "run-1", "Deep Learning", "docs/dl/README.md", "create", 90.0
            )
        mock_conn.rollback.assert_called_once()


class TestRepoKnowledge:
    def test_get_repo_knowledge_empty_topics_short_circuits(self, store, mock_conn):
        result = store.get_repo_knowledge([])
        assert result == {}
        mock_conn.cursor.return_value.execute.assert_not_called()

    def test_get_repo_knowledge_queries_by_topic_list(self, store, mock_conn):
        store.get_repo_knowledge(["Deep Learning", "NLP"])
        cursor = mock_conn.cursor.return_value
        sql, params = cursor.execute.call_args[0]
        assert "FROM repo_knowledge" in sql
        assert params == ["Deep Learning", "NLP"]

    def test_upsert_topic_coverage_inserts(self, store, mock_conn):
        store.upsert_topic_coverage("run-1", "Deep Learning", "docs/dl/README.md", "create", 88.0)
        cursor = mock_conn.cursor.return_value
        sql = cursor.execute.call_args[0][0]
        assert "INSERT INTO repo_knowledge" in sql
        assert "ON CONFLICT (topic) DO UPDATE" in sql


class TestTopicHistory:
    def test_record_topic_history_inserts(self, store, mock_conn):
        store.record_topic_history("run-1", "Deep Learning", "docs/dl/README.md", "create", 90.0)
        cursor = mock_conn.cursor.return_value
        sql = cursor.execute.call_args[0][0]
        assert "INSERT INTO topic_history" in sql

    def test_get_topic_history_orders_by_recency(self, store, mock_conn):
        store.get_topic_history("Deep Learning", limit=3)
        cursor = mock_conn.cursor.return_value
        sql, params = cursor.execute.call_args[0]
        assert "ORDER BY created_at DESC" in sql
        assert params == ("Deep Learning", 3)


class TestSourceQuality:
    def test_update_source_quality_skips_zero_after_filter(self, store, mock_conn):
        """A source that contributed nothing after filtering shouldn't move
        its rolling average — guards against decaying every untouched
        source toward 0 just because it wasn't used this run."""
        store.update_source_quality([{"source": "tavily", "after_filter": 0, "avg_relevance": 0.9}])
        cursor = mock_conn.cursor.return_value
        cursor.execute.assert_not_called()

    def test_update_source_quality_inserts_used_sources(self, store, mock_conn):
        store.update_source_quality([{"source": "tavily", "after_filter": 3, "avg_relevance": 0.9}])
        cursor = mock_conn.cursor.return_value
        sql = cursor.execute.call_args[0][0]
        assert "INSERT INTO source_quality" in sql


class TestRunMetrics:
    def test_record_run_metrics_upserts(self, store, mock_conn):
        store.record_run_metrics(
            run_id="run-1",
            quality_score=92.0,
            files_created=2,
            files_updated=1,
            topics_covered=["Deep Learning"],
            agent_timings_ms={"planner": 100},
            human_approved=True,
        )
        cursor = mock_conn.cursor.return_value
        sql = cursor.execute.call_args[0][0]
        assert "INSERT INTO run_metrics" in sql
        assert "ON CONFLICT (run_id) DO UPDATE" in sql


class TestClassifyTopicPriority:
    def test_unknown_topic_is_new(self, store):
        assert store.classify_topic_priority("Some Topic", {}) == "new"

    def test_fresh_and_strong_is_skip(self, store):
        from datetime import datetime

        known = {
            "last_covered_at": datetime.now(UTC).isoformat(),
            "best_quality_score": 95.0,
        }
        assert store.classify_topic_priority("Deep Learning", known) == "skip"

    def test_weak_quality_is_refresh(self, store):
        from datetime import datetime

        known = {
            "last_covered_at": datetime.now(UTC).isoformat(),
            "best_quality_score": 50.0,
        }
        assert store.classify_topic_priority("Deep Learning", known) == "refresh"

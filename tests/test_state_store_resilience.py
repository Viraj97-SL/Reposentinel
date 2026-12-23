"""Regression tests for the FK-cascade / transaction-rollback production bug.

For three weeks every single pipeline run died inside
``cleanup_old_records``: an old pipeline_runs row still had child rows in
agent_outputs (no ON DELETE CASCADE), the DELETE raised a FK violation, and
because nothing ever called ROLLBACK, every later statement on that same
connection failed too ("current transaction is aborted") — so the run wrote
*nothing* to the database, including the row that would have recorded the
original failure. These tests pin down the fix at the unit level.
"""

from __future__ import annotations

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
        from reposentinel.services.state_store import StateStore

        s = StateStore("postgresql://fake/test")
        s.connect()
        return s


class TestCursorTxRollback:
    """_cursor_tx must commit on success and roll back (then re-raise) on failure."""

    def test_commits_on_success(self, store, mock_conn):
        store.create_run("run-001", {"key": "value"})
        mock_conn.commit.assert_called()
        mock_conn.rollback.assert_not_called()

    def test_rolls_back_and_reraises_on_failure(self, store, mock_conn):
        cursor = mock_conn.cursor.return_value
        cursor.execute.side_effect = psycopg2.errors.ForeignKeyViolation("boom")

        with pytest.raises(psycopg2.errors.ForeignKeyViolation):
            store.create_run("run-001", {"key": "value"})

        mock_conn.rollback.assert_called_once()
        mock_conn.commit.assert_not_called()

    def test_connection_usable_after_a_failed_call(self, store, mock_conn):
        """The real-world failure mode: one bad statement must not poison
        every later statement on the same connection."""
        cursor = mock_conn.cursor.return_value
        cursor.execute.side_effect = psycopg2.errors.ForeignKeyViolation("boom")
        with pytest.raises(psycopg2.errors.ForeignKeyViolation):
            store.cleanup_old_records()

        # Next call must not blow up with "current transaction is aborted"
        cursor.execute.side_effect = None
        store.create_run("run-002", {"key": "value"})
        mock_conn.rollback.assert_called_once()
        assert mock_conn.commit.call_count >= 1

    def test_cursor_is_always_closed(self, store, mock_conn):
        cursor = mock_conn.cursor.return_value
        store.create_run("run-001", {"key": "value"})
        cursor.close.assert_called()

    def test_cursor_closed_even_on_failure(self, store, mock_conn):
        cursor = mock_conn.cursor.return_value
        cursor.execute.side_effect = RuntimeError("boom")
        with pytest.raises(RuntimeError):
            store.create_run("run-001", {"key": "value"})
        cursor.close.assert_called()


class TestSchemaMigration:
    def test_initialise_schema_runs_ddl_and_cascade_migration(self, store, mock_conn):
        store.initialise_schema()
        cursor = mock_conn.cursor.return_value
        executed_sql = [c.args[0] for c in cursor.execute.call_args_list]
        assert any("CREATE TABLE IF NOT EXISTS pipeline_runs" in sql for sql in executed_sql)
        assert any("ON DELETE CASCADE" in sql for sql in executed_sql)
        assert any("pg_constraint" in sql for sql in executed_sql)

    def test_cascade_migration_covers_every_child_table(self):
        from reposentinel.services.state_store import _CASCADE_MIGRATION, _RUN_ID_CHILD_TABLES

        for table in _RUN_ID_CHILD_TABLES:
            assert f"'{table}'" in _CASCADE_MIGRATION

    def test_ddl_declares_cascade_for_every_child_table(self):
        from reposentinel.services.state_store import _DDL, _RUN_ID_CHILD_TABLES

        # Every child table's CREATE TABLE block must reference pipeline_runs
        # with ON DELETE CASCADE so fresh databases get it right immediately.
        for table in _RUN_ID_CHILD_TABLES:
            start = _DDL.index(f"CREATE TABLE IF NOT EXISTS {table}")
            end = _DDL.index(";", start)
            block = _DDL[start:end]
            assert "ON DELETE CASCADE" in block, f"{table} missing ON DELETE CASCADE"


class TestCleanupOldRecords:
    def test_cleanup_no_longer_manually_deletes_children(self, store, mock_conn):
        """Children are now handled by ON DELETE CASCADE — cleanup should
        only ever touch pipeline_runs and content_inventory_cache directly."""
        store.cleanup_old_records()
        cursor = mock_conn.cursor.return_value
        executed_sql = " ".join(c.args[0] for c in cursor.execute.call_args_list)
        assert "DELETE FROM pipeline_runs" in executed_sql
        assert "DELETE FROM content_inventory_cache" in executed_sql
        assert "DELETE FROM agent_outputs" not in executed_sql


class TestPipelineEvents:
    """The append-only forensic trail added alongside the cascade fix."""

    def test_log_event_inserts_row(self, store, mock_conn):
        store.log_event("run-001", "status_transition", {"status": "ANALYZING"})
        cursor = mock_conn.cursor.return_value
        sql = cursor.execute.call_args[0][0]
        assert "INSERT INTO pipeline_events" in sql

    def test_log_event_never_raises(self, store, mock_conn):
        """Logging an event must never be able to take down a pipeline node —
        even if the run_id doesn't exist yet (FK violation) or the DB call
        fails outright."""
        cursor = mock_conn.cursor.return_value
        cursor.execute.side_effect = psycopg2.errors.ForeignKeyViolation("no such run")
        store.log_event("missing-run", "status_transition", {"status": "ANALYZING"})  # no raise

    def test_get_events_for_run_queries_by_run_id(self, store, mock_conn):
        store.get_events_for_run("run-001")
        cursor = mock_conn.cursor.return_value
        sql, params = cursor.execute.call_args[0]
        assert "FROM pipeline_events" in sql
        assert params == ("run-001",)

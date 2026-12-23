"""Unit tests for service layer: StateStore, GitHubClient, EmailGateway."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import pytest

from reposentinel.schemas.core import ApprovalStatus, PipelineStatus

# ---------------------------------------------------------------------------
# StateStore tests
# ---------------------------------------------------------------------------


class TestStateStore:
    """Test StateStore using an in-memory mock psycopg2 connection."""

    @pytest.fixture()
    def mock_conn(self):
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
    def store(self, mock_conn):
        with patch("psycopg2.connect", return_value=mock_conn):
            from reposentinel.services.state_store import StateStore

            s = StateStore("postgresql://fake/test")
            s.connect()
            return s

    def test_create_run_executes_insert(self, store, mock_conn):
        store.create_run("run-001", {"key": "value"})
        cursor = mock_conn.cursor.return_value
        assert cursor.execute.called
        sql = cursor.execute.call_args[0][0]
        assert "INSERT INTO pipeline_runs" in sql

    def test_update_run_status_calls_update(self, store, mock_conn):
        from reposentinel.schemas.core import PipelineStatus

        store.update_run_status("run-001", PipelineStatus.ANALYZING, "repo_analyst")
        cursor = mock_conn.cursor.return_value
        sql = cursor.execute.call_args[0][0]
        assert "UPDATE pipeline_runs" in sql

    def test_save_agent_output_hashes_input(self, store, mock_conn):
        store.save_agent_output(
            run_id="run-001",
            agent_name="repo_analyst",
            output={"result": "ok"},
            execution_time_ms=100,
            input_payload={"key": "val"},
        )
        cursor = mock_conn.cursor.return_value
        sql = cursor.execute.call_args[0][0]
        assert "INSERT INTO agent_outputs" in sql

    def test_get_approval_status_pending_when_no_row(self, store, mock_conn):
        mock_conn.cursor.return_value.fetchone.return_value = None
        status = store.get_approval_status("run-001")
        assert status == ApprovalStatus.PENDING

    def test_consume_token_unknown_is_refused(self, store, mock_conn):
        mock_conn.cursor.return_value.fetchone.return_value = None
        assert store.consume_approval_token("bad", ApprovalStatus.APPROVED) is None

    def test_consume_token_used_expired_or_wrong_action_is_refused(self, store, mock_conn):
        # The run exists, but the guarded UPDATE matches no row.
        mock_conn.cursor.return_value.fetchone.side_effect = [{"run_id": "run-1"}, None]
        assert store.consume_approval_token("tok", ApprovalStatus.APPROVED) is None

    def test_consume_token_returns_run_and_closes_siblings(self, store, mock_conn):
        cursor = mock_conn.cursor.return_value
        cursor.fetchone.side_effect = [{"run_id": "run-1"}, {"run_id": "run-1"}]
        assert store.consume_approval_token("tok", ApprovalStatus.APPROVED) == "run-1"
        assert "SET status='timeout'" in cursor.execute.call_args_list[-1].args[0]

    def test_raw_token_never_reaches_the_database(self, store, mock_conn):
        cursor = mock_conn.cursor.return_value
        store.store_approval_token(
            "run-1", "raw-secret", datetime.utcnow(), ApprovalStatus.APPROVED
        )
        store.consume_approval_token("raw-secret", ApprovalStatus.APPROVED)
        assert "raw-secret" not in str(cursor.execute.call_args_list)

    def test_error_log_is_redacted(self, store, mock_conn):
        store.update_run_status("r", PipelineStatus.FAILED, error_log="bad ghp_" + "a" * 36)
        assert "ghp_a" not in str(mock_conn.cursor.return_value.execute.call_args_list)

    def test_get_run_returns_row_as_dict(self, store, mock_conn):
        mock_conn.cursor.return_value.fetchone.return_value = {
            "run_id": "run-001",
            "status": "COMPLETED",
        }
        run = store.get_run("run-001")
        assert run == {"run_id": "run-001", "status": "COMPLETED"}

    def test_get_run_returns_none_when_missing(self, store, mock_conn):
        mock_conn.cursor.return_value.fetchone.return_value = None
        assert store.get_run("missing") is None

    def test_list_recent_runs_orders_by_trigger_time(self, store, mock_conn):
        mock_conn.cursor.return_value.fetchall.return_value = [{"run_id": "run-001"}]
        runs = store.list_recent_runs(limit=5)
        assert runs == [{"run_id": "run-001"}]
        sql, params = mock_conn.cursor.return_value.execute.call_args[0]
        assert "ORDER BY trigger_time DESC" in sql
        assert params == (5, 0)

    def test_get_agent_output_returns_latest(self, store, mock_conn):
        mock_conn.cursor.return_value.fetchone.return_value = {"output_json": {"gaps": []}}
        result = store.get_agent_output("run-001", "repo_analyst")
        assert result == {"gaps": []}

    def test_get_agent_output_none_when_missing(self, store, mock_conn):
        mock_conn.cursor.return_value.fetchone.return_value = None
        assert store.get_agent_output("run-001", "repo_analyst") is None

    def test_is_token_pending(self, store, mock_conn):
        mock_conn.cursor.return_value.fetchone.return_value = {"?column?": 1}
        assert store.is_token_pending("tok", ApprovalStatus.APPROVED) is True
        mock_conn.cursor.return_value.fetchone.return_value = None
        assert store.is_token_pending("tok", ApprovalStatus.APPROVED) is False

    def test_cache_inventory_inserts_with_given_sha(self, store, mock_conn):
        store.cache_inventory("run-001", "deadbeef", {"files": []})
        sql, params = mock_conn.cursor.return_value.execute.call_args[0]
        assert "INSERT INTO content_inventory_cache" in sql
        assert params[1] == "deadbeef"

    def test_get_cached_inventory_returns_json(self, store, mock_conn):
        mock_conn.cursor.return_value.fetchone.return_value = {"inventory_json": {"files": []}}
        assert store.get_cached_inventory("deadbeef") == {"files": []}

    def test_sum_tokens_for_run(self, store, mock_conn):
        mock_conn.cursor.return_value.fetchone.return_value = {"total": 4321}
        assert store.sum_tokens_for_run("run-001") == 4321

    def test_sum_tokens_for_run_defaults_to_zero(self, store, mock_conn):
        mock_conn.cursor.return_value.fetchone.return_value = None
        assert store.sum_tokens_for_run("run-001") == 0

    def test_sum_cost_for_run(self, store, mock_conn):
        mock_conn.cursor.return_value.fetchone.return_value = {"total": 1.2345}
        assert store.sum_cost_for_run("run-001") == 1.2345

    def test_sum_cost_for_run_defaults_to_zero(self, store, mock_conn):
        mock_conn.cursor.return_value.fetchone.return_value = None
        assert store.sum_cost_for_run("run-001") == 0.0

    def test_save_run_health_inserts_verdict_and_signals(self, store, mock_conn):
        store.save_run_health("run-001", verdict="degraded", signals=[{"name": "x", "detail": "y"}])
        cursor = mock_conn.cursor.return_value
        sql, params = cursor.execute.call_args[0]
        assert "INSERT INTO run_health" in sql
        assert "degraded" in params

    def test_get_run_health_returns_row_as_dict(self, store, mock_conn):
        mock_conn.cursor.return_value.fetchone.return_value = {
            "run_id": "run-001",
            "verdict": "healthy",
        }
        assert store.get_run_health("run-001") == {"run_id": "run-001", "verdict": "healthy"}

    def test_get_run_health_returns_none_when_missing(self, store, mock_conn):
        mock_conn.cursor.return_value.fetchone.return_value = None
        assert store.get_run_health("run-001") is None

    def test_save_agent_output_persists_cost_usd(self, store, mock_conn):
        store.save_agent_output(
            run_id="run-001",
            agent_name="repo_analyst",
            output={"result": "ok"},
            total_tokens=500,
            cost_usd=0.0123,
        )
        cursor = mock_conn.cursor.return_value
        sql, params = cursor.execute.call_args[0]
        assert "cost_usd" in sql
        assert 0.0123 in params


# ---------------------------------------------------------------------------
# GitHubClient tests
# ---------------------------------------------------------------------------


class TestGitHubClient:
    @pytest.fixture()
    def mock_github(self):
        with patch("reposentinel.services.github_client.Github") as MockG:
            mock_g = MagicMock()
            MockG.return_value = mock_g
            yield mock_g

    @pytest.fixture()
    def client(self, mock_github):
        from reposentinel.services.github_client import GitHubClient

        return GitHubClient("fake-token", "https://github.com/test-owner/test-repo")

    def test_repo_name_parsed_correctly(self, client):
        assert client._repo_name == "test-owner/test-repo"

    def test_get_repo_tree_returns_list(self, client, mock_github):
        mock_repo = MagicMock()
        mock_github.get_repo.return_value = mock_repo
        mock_tree = MagicMock()
        mock_item = MagicMock()
        mock_item.path = "README.md"
        mock_item.type = "blob"
        mock_item.size = 100
        mock_item.sha = "abc"
        mock_tree.tree = [mock_item]
        mock_repo.get_git_tree.return_value = mock_tree

        tree = client.get_repo_tree("main")
        assert len(tree) == 1
        assert tree[0]["path"] == "README.md"
        assert tree[0]["type"] == "blob"

    def test_get_file_content_returns_none_on_missing(self, client, mock_github):
        from github import UnknownObjectException

        mock_repo = MagicMock()
        mock_github.get_repo.return_value = mock_repo
        mock_repo.get_contents.side_effect = UnknownObjectException(404, {}, {})

        result = client.get_file_content("nonexistent.md", "main")
        assert result is None

    def test_create_branch_success(self, client, mock_github):
        mock_repo = MagicMock()
        mock_github.get_repo.return_value = mock_repo
        mock_branch = MagicMock()
        mock_branch.commit.sha = "base_sha"
        mock_repo.get_branch.return_value = mock_branch

        result = client.create_branch("feature/new-branch", "main")
        assert result is True
        mock_repo.create_git_ref.assert_called_once_with(
            "refs/heads/feature/new-branch", "base_sha"
        )

    def test_create_pull_request_returns_url(self, client, mock_github):
        mock_repo = MagicMock()
        mock_github.get_repo.return_value = mock_repo
        mock_pr = MagicMock()
        mock_pr.number = 5
        mock_pr.html_url = "https://github.com/test-owner/test-repo/pull/5"
        mock_repo.create_pull.return_value = mock_pr

        url = client.create_pull_request("Title", "Body", "feature", "main")
        assert url == "https://github.com/test-owner/test-repo/pull/5"

    def test_get_latest_commit_sha(self, client, mock_github):
        mock_repo = MagicMock()
        mock_github.get_repo.return_value = mock_repo
        mock_repo.get_branch.return_value.commit.sha = "headsha123"
        assert client.get_latest_commit_sha("main") == "headsha123"

    def test_get_file_last_modified_returns_iso_date(self, client, mock_github):
        from datetime import datetime

        mock_repo = MagicMock()
        mock_github.get_repo.return_value = mock_repo
        commit = MagicMock()
        commit.commit.author.date = datetime(2025, 1, 15, tzinfo=UTC)
        mock_repo.get_commits.return_value = [commit]

        result = client.get_file_last_modified("docs/x.md", "main")
        assert result == "2025-01-15T00:00:00+00:00"

    def test_get_file_last_modified_returns_none_when_no_history(self, client, mock_github):
        mock_repo = MagicMock()
        mock_github.get_repo.return_value = mock_repo
        mock_repo.get_commits.return_value = []
        assert client.get_file_last_modified("docs/x.md", "main") is None

    def test_get_file_last_modified_returns_none_on_github_error(self, client, mock_github):
        from github import GithubException

        mock_repo = MagicMock()
        mock_github.get_repo.return_value = mock_repo
        mock_repo.get_commits.side_effect = GithubException(404, {}, {})
        assert client.get_file_last_modified("docs/x.md", "main") is None

    def test_create_or_update_file_updates_existing(self, client, mock_github):
        mock_repo = MagicMock()
        mock_github.get_repo.return_value = mock_repo
        existing = MagicMock()
        existing.sha = "old_sha"
        mock_repo.get_contents.return_value = existing
        mock_repo.update_file.return_value = {"commit": MagicMock(sha="new_commit_sha")}

        sha = client.create_or_update_file("docs/x.md", "content", "update x", "main")
        assert sha == "new_commit_sha"
        mock_repo.update_file.assert_called_once()
        mock_repo.create_file.assert_not_called()

    def test_create_or_update_file_creates_when_missing(self, client, mock_github):
        from github import UnknownObjectException

        mock_repo = MagicMock()
        mock_github.get_repo.return_value = mock_repo
        mock_repo.get_contents.side_effect = UnknownObjectException(404, {}, {})
        mock_repo.create_file.return_value = {"commit": MagicMock(sha="created_sha")}

        sha = client.create_or_update_file("docs/new.md", "content", "add new", "main")
        assert sha == "created_sha"
        mock_repo.create_file.assert_called_once()

    def test_search_repositories_returns_items(self, client, mock_github):
        from datetime import datetime

        repo = MagicMock()
        repo.full_name = "awesome/repo"
        repo.html_url = "https://github.com/awesome/repo"
        repo.description = "Cool stuff"
        repo.stargazers_count = 42
        repo.updated_at = datetime(2025, 1, 1, tzinfo=UTC)
        mock_github.search_repositories.return_value = [repo]

        results = client.search_repositories("deep learning", max_results=5)
        assert len(results) == 1
        assert results[0]["title"] == "awesome/repo"
        assert results[0]["stars"] == 42

    def test_search_repositories_returns_empty_on_error(self, client, mock_github):
        from github import GithubException

        mock_github.search_repositories.side_effect = GithubException(403, {}, {})
        results = client.search_repositories("deep learning")
        assert results == []

    def test_search_repositories_handles_short_paginated_result(self, client, mock_github):
        """Regression test for the months-long "list index out of range" bug.

        Production logs showed content_scout.github_search_failed with
        error="list index out of range" on essentially every GitHub search,
        every week. The old code did `results[:max_results]` on PyGithub's
        PaginatedList — slicing fetches pages lazily and indexes into them
        internally, and when fewer results exist than max_results the last
        page fetch can come up short and raise a bare IndexError deep inside
        PyGithub. That's not a GithubException, so it skipped this method's
        except clause entirely and silently zeroed out every GitHub search
        result. This fake reproduces exactly that: normal iteration works,
        but `__getitem__` with a slice blows up, like the real PaginatedList
        does when it runs out of results mid-page.
        """
        from datetime import datetime

        class _FakePaginatedListWithBrokenSlicing:
            def __init__(self, items):
                self._items = items

            def __iter__(self):
                return iter(self._items)

            def __getitem__(self, index):
                if isinstance(index, slice):
                    raise IndexError("list index out of range")
                return self._items[index]

        repo = MagicMock()
        repo.full_name = "awesome/repo"
        repo.html_url = "https://github.com/awesome/repo"
        repo.description = "Cool stuff"
        repo.stargazers_count = 42
        repo.updated_at = datetime(2025, 1, 1, tzinfo=UTC)
        mock_github.search_repositories.return_value = _FakePaginatedListWithBrokenSlicing([repo])

        results = client.search_repositories("deep learning", max_results=5)
        assert len(results) == 1
        assert results[0]["title"] == "awesome/repo"

    def test_get_repo_tree_raises_on_github_error(self, client, mock_github):
        from github import GithubException

        mock_repo = MagicMock()
        mock_github.get_repo.return_value = mock_repo
        mock_repo.get_git_tree.side_effect = GithubException(500, {}, {})
        with pytest.raises(GithubException):
            client.get_repo_tree("main")


# ---------------------------------------------------------------------------
# EmailGateway tests
# ---------------------------------------------------------------------------


class TestEmailGateway:
    @pytest.fixture()
    def gateway(self, settings, mock_state_store):
        from reposentinel.services.email_gateway import EmailGateway

        return EmailGateway(settings=settings, state_store=mock_state_store)

    def test_generate_token_is_deterministic_shape(self, gateway):
        t1 = gateway._generate_token()
        t2 = gateway._generate_token()
        assert len(t1) == 64  # SHA-256 hex
        assert t1 != t2

    @pytest.mark.asyncio
    async def test_wait_for_approval_returns_approved(self, gateway, mock_state_store):
        mock_state_store.get_approval_status.return_value = ApprovalStatus.APPROVED
        result = await gateway.wait_for_approval("run-001", poll_interval_seconds=0)
        assert result == ApprovalStatus.APPROVED

    @pytest.mark.asyncio
    async def test_wait_for_approval_returns_rejected(self, gateway, mock_state_store):
        mock_state_store.get_approval_status.return_value = ApprovalStatus.REJECTED
        result = await gateway.wait_for_approval("run-001", poll_interval_seconds=0)
        assert result == ApprovalStatus.REJECTED

    def test_process_token_valid(self, gateway, mock_state_store):
        mock_state_store.consume_approval_token.return_value = "run-001"
        result = gateway.process_token("valid-token", approved=True)
        assert result is True
        mock_state_store.consume_approval_token.assert_called_once_with(
            "valid-token", ApprovalStatus.APPROVED, ""
        )

    def test_process_token_invalid(self, gateway, mock_state_store):
        mock_state_store.consume_approval_token.return_value = None
        result = gateway.process_token("invalid-token", approved=False)
        assert result is False

    def test_send_approval_email_stores_tokens(self, gateway, mock_state_store):
        with patch("smtplib.SMTP") as mock_smtp:
            mock_smtp.return_value.__enter__ = MagicMock(return_value=mock_smtp.return_value)
            mock_smtp.return_value.__exit__ = MagicMock(return_value=False)
            mock_smtp.return_value.send_message = MagicMock()

            approve_token, reject_token = gateway.send_approval_email(
                "run-001",
                {"change_count": 3, "highlights": ["Added DL section"]},
                quality_score=88.0,
            )

        assert len(approve_token) == 64
        assert len(reject_token) == 64
        assert approve_token != reject_token
        # Two tokens should be persisted
        assert mock_state_store.store_approval_token.call_count == 2

    def test_send_approval_email_raises_on_smtp_failure(self, gateway, mock_state_store):
        with patch("smtplib.SMTP", side_effect=ConnectionRefusedError("no server")):
            with pytest.raises(ConnectionRefusedError):
                gateway.send_approval_email("run-001", {"change_count": 1}, quality_score=80.0)

    def test_send_failure_notification_sends_email(self, gateway):
        with patch("smtplib.SMTP") as mock_smtp:
            mock_smtp.return_value.__enter__ = MagicMock(return_value=mock_smtp.return_value)
            mock_smtp.return_value.__exit__ = MagicMock(return_value=False)
            gateway.send_failure_notification("run-001", "ValueError: something broke")
        mock_smtp.return_value.send_message.assert_called_once()

    def test_send_failure_notification_swallows_smtp_error(self, gateway):
        """Unlike send_approval_email, a failed failure-notification must not
        raise — there's nothing useful to do with that exception, and it
        must never prevent the rest of the failure-handling path from
        running (status update, etc.)."""
        with patch("smtplib.SMTP", side_effect=ConnectionRefusedError("no server")):
            gateway.send_failure_notification("run-001", "boom")  # must not raise

    def test_send_degraded_notification_sends_email_with_signals(self, gateway):
        from reposentinel.services.run_health import HealthSignal, RunHealth, RunVerdict

        health = RunHealth(
            verdict=RunVerdict.DEGRADED,
            signals=[HealthSignal(name="source_zero_results", detail="youtube returned 0 results")],
        )
        with patch("smtplib.SMTP") as mock_smtp:
            mock_smtp.return_value.__enter__ = MagicMock(return_value=mock_smtp.return_value)
            mock_smtp.return_value.__exit__ = MagicMock(return_value=False)
            gateway.send_degraded_notification("run-001", health)
        mock_smtp.return_value.send_message.assert_called_once()
        sent_body = str(mock_smtp.return_value.send_message.call_args[0][0])
        assert "source_zero_results" in sent_body
        assert "youtube returned 0 results" in sent_body

    def test_send_degraded_notification_swallows_smtp_error(self, gateway):
        from reposentinel.services.run_health import RunHealth, RunVerdict

        health = RunHealth(verdict=RunVerdict.DEGRADED, signals=[])
        with patch("smtplib.SMTP", side_effect=ConnectionRefusedError("no server")):
            gateway.send_degraded_notification("run-001", health)  # must not raise

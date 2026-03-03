"""Unit tests for service layer: StateStore, GitHubClient, EmailGateway."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch, AsyncMock

import pytest

from reposentinel.schemas.core import ApprovalStatus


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

    def test_update_approval_token_not_found(self, store, mock_conn):
        mock_conn.cursor.return_value.fetchone.return_value = None
        result = store.update_approval_token("bad-token", ApprovalStatus.APPROVED)
        assert result is False

    def test_update_approval_token_expired(self, store, mock_conn):
        expired = datetime.utcnow() - timedelta(hours=1)
        mock_conn.cursor.return_value.fetchone.return_value = {
            "token_id": 1,
            "expires_at": expired,
        }
        result = store.update_approval_token("some-token", ApprovalStatus.APPROVED)
        assert result is False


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
        from github import GithubException
        mock_repo = MagicMock()
        mock_github.get_repo.return_value = mock_repo
        mock_repo.get_contents.side_effect = GithubException(404, {}, {})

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


# ---------------------------------------------------------------------------
# EmailGateway tests
# ---------------------------------------------------------------------------

class TestEmailGateway:
    @pytest.fixture()
    def gateway(self, settings, mock_state_store):
        from reposentinel.services.email_gateway import EmailGateway
        return EmailGateway(settings=settings, state_store=mock_state_store)

    def test_generate_token_is_deterministic_shape(self, gateway):
        t1 = gateway._generate_token("run-001")
        t2 = gateway._generate_token("run-002")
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
        mock_state_store.update_approval_token.return_value = True
        result = gateway.process_token("valid-token", approved=True)
        assert result is True
        mock_state_store.update_approval_token.assert_called_once_with(
            "valid-token", ApprovalStatus.APPROVED, ""
        )

    def test_process_token_invalid(self, gateway, mock_state_store):
        mock_state_store.update_approval_token.return_value = False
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
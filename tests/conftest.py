"""Shared pytest fixtures for the RepoSentinel test suite."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from reposentinel.config.settings import Settings
from reposentinel.schemas.core import (
    AgentContext,
    ApprovalStatus,
)

# ---------------------------------------------------------------------------
# Settings fixture — always use test values, never hit real APIs
# ---------------------------------------------------------------------------


@pytest.fixture()
def settings() -> Settings:
    return Settings(
        # Not "auto", or tests of a run would only check the keys on Wednesdays.
        run_mode="run",
        github_repo_url="https://github.com/test-owner/test-repo",
        target_branch="main",
        github_pat="ghp_fake_token",
        tavily_api_key="tvly_fake",
        youtube_api_key="yt_fake",
        smtp_host="localhost",
        smtp_port=1025,
        recipient_email="test@example.com",
        provider="gemini",
        model_name="gemini-1.5-flash",
        gemini_api_key="AIzaFAKE_test_key_do_not_use",
        temperature=0.0,
        max_tokens_per_call=512,
        quality_threshold=75,
        database_url="postgresql://postgres:postgres@localhost:5432/test_reposentinel",
        approval_ttl_hours=72,
        max_results_per_source=3,
        relevance_threshold=0.7,
    )


# ---------------------------------------------------------------------------
# AgentContext
# ---------------------------------------------------------------------------


@pytest.fixture()
def base_context(settings) -> AgentContext:
    return AgentContext(
        run_id="test-run-001",
        repo_url=settings.github_repo_url,
        target_branch=settings.target_branch,
        payload={},
    )


# ---------------------------------------------------------------------------
# GitHub client mock
# ---------------------------------------------------------------------------


@pytest.fixture()
def mock_github_client():
    client = MagicMock()
    client.get_repo_tree.return_value = [
        {"path": "README.md", "type": "blob", "size": 1200, "sha": "abc123"},
        {
            "path": "docs/python_for_data_science/README.md",
            "type": "blob",
            "size": 3000,
            "sha": "def456",
        },
        {
            "path": "docs/machine_learning/supervised_learning.ipynb",
            "type": "blob",
            "size": 8000,
            "sha": "ghi789",
        },
    ]
    client.get_latest_commit_sha.return_value = "sha123abc"
    client.get_file_content.return_value = "# Sample content\n\nSome text here."
    client.get_file_last_modified.return_value = (
        datetime.now(UTC) - timedelta(days=30)
    ).isoformat()
    client.search_repositories.return_value = [
        {
            "title": "awesome-ml/deep-learning-repo",
            "url": "https://github.com/awesome-ml/deep-learning-repo",
            "description": "Deep learning examples",
            "stars": 1500,
            "updated": "2025-01-15T00:00:00",
        }
    ]
    client.create_branch.return_value = True
    client.create_or_update_file.return_value = "commit_sha_12345"
    client.create_pull_request.return_value = "https://github.com/test-owner/test-repo/pull/42"
    return client


# ---------------------------------------------------------------------------
# State store mock
# ---------------------------------------------------------------------------


@pytest.fixture()
def mock_state_store():
    store = MagicMock()
    store.get_approval_status.return_value = ApprovalStatus.APPROVED
    store.consume_approval_token.return_value = "test-run-001"
    store.get_agent_output.return_value = None
    return store


# ---------------------------------------------------------------------------
# LLM mock
# ---------------------------------------------------------------------------


@pytest.fixture()
def mock_llm():
    llm = AsyncMock()
    llm.ainvoke.return_value = MagicMock(
        content='[{"topic": "Deep Learning", "priority": "P1", "reason": "Missing coverage", "suggested_actions": ["add_topic"]}]',
        # Explicit None, not the MagicMock default: a real response's
        # usage_metadata is a dict or absent, never a MagicMock. Leaving
        # this unset would make `response.usage_metadata` auto-fabricate a
        # truthy MagicMock, which extract_usage() would then try to call
        # .get(...) on and blow up computing a real cost from it.
        usage_metadata=None,
    )
    # `.bind(...)` is a *synchronous* LangChain method that returns a new
    # Runnable — but AsyncMock makes every unconfigured child attribute an
    # AsyncMock too, so `llm.bind(...)` would itself return an un-awaited
    # coroutine instead of an object with a working `.ainvoke`. Pin it down
    # to behave like the real thing: a sync call that hands back something
    # with the same (already-configured) async `.ainvoke`.
    llm.bind = MagicMock(return_value=llm)
    return llm


# ---------------------------------------------------------------------------
# Sample data fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def sample_improvement_plan() -> list[dict[str, Any]]:
    return [
        {
            "action": "add_topic",
            "target_path": "docs/deep_learning/README.md",
            "topic": "Deep Learning",
            "priority": "P1",
            "estimated_effort": "medium",
        },
        {
            "action": "add_topic",
            "target_path": "docs/nlp/README.md",
            "topic": "Natural Language Processing",
            "priority": "P1",
            "estimated_effort": "medium",
        },
    ]


@pytest.fixture()
def sample_discovered_content() -> list[dict[str, Any]]:
    return [
        {
            "title": "Deep Learning with PyTorch",
            "url": "https://example.com/deep-learning-pytorch",
            "source": "tavily",
            "published_date": "2025-01-10",
            "summary": "Comprehensive guide to deep learning using PyTorch framework.",
            "relevance_score": 0.92,
            "gap_topic": "Deep Learning",
        },
        {
            "title": "Neural Networks Explained",
            "url": "https://arxiv.org/abs/2501.00001",
            "source": "arxiv",
            "published_date": "2025-01-05",
            "summary": "Survey paper on neural network architectures.",
            "relevance_score": 0.85,
            "gap_topic": "Deep Learning",
        },
    ]


@pytest.fixture()
def sample_generated_files() -> dict[str, str]:
    return {
        "docs/deep_learning/README.md": (
            "# Deep Learning\n\n"
            "## Overview\n\nDeep learning is a subset of machine learning.\n\n"
            "## Learning Resources\n\n"
            "- [Deep Learning with PyTorch](https://example.com/deep-learning-pytorch) — "
            "Comprehensive guide to deep learning using PyTorch framework.\n\n"
            "## Projects & Exercises\n\n"
            "- Build a simple neural network classifier\n"
        )
    }

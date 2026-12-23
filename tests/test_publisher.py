"""Unit tests for PublisherAgent."""

from __future__ import annotations

import pytest

from reposentinel.agents.publisher import PublisherAgent
from reposentinel.schemas.core import AgentContext, AgentStatus


@pytest.fixture()
def agent(settings, mock_github_client):
    return PublisherAgent(settings=settings, github_client=mock_github_client)


@pytest.fixture()
def context_for_publish(base_context, sample_generated_files):
    return AgentContext(
        run_id=base_context.run_id,
        repo_url=base_context.repo_url,
        target_branch=base_context.target_branch,
        payload={
            "generated_files": sample_generated_files,
            "change_manifest": [
                {
                    "path": "docs/deep_learning/README.md",
                    "action": "create",
                    "summary": "Added deep learning section",
                    "rationale": "Gap identified",
                }
            ],
            "quality_score": 88.5,
        },
    )


class TestPublisherAgent:
    def test_name(self, agent):
        assert agent.name == "publisher"

    def test_get_schema(self, agent):
        from reposentinel.schemas.core import PublisherOutput

        assert agent.get_schema() is PublisherOutput

    @pytest.mark.asyncio
    async def test_validate_input_valid(self, agent, context_for_publish):
        assert await agent.validate_input(context_for_publish) is True

    @pytest.mark.asyncio
    async def test_validate_input_no_files(self, agent, base_context):
        assert await agent.validate_input(base_context) is False

    @pytest.mark.asyncio
    async def test_execute_creates_branch(self, agent, context_for_publish, mock_github_client):
        await agent.execute(context_for_publish)
        mock_github_client.create_branch.assert_called_once()
        call_args = mock_github_client.create_branch.call_args
        branch_name = call_args[0][0]
        assert branch_name.startswith("reposentinel/update-")

    @pytest.mark.asyncio
    async def test_execute_commits_all_files(self, agent, context_for_publish, mock_github_client):
        await agent.execute(context_for_publish)
        # One file in sample_generated_files
        assert mock_github_client.create_or_update_file.call_count == 1

    @pytest.mark.asyncio
    async def test_execute_opens_pr(self, agent, context_for_publish, mock_github_client):
        output = await agent.execute(context_for_publish)
        mock_github_client.create_pull_request.assert_called_once()
        assert output.data["pr_url"] == "https://github.com/test-owner/test-repo/pull/42"

    @pytest.mark.asyncio
    async def test_execute_returns_correct_file_count(self, agent, context_for_publish):
        output = await agent.execute(context_for_publish)
        assert output.data["files_published"] == 1

    @pytest.mark.asyncio
    async def test_execute_success_status(self, agent, context_for_publish):
        output = await agent.execute(context_for_publish)
        assert output.status == AgentStatus.SUCCESS
        assert output.agent_name == "publisher"

    def test_pr_body_contains_run_id(self, agent):
        body = agent._build_pr_body("run-abc-123", [], 90.0, "20260301")
        assert "run-abc-123" in body

    def test_pr_body_contains_quality_score(self, agent):
        body = agent._build_pr_body("run-001", [], 85.5, "20260301")
        assert "85.5" in body

    def test_pr_body_change_table(self, agent):
        manifest = [
            {
                "path": "docs/ml/README.md",
                "action": "create",
                "summary": "Added ML section",
                "rationale": "Gap",
            }
        ]
        body = agent._build_pr_body("run-001", manifest, 90.0, "20260301")
        assert "docs/ml/README.md" in body
        assert "create" in body

    @pytest.mark.asyncio
    async def test_branch_name_includes_run_id_prefix(
        self, agent, context_for_publish, mock_github_client
    ):
        await agent.execute(context_for_publish)
        call_args = mock_github_client.create_branch.call_args[0]
        branch_name = call_args[0]
        # run_id[:8] should appear in branch name
        assert context_for_publish.run_id[:8] in branch_name

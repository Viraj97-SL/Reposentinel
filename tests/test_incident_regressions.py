"""One test per way production actually broke between 2026-08 and 2026-12."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import psycopg2
import pytest
from github import GithubException

from reposentinel.agents import orchestrator as orch_module
from reposentinel.agents.publisher import PublisherAgent
from reposentinel.agents.synthesis_engine import SynthesisEngineAgent
from reposentinel.schemas.core import AgentContext, ApprovalStatus, DiscoveredItem, PipelineStatus
from reposentinel.services import preflight, state_store
from reposentinel.services.github_client import GitHubClient
from reposentinel.services.startup_report import report_publish_failure, report_startup_failure

ITEM = DiscoveredItem(
    title="Guide", url="https://ok.example/g", source="tavily", gap_topic="DL", summary="s"
)


@pytest.fixture()
def orchestrator(settings):
    with (
        patch.object(orch_module, "get_settings", return_value=settings),
        patch("reposentinel.services.github_client.Github"),
    ):
        orch = orch_module.Orchestrator()
    orch._store = MagicMock()
    orch._store.sum_tokens_for_run.return_value = 0
    orch._memory = MagicMock()
    orch._email = MagicMock()
    orch._ml_scorer = MagicMock()
    return orch


class TestStartupFailuresAreVisible:
    """2026-12-06/13/20: dead PAT, no run row, no email."""

    def test_main_reports_and_exits_nonzero(self, settings):
        with (
            patch.object(orch_module, "get_settings", return_value=settings),
            patch.object(orch_module, "configure_logging"),
            patch.object(
                orch_module, "Orchestrator", side_effect=RuntimeError("401 Bad credentials")
            ),
            patch.object(orch_module, "report_startup_failure") as report,
        ):
            assert orch_module.main() == 1
        report.assert_called_once_with(settings, "401 Bad credentials")

    @pytest.mark.parametrize(("succeeded", "code"), [(True, 0), (False, 1)])
    def test_exit_code_follows_outcome(self, settings, succeeded, code):
        settings = settings.model_copy(update={"workflow_version": "v1"})
        orch = MagicMock()
        orch.run = AsyncMock(return_value=succeeded)
        with (
            patch.object(orch_module, "get_settings", return_value=settings),
            patch.object(orch_module, "configure_logging"),
            patch.object(orch_module, "check_llm"),
            patch.object(orch_module, "Orchestrator", return_value=orch),
        ):
            assert orch_module.main() == code

    def test_email_is_sent_even_when_database_is_down(self, settings):
        with (
            patch("reposentinel.services.startup_report.StateStore") as store,
            patch("reposentinel.services.startup_report.EmailGateway") as email,
        ):
            store.return_value.connect.side_effect = psycopg2.OperationalError("down")
            report_startup_failure(settings, "boom")
        assert email.return_value.send_failure_notification.call_args[0][1] == "boom"


class TestLlmPreflight:
    """2026-10-25 / 11-01: dead Gemini key reported as "QA score 0.0"."""

    @pytest.mark.parametrize(
        "message", ["400 API key not valid. Please pass a valid API key.", "PERMISSION_DENIED"]
    )
    def test_rejected_key_stops_the_run(self, settings, message):
        with patch.object(preflight, "build_chat_llm") as build:
            build.return_value.invoke.side_effect = RuntimeError(message)
            with pytest.raises(RuntimeError, match="Refusing to start"):
                preflight.check_llm(settings)

    def test_missing_model_is_recognised_through_the_wrapper(self, settings):
        cause = RuntimeError("gone")
        cause.code = 404
        wrapped = RuntimeError("model error")
        wrapped.__cause__ = cause
        with patch.object(preflight, "build_chat_llm") as build:
            build.return_value.invoke.side_effect = wrapped
            with pytest.raises(RuntimeError, match="Refusing to start"):
                preflight.check_llm(settings)

    def test_transient_outage_does_not(self, settings):
        with patch.object(preflight, "build_chat_llm") as build:
            build.return_value.invoke.side_effect = RuntimeError("503 overloaded")
            preflight.check_llm(settings)

    def test_retired_model_is_flagged(self, settings):
        settings.model_name = "gemini-2.5-pro"
        assert any("gemini-3.8-flash" in w for w in preflight.validate_settings(settings).warnings)


class TestTokenExpiry:
    @pytest.mark.parametrize(("days", "warns"), [(3, True), (60, False)])
    def test_warns_only_when_close(self, days, warns):
        gh = MagicMock()
        gh.token_expiry.return_value = datetime.now(UTC) + timedelta(days=days)
        assert bool(preflight.github_token_warning(gh)) is warns

    @pytest.mark.parametrize(
        ("header", "expected"),
        [
            ("2027-03-01 10:00:00 UTC", datetime(2027, 3, 1, 10, tzinfo=UTC)),
            ("2027-03-01 10:00:00 +0000", datetime(2027, 3, 1, 10, tzinfo=UTC)),
            ("garbage", None),
            (None, None),
        ],
    )
    def test_header_parsing(self, header, expected):
        with patch("reposentinel.services.github_client.Github") as gh:
            gh.return_value.get_repo.return_value.raw_headers = {
                "github-authentication-token-expiration": header
            }
            assert GitHubClient("t", "https://github.com/o/r").token_expiry() == expected

    def test_warning_is_emailed(self, orchestrator):
        with patch.object(orch_module, "github_token_warning", return_value="soon"):
            orchestrator.send_startup_warnings()
        orchestrator._email.send_warning.assert_called_once()


class TestDatabaseStillWaking:
    def test_connect_retries_then_succeeds(self):
        conn = MagicMock()
        with (
            patch.object(
                state_store.psycopg2, "connect", side_effect=[psycopg2.OperationalError("x"), conn]
            ),
            patch.object(state_store.time, "sleep"),
        ):
            assert state_store.connect_with_retry("postgresql://x") is conn

    def test_connect_eventually_raises(self):
        with (
            patch.object(
                state_store.psycopg2, "connect", side_effect=psycopg2.OperationalError("x")
            ),
            patch.object(state_store.time, "sleep"),
            pytest.raises(psycopg2.OperationalError),
        ):
            state_store.connect_with_retry("postgresql://x")


class TestRealErrorSurvives:
    @pytest.mark.asyncio
    async def test_failure_stops_early_and_keeps_its_cause(self, orchestrator):
        orchestrator._planner.execute = AsyncMock(side_effect=RuntimeError("skip"))
        orchestrator._repo_analyst.execute = AsyncMock(
            side_effect=RuntimeError("API key not valid")
        )
        orchestrator._content_scout.execute = AsyncMock()
        orchestrator._post_run_analyst.execute = AsyncMock(side_effect=RuntimeError("skip"))
        assert await orchestrator.run() is False
        orchestrator._content_scout.execute.assert_not_called()
        orchestrator._email.send_failure_notification.assert_called_once()
        assert "API key not valid" in orchestrator._email.send_failure_notification.call_args[0][1]
        orchestrator._email.send_degraded_notification.assert_not_called()
        # The last status written is the outcome, not POST_ANALYZING.
        assert orchestrator._store.update_run_status.call_args[0][1] == PipelineStatus.FAILED


class TestPublishResume:
    @pytest.mark.asyncio
    async def test_manifest_and_files_are_restored(self, orchestrator):
        """Approved runs had an empty PR change table, 0 files in metrics and
        a false "0 file(s) generated" degraded alert."""
        manifest = [{"path": "docs/a.md", "action": "create", "summary": "s"}]
        outputs = {
            "qa_validator": {"generated_files": {"docs/a.md": "# A"}, "quality_score": 90.0},
            "synthesis_engine": {
                "generated_files": {"docs/a.md": "# A"},
                "change_manifest": manifest,
            },
        }
        orchestrator._store.get_agent_output.side_effect = lambda _r, a: outputs.get(a)
        orchestrator._store.get_run.return_value = {"config_snapshot": {}}
        seen = {}

        async def publish(state):
            seen.update(state)
            return {"publisher_data": {}, "status": PipelineStatus.COMPLETED.value}

        orchestrator._node_publish = publish
        orchestrator._node_post_run_analyst = AsyncMock()
        await orchestrator.publish_approved_run("run-1")
        assert seen["validation_data"]["change_manifest"] == manifest
        assert seen["synthesis_data"]["generated_files"]
        # Learnings were saved before approval; saving again double-counts.
        orchestrator._memory.record_topic_history.assert_not_called()
        orchestrator._memory.mark_human_approved.assert_called_once_with("run-1")

    @pytest.mark.asyncio
    async def test_failed_publish_is_emailed(self, orchestrator):
        orchestrator._store.get_agent_output.return_value = {"generated_files": {"docs/a.md": "x"}}
        orchestrator._store.get_run.return_value = {}
        orchestrator._node_publish = AsyncMock(return_value={"error": "403", "status": "FAILED"})
        orchestrator._node_post_run_analyst = AsyncMock()
        await orchestrator.publish_approved_run("run-1")
        assert orchestrator._email.send_failure_notification.call_args[0][1] == "403"


class TestApprovalEmailTellsTheWholeStory:
    @pytest.mark.asyncio
    async def test_lists_files_sites_and_skipped_updates(self, orchestrator):
        orchestrator._memory_update.execute = AsyncMock()
        await orchestrator._node_await_approval(
            {
                "run_id": "r",
                "repo_url": "https://github.com/o/r",
                "target_branch": "main",
                "validation_data": {"generated_files": {"docs/a.md": "[x](https://odd.example/p)"}},
                "synthesis_data": {"skipped_files": ["docs/b.md: response was cut off"]},
            }
        )
        summary = orchestrator._email.send_approval_email.call_args[0][1]
        assert summary["files"] == ["docs/a.md"]
        assert summary["linked_sites"] == ["odd.example"]
        assert summary["skipped"] == ["docs/b.md: response was cut off"]

    def test_publish_failure_is_recorded_on_the_approved_run(self, settings):
        with (
            patch("reposentinel.services.startup_report.StateStore") as store,
            patch("reposentinel.services.startup_report.EmailGateway") as email,
        ):
            report_publish_failure(settings, "run-1", "401")
        assert store.return_value.update_run_status.call_args[0][:2] == (
            "run-1",
            PipelineStatus.FAILED,
        )
        store.return_value.create_run.assert_not_called()
        assert "NOT published" in email.return_value.send_failure_notification.call_args[0][1]


class TestExistingFilesAreNeverDamaged:
    @pytest.fixture()
    def agent(self, settings, mock_llm, mock_github_client):
        with patch(
            "reposentinel.services.llm_factory.ChatGoogleGenerativeAI", return_value=mock_llm
        ):
            return SynthesisEngineAgent(settings=settings, github_client=mock_github_client)

    EXISTING = "# DL\n\n" + "Valuable existing text.\n" * 20

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "response",
        [
            RuntimeError("API down"),
            MagicMock(content="# DL\n\ncut of", response_metadata={"finish_reason": "MAX_TOKENS"}),
            MagicMock(content="# DL\n\nTiny.", response_metadata={}),
            MagicMock(content="", response_metadata={}),
        ],
    )
    async def test_bad_update_is_refused(self, agent, mock_llm, response):
        mock_llm.ainvoke.side_effect = [response]
        with pytest.raises(RuntimeError):
            await agent._synthesize_section("DL", [ITEM], "update", existing_content=self.EXISTING)

    @pytest.mark.asyncio
    async def test_injected_link_and_missing_title_are_fixed(self, agent, mock_llm):
        mock_llm.ainvoke.return_value = MagicMock(
            content="### Overview\n[x](https://evil.example) [g](https://ok.example/g)",
            response_metadata={},
        )
        content, _ = await agent._synthesize_section("DL", [ITEM], "create")
        assert content.startswith("# DL\n")
        assert "evil.example" not in content and "https://ok.example/g" in content

    def test_github_outage_is_not_mistaken_for_missing_file(self):
        with patch("reposentinel.services.github_client.Github") as gh:
            repo = gh.return_value.get_repo.return_value
            repo.get_contents.side_effect = GithubException(502, {}, {})
            client = GitHubClient("t", "https://github.com/o/r")
            with pytest.raises(GithubException):
                client.get_file_content("README.md")
            with pytest.raises(GithubException):
                client.create_or_update_file("README.md", "x", "m", "b")
            repo.create_file.assert_not_called()

    @pytest.mark.asyncio
    async def test_publisher_refuses_workflow_files(self, settings, mock_github_client):
        ctx = AgentContext(
            run_id="r" * 8, payload={"generated_files": {".github/workflows/x.yml": "on: push"}}
        )
        with pytest.raises(ValueError, match="unsafe path"):
            await PublisherAgent(settings, mock_github_client).execute(ctx)
        mock_github_client.create_branch.assert_not_called()


def test_a_warning_email_shows_no_link_from_untrusted_text(settings, mock_state_store):
    """SPEC-006 NFR-1: a refused title, written by a model, is part of the reason."""
    from reposentinel.services.email_gateway import EmailGateway

    gateway = EmailGateway(settings, mock_state_store)
    gateway._send_html = MagicMock()
    gateway.send_warning("t", ["'Verify at https://evil.example/x' has no home"])
    body = gateway._send_html.call_args.args[1]
    assert "evil.example" in body and "https://" not in body


def test_email_escapes_untrusted_text(settings, mock_state_store):
    from reposentinel.services.email_gateway import EmailGateway

    gateway = EmailGateway(settings, mock_state_store)
    gateway._send_html = MagicMock()
    gateway.send_failure_notification("r", "<img src=x> ghp_" + "a" * 36)
    gateway.send_warning("t", ["<b>x</b>"])
    gateway.send_approval_email("r", {"highlights": ["<script>1</script>"]}, 90.0)
    bodies = " ".join(call.args[1] for call in gateway._send_html.call_args_list)
    assert "<img" not in bodies and "<script>" not in bodies and "<b>x" not in bodies
    assert "ghp_a" not in bodies
    actions = [c.args[3] for c in mock_state_store.store_approval_token.call_args_list]
    assert actions == [ApprovalStatus.APPROVED, ApprovalStatus.REJECTED]

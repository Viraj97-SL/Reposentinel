"""Unit tests for QAValidatorAgent."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from reposentinel.agents.qa_validator import QAValidatorAgent
from reposentinel.schemas.core import AgentContext, AgentStatus, QADecision


@pytest.fixture()
def agent(settings, mock_llm):
    with patch("reposentinel.services.llm_factory.ChatGoogleGenerativeAI", return_value=mock_llm):
        a = QAValidatorAgent(settings=settings)
        a._llm = mock_llm
        return a


@pytest.fixture()
def context_with_files(base_context, sample_generated_files, sample_improvement_plan):
    return AgentContext(
        run_id=base_context.run_id,
        repo_url=base_context.repo_url,
        target_branch=base_context.target_branch,
        payload={
            "generated_files": sample_generated_files,
            "content_inventory": [],
            "improvement_plan": sample_improvement_plan,
        },
    )


class TestQAValidatorAgent:
    def test_name(self, agent):
        assert agent.name == "qa_validator"

    def test_get_schema(self, agent):
        from reposentinel.schemas.core import QAValidatorOutput
        assert agent.get_schema() is QAValidatorOutput

    @pytest.mark.asyncio
    async def test_validate_input_valid(self, agent, context_with_files):
        assert await agent.validate_input(context_with_files) is True

    @pytest.mark.asyncio
    async def test_validate_input_no_files(self, agent, base_context):
        assert await agent.validate_input(base_context) is False

    # ------------------------------------------------------------------
    # _build_llm — thinking_budget regression
    # ------------------------------------------------------------------

    def test_build_llm_explicitly_disables_thinking(self, settings):
        """build_chat_llm's default thinking_budget changed from 0 to None
        (dynamic) so gemini-2.5-pro callers get valid behavior. QAValidator
        never updated its call site to match — it silently went back to
        dynamic thinking with a 256-token budget, which is exactly the bug
        that made completeness checks fall back to 50% coverage in the
        first place. thinking_budget=0 must be passed explicitly here.
        """
        with patch("reposentinel.services.llm_factory.ChatGoogleGenerativeAI") as MockLLM:
            QAValidatorAgent(settings=settings)  # __init__ calls _build_llm()
            assert MockLLM.call_args.kwargs["thinking_budget"] == 0
            assert MockLLM.call_args.kwargs["max_output_tokens"] == 256

    # ------------------------------------------------------------------
    # _check_formatting
    # ------------------------------------------------------------------

    def test_formatting_adds_trailing_newline(self, agent):
        content = "# Test\n\nSome content"
        fixed, fixes = agent._check_formatting(content, "test.md")
        assert fixed.endswith("\n")
        assert any("trailing newline" in f for f in fixes)

    def test_formatting_collapses_blank_lines(self, agent):
        content = "# Test\n\n\n\n\nSome content\n"
        fixed, fixes = agent._check_formatting(content, "test.md")
        assert "\n\n\n\n\n" not in fixed
        assert any("blank lines" in f for f in fixes)

    def test_formatting_detects_missing_heading(self, agent):
        content = "Some content without a heading.\n"
        _, fixes = agent._check_formatting(content, "file.md")
        assert any("heading" in f for f in fixes)

    def test_formatting_ok_content(self, agent):
        content = "# Good Content\n\nParagraph one.\n\nParagraph two.\n"
        _, fixes = agent._check_formatting(content, "file.md")
        assert not fixes

    # ------------------------------------------------------------------
    # _check_code_syntax
    # ------------------------------------------------------------------

    def test_code_syntax_valid_block(self, agent):
        content = "```python\nx = 1 + 2\nprint(x)\n```\n"
        ok, detail = agent._check_code_syntax(content, "file.md")
        assert ok
        assert "1 block" in detail

    def test_code_syntax_invalid_block(self, agent):
        content = "```python\ndef broken(\n```\n"
        ok, detail = agent._check_code_syntax(content, "file.md")
        assert not ok
        assert "block 1" in detail

    def test_code_syntax_no_blocks(self, agent):
        content = "# Plain Markdown\n\nNo code here.\n"
        ok, detail = agent._check_code_syntax(content, "file.md")
        assert ok

    def test_code_syntax_valid_py_file(self, agent):
        ok, detail = agent._check_code_syntax("x = 1\nprint(x)\n", "script.py")
        assert ok

    def test_code_syntax_invalid_py_file(self, agent):
        ok, detail = agent._check_code_syntax("def broken(\n", "script.py")
        assert not ok

    # ------------------------------------------------------------------
    # _check_duplication
    # ------------------------------------------------------------------

    def test_duplication_new_file(self, agent):
        ok, detail = agent._check_duplication("new content here", None)
        assert ok
        assert "New file" in detail

    def test_duplication_empty_existing_content(self, agent):
        # Truthy (so it isn't treated as "no existing content") but
        # whitespace-only, so it tokenizes to zero words.
        ok, detail = agent._check_duplication("anything", " ")
        assert ok
        assert "empty" in detail.lower()

    def test_duplication_high_overlap_fails(self, agent):
        existing = "the quick brown fox jumps over the lazy dog"
        new = "the quick brown fox jumps over the lazy dog"
        ok, detail = agent._check_duplication(new, existing)
        assert ok is False
        assert "overlap" in detail.lower()

    def test_duplication_low_overlap_passes(self, agent):
        existing = "the quick brown fox jumps over the lazy dog"
        new = "completely different unrelated content about something else entirely"
        ok, detail = agent._check_duplication(new, existing)
        assert ok is True

    # ------------------------------------------------------------------
    # _check_completeness
    # ------------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_completeness_no_relevant_actions(self, agent):
        ok, detail = await agent._check_completeness("docs/x.md", "content", [])
        assert ok is True
        assert "No specific improvement actions" in detail

    @pytest.mark.asyncio
    async def test_completeness_uses_llm_coverage_estimate(self, agent, mock_llm):
        mock_llm.ainvoke.return_value = MagicMock(content="85")
        plan = [{"target_path": "docs/x.md", "topic": "Deep Learning"}]
        ok, detail = await agent._check_completeness("docs/x.md", "some content", plan)
        assert ok is True
        assert "85%" in detail

    @pytest.mark.asyncio
    async def test_completeness_below_threshold_fails(self, agent, mock_llm):
        mock_llm.ainvoke.return_value = MagicMock(content="40")
        plan = [{"target_path": "docs/x.md", "topic": "Deep Learning"}]
        ok, detail = await agent._check_completeness("docs/x.md", "some content", plan)
        assert ok is False

    @pytest.mark.asyncio
    async def test_completeness_llm_error_skips_check(self, agent, mock_llm):
        mock_llm.ainvoke.side_effect = Exception("API down")
        plan = [{"target_path": "docs/x.md", "topic": "Deep Learning"}]
        ok, detail = await agent._check_completeness("docs/x.md", "some content", plan)
        assert ok is True
        assert "skipped" in detail.lower()

    # ------------------------------------------------------------------
    # _check_links
    # ------------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_check_links_all_ok(self, agent):
        content = "See [example](https://example.com) for more."

        mock_resp = MagicMock()
        mock_resp.status_code = 200

        with patch("httpx.AsyncClient") as mock_cls:
            mock_client = AsyncMock()
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client.head = AsyncMock(return_value=mock_resp)
            mock_cls.return_value = mock_client

            ok, dead = await agent._check_links(content)

        assert ok
        assert dead == []

    @pytest.mark.asyncio
    async def test_check_links_dead_link(self, agent):
        content = "See [broken](https://broken.example.com/404) for more."

        mock_resp = MagicMock()
        mock_resp.status_code = 404

        with patch("httpx.AsyncClient") as mock_cls:
            mock_client = AsyncMock()
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client.head = AsyncMock(return_value=mock_resp)
            mock_cls.return_value = mock_client

            ok, dead = await agent._check_links(content)

        assert not ok
        assert len(dead) == 1

    # ------------------------------------------------------------------
    # _compute_quality_score
    # ------------------------------------------------------------------

    def test_quality_score_all_pass(self, agent):
        from reposentinel.schemas.core import FileValidationResult, ValidationCheck
        results = [
            FileValidationResult(
                file_path="f.md",
                checks=[
                    ValidationCheck(check_name="formatting", passed=True, severity="info"),
                    ValidationCheck(check_name="link_validity", passed=True, severity="info"),
                    ValidationCheck(check_name="code_syntax", passed=True, severity="info"),
                    ValidationCheck(check_name="duplication", passed=True, severity="info"),
                    ValidationCheck(check_name="completeness", passed=True, severity="info"),
                ],
                passed=True,
            )
        ]
        score = agent._compute_quality_score(results)
        assert score == 100.0

    def test_quality_score_all_fail(self, agent):
        from reposentinel.schemas.core import FileValidationResult, ValidationCheck
        results = [
            FileValidationResult(
                file_path="f.md",
                checks=[
                    ValidationCheck(check_name="formatting", passed=False, severity="warning"),
                    ValidationCheck(check_name="link_validity", passed=False, severity="error"),
                    ValidationCheck(check_name="code_syntax", passed=False, severity="error"),
                    ValidationCheck(check_name="duplication", passed=False, severity="warning"),
                    ValidationCheck(check_name="completeness", passed=False, severity="warning"),
                ],
                passed=False,
            )
        ]
        score = agent._compute_quality_score(results)
        assert score == 0.0

    def test_quality_score_empty(self, agent):
        assert agent._compute_quality_score([]) == 0.0

    # ------------------------------------------------------------------
    # execute — integration
    # ------------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_execute_pass_decision(self, agent, context_with_files, mock_llm):
        mock_llm.ainvoke.return_value = MagicMock(content="90")

        with (
            patch.object(agent, "_check_links", AsyncMock(return_value=(True, []))),
            patch.object(agent, "_check_completeness", AsyncMock(return_value=(True, "Coverage 90%"))),
        ):
            output = await agent.execute(context_with_files)

        assert output.status == AgentStatus.SUCCESS
        data = output.data
        assert "quality_score" in data
        assert "decision" in data
        assert data["quality_score"] >= 0

    @pytest.mark.asyncio
    async def test_execute_fail_decision_below_threshold(self, settings, mock_llm):
        """Force a FAIL by setting a very high threshold."""
        settings.quality_threshold = 100  # impossible to pass
        with patch("reposentinel.services.llm_factory.ChatGoogleGenerativeAI", return_value=mock_llm):
            agent = QAValidatorAgent(settings=settings)
            agent._llm = mock_llm

        ctx = AgentContext(
            run_id="test",
            repo_url="https://github.com/x/y",
            target_branch="main",
            payload={
                "generated_files": {"f.md": "no heading, broken"},
                "content_inventory": [],
                "improvement_plan": [],
            },
        )
        with (
            patch.object(agent, "_check_links", AsyncMock(return_value=(False, ["https://dead.com (404)"]))),
            patch.object(agent, "_check_completeness", AsyncMock(return_value=(False, "Coverage 10%"))),
        ):
            output = await agent.execute(ctx)

        assert output.data["decision"] == QADecision.FAIL.value

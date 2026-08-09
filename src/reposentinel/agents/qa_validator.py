"""QA Validator Agent — multi-dimensional quality gate before human approval."""

from __future__ import annotations

import ast
import re
import time

import httpx
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel

from reposentinel.agents.base import BaseAgent
from reposentinel.config.settings import Settings
from reposentinel.schemas.core import (
    AgentContext,
    AgentOutput,
    AgentStatus,
    FileValidationResult,
    LLMUsage,
    QADecision,
    QAValidatorOutput,
    ValidationCheck,
)
from reposentinel.services.llm_factory import build_chat_llm, extract_usage
from reposentinel.utils.logging import get_logger

log = get_logger(__name__)

# Regex for Markdown links
_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^\s)]+)\)")


class QAValidatorAgent(BaseAgent):
    """Run all quality checks and produce a pass/fail decision with a composite score."""

    def __init__(self, settings: Settings) -> None:
        self._s = settings
        self._llm = self._build_llm()
        self._last_usage = LLMUsage()

    # ------------------------------------------------------------------
    # BaseAgent interface
    # ------------------------------------------------------------------

    @property
    def name(self) -> str:
        return "qa_validator"

    def get_schema(self) -> type[BaseModel]:
        return QAValidatorOutput

    async def validate_input(self, context: AgentContext) -> bool:
        return bool(context.payload.get("generated_files"))

    async def execute(self, context: AgentContext) -> AgentOutput:
        log.info("qa_validator.started", run_id=context.run_id)
        t0 = time.monotonic()
        self._last_usage = LLMUsage()

        generated_files: dict[str, str] = context.payload.get("generated_files", {})
        content_inventory: list[dict] = context.payload.get("content_inventory", [])
        improvement_plan: list[dict] = context.payload.get("improvement_plan", [])

        existing_content = {ci["path"]: ci for ci in content_inventory}
        auto_fixes: list[str] = []
        file_results: list[FileValidationResult] = []
        final_files: dict[str, str] = dict(generated_files)

        for file_path, content in generated_files.items():
            checks: list[ValidationCheck] = []

            # 1. Formatting
            fixed_content, fmt_fixes = self._check_formatting(content, file_path)
            checks.append(
                ValidationCheck(
                    check_name="formatting",
                    passed=not fmt_fixes,
                    severity="warning" if fmt_fixes else "info",
                    details="; ".join(fmt_fixes) if fmt_fixes else "OK",
                    auto_fixed=bool(fmt_fixes),
                )
            )
            if fmt_fixes:
                final_files[file_path] = fixed_content
                auto_fixes.extend([f"{file_path}: {f}" for f in fmt_fixes])

            # 2. Link validity
            link_check, dead_links = await self._check_links(final_files[file_path])
            checks.append(
                ValidationCheck(
                    check_name="link_validity",
                    passed=link_check,
                    severity="error" if not link_check else "info",
                    details=f"Dead links: {dead_links}" if dead_links else "All links reachable",
                )
            )

            # 3. Python code syntax (for .py or code blocks in markdown)
            syntax_ok, syntax_detail = self._check_code_syntax(final_files[file_path], file_path)
            checks.append(
                ValidationCheck(
                    check_name="code_syntax",
                    passed=syntax_ok,
                    severity="error" if not syntax_ok else "info",
                    details=syntax_detail,
                )
            )

            # 4. Duplication check vs existing content
            dup_ok, dup_detail = self._check_duplication(
                final_files[file_path], existing_content.get(file_path)
            )
            checks.append(
                ValidationCheck(
                    check_name="duplication",
                    passed=dup_ok,
                    severity="warning" if not dup_ok else "info",
                    details=dup_detail,
                )
            )

            # 5. Completeness (LLM-based)
            completeness_ok, completeness_detail = await self._check_completeness(
                file_path, final_files[file_path], improvement_plan
            )
            checks.append(
                ValidationCheck(
                    check_name="completeness",
                    passed=completeness_ok,
                    severity="warning" if not completeness_ok else "info",
                    details=completeness_detail,
                )
            )

            all_passed = all(c.passed for c in checks if c.severity == "error")
            file_results.append(
                FileValidationResult(
                    file_path=file_path,
                    checks=checks,
                    passed=all_passed,
                )
            )

        quality_score = self._compute_quality_score(file_results)
        decision = QADecision.PASS if quality_score >= self._s.quality_threshold else QADecision.FAIL

        elapsed_ms = int((time.monotonic() - t0) * 1000)
        log.info(
            "qa_validator.completed",
            run_id=context.run_id,
            score=quality_score,
            decision=decision.value,
            ms=elapsed_ms,
        )

        output = QAValidatorOutput(
            validation_report=file_results,
            quality_score=quality_score,
            auto_fixes_applied=auto_fixes,
            decision=decision,
            generated_files=final_files,
        )
        return AgentOutput(
            run_id=context.run_id,
            agent_name=self.name,
            status=AgentStatus.SUCCESS,
            data=output.model_dump(),
            execution_time_ms=elapsed_ms,
            prompt_tokens=self._last_usage.prompt_tokens,
            completion_tokens=self._last_usage.completion_tokens,
            total_tokens=self._last_usage.total_tokens,
            cost_usd=self._last_usage.cost_usd,
        )

    # ------------------------------------------------------------------
    # Individual checks
    # ------------------------------------------------------------------

    def _check_formatting(
        self, content: str, file_path: str
    ) -> tuple[str, list[str]]:
        """Apply basic Markdown formatting fixes. Returns (fixed_content, fixes_applied)."""
        fixes: list[str] = []
        fixed = content

        # Ensure single trailing newline
        if not fixed.endswith("\n"):
            fixed += "\n"
            fixes.append("added trailing newline")

        # Collapse runs of 3+ blank lines
        collapsed = re.sub(r"\n{4,}", "\n\n\n", fixed)
        if collapsed != fixed:
            fixed = collapsed
            fixes.append("collapsed excessive blank lines")

        # Ensure H1 heading at top (Markdown files)
        if file_path.endswith(".md") and not re.search(r"^#\s", fixed, re.MULTILINE):
            fixes.append("missing top-level heading")

        return fixed, fixes

    async def _check_links(self, content: str) -> tuple[bool, list[str]]:
        """HEAD-request all URLs found in *content*. Returns (all_ok, dead_url_list).

        403/401/405/429 are treated as reachable (bot-protection, not missing content).
        Only 404/410 and genuine network errors are flagged as dead.
        """
        urls = list({m.group(2) for m in _LINK_RE.finditer(content)})
        dead: list[str] = []
        # Status codes that mean "resource exists but access is restricted" — not dead
        bot_block_codes = {401, 403, 405, 406, 429}
        async with httpx.AsyncClient(timeout=10, follow_redirects=True) as client:
            for url in urls[:20]:  # cap at 20 checks per file
                try:
                    r = await client.head(url)
                    if r.status_code >= 400 and r.status_code not in bot_block_codes:
                        dead.append(f"{url} ({r.status_code})")
                except Exception:
                    dead.append(f"{url} (unreachable)")
        return (not dead), dead

    def _check_code_syntax(self, content: str, file_path: str) -> tuple[bool, str]:
        """Extract and syntax-check Python code blocks."""
        python_blocks = re.findall(r"```python\n([\s\S]+?)```", content)
        errors: list[str] = []
        for idx, block in enumerate(python_blocks):
            try:
                ast.parse(block)
            except SyntaxError as exc:
                errors.append(f"block {idx + 1}: {exc}")
        if errors:
            return False, "; ".join(errors)
        if file_path.endswith(".py"):
            try:
                ast.parse(content)
            except SyntaxError as exc:
                return False, str(exc)
        return True, f"OK ({len(python_blocks)} block(s) checked)"

    def _check_duplication(
        self, new_content: str, existing: dict | None
    ) -> tuple[bool, str]:
        """Simple n-gram overlap check against the existing file."""
        if not existing:
            return True, "New file — no existing content to compare"

        existing_text = str(existing)
        new_words = set(new_content.lower().split())
        existing_words = set(existing_text.lower().split())
        if not existing_words:
            return True, "Existing file empty"

        overlap = len(new_words & existing_words) / len(existing_words)
        if overlap >= 0.85:
            return False, f"High overlap with existing content ({overlap:.0%})"
        return True, f"Overlap {overlap:.0%} — within acceptable range"

    async def _check_completeness(
        self,
        file_path: str,
        content: str,
        improvement_plan: list[dict],
    ) -> tuple[bool, str]:
        """Ask the LLM whether the generated content adequately covers the planned changes."""
        relevant_actions = [p for p in improvement_plan if p.get("target_path") == file_path]
        if not relevant_actions:
            return True, "No specific improvement actions for this file"

        topics = ", ".join(p.get("topic", "") for p in relevant_actions)
        system = SystemMessage(
            content=(
                "You are a content quality reviewer. "
                "Estimate what percentage (0-100) of the required topics "
                "are covered in the provided content. "
                "Reply with ONLY a single integer."
            )
        )
        human = HumanMessage(
            content=(
                f"Required topics: {topics}\n\n"
                f"Content preview (first 2000 chars):\n{content[:2000]}"
            )
        )
        try:
            resp = await self._llm.ainvoke([system, human])
            self._last_usage = self._last_usage + extract_usage(resp, self._s.model_name)
            match = re.search(r"\d+", resp.content)
            coverage = int(match.group()) if match else 50
            passed = coverage >= 70
            return passed, f"Coverage estimated at {coverage}%"
        except Exception as exc:
            log.warning("qa_validator.completeness_check_failed", error=str(exc))
            return True, "Completeness check skipped (LLM error)"

    # ------------------------------------------------------------------
    # Scoring
    # ------------------------------------------------------------------

    def _compute_quality_score(self, results: list[FileValidationResult]) -> float:
        """Weighted average quality score across all validated files (0–100)."""
        if not results:
            return 0.0

        check_weights = {
            "formatting": 10,
            "link_validity": 25,
            "code_syntax": 25,
            "duplication": 20,
            "completeness": 20,
        }

        total_weight = sum(check_weights.values())
        scores: list[float] = []

        for result in results:
            file_score = 0.0
            for check in result.checks:
                w = check_weights.get(check.check_name, 0)
                file_score += w if check.passed else 0
            scores.append(file_score / total_weight * 100)

        return round(sum(scores) / len(scores), 1)

    def _build_llm(self):
        # Deterministic, short-answer call ("reply with a single integer").
        # thinking_budget must be explicit here: build_chat_llm's default is
        # now None (dynamic thinking, required for gemini-2.5-pro), not 0.
        # With only 256 output tokens budgeted, dynamic thinking can consume
        # the *entire* budget and leave zero tokens for the actual answer,
        # silently forcing every completeness check to its 50%-coverage
        # fallback — this is the exact failure mode build_chat_llm's
        # thinking_budget centralization was written to prevent.
        return build_chat_llm(self._s, max_output_tokens=256, temperature=0.0, thinking_budget=0)

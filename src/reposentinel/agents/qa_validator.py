"""QA Validator Agent — multi-dimensional quality gate before human approval."""

from __future__ import annotations

import ast
import asyncio
import re
import time
from typing import Any
from urllib.parse import urljoin

import httpx
from langchain_core.language_models import BaseChatModel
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
from reposentinel.utils.llm_output import response_text
from reposentinel.utils.logging import get_logger
from reposentinel.utils.url_guard import is_public_url

log = get_logger(__name__)

# Regex for Markdown links
_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://(?:[^\s()]|\([^\s()]*\))+)\)")

_MAX_LINKS_PER_FILE = 40
_MAX_REDIRECTS = 5
_LINK_CONCURRENCY = 8
_REDIRECT_CODES = {301, 302, 303, 307, 308}
# "Exists, but access is restricted" (bot protection) -- not dead.
_BOT_BLOCK_CODES = {401, 403, 405, 406, 418, 429, 999}
_GONE_RE = re.compile(r"^(\S+) \((?:404|410)\)$")
_COMPLETENESS_PREVIEW_CHARS = 20_000
_PASSING_COVERAGE = 70


class QAValidatorAgent(BaseAgent):
    """Run all quality checks and produce a pass/fail decision with a composite score."""

    def __init__(self, settings: Settings) -> None:
        self._s = settings
        self._llm = self._build_llm()
        self._last_usage = LLMUsage()
        self._llm_failures = 0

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
        self._llm_failures = 0

        generated_files: dict[str, str] = context.payload.get("generated_files", {})
        content_inventory: list[dict[str, Any]] = context.payload.get("content_inventory", [])
        improvement_plan: list[dict[str, Any]] = context.payload.get("improvement_plan", [])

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
            gone = [m.group(1) for d in dead_links if (m := _GONE_RE.match(d))]
            if gone:
                # Keep the text, drop the link: dead links fail the target
                # repo's own link-check CI after merge.
                final_files[file_path] = self._unlink(final_files[file_path], gone)
                auto_fixes.append(f"{file_path}: removed {len(gone)} dead link(s)")
                link_check = len(gone) == len(dead_links)
            checks.append(
                ValidationCheck(
                    check_name="link_validity",
                    passed=link_check,
                    severity="error" if not link_check else "info",
                    details=f"Dead links: {dead_links}" if dead_links else "All links reachable",
                    auto_fixed=bool(gone),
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
                    passed=bool(completeness_ok),
                    severity="warning" if not completeness_ok else "info",
                    details=completeness_detail,
                    skipped=completeness_ok is None,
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
        decision = (
            QADecision.PASS if quality_score >= self._s.quality_threshold else QADecision.FAIL
        )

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
            llm_parse_failures=self._llm_failures,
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

    def _check_formatting(self, content: str, file_path: str) -> tuple[str, list[str]]:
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
        """Check the URLs found in *content*. Returns (all_ok, dead_url_list).

        Bot-protection statuses count as reachable; 4xx/5xx, network errors
        and non-public addresses do not.
        """
        urls = sorted({m.group(2) for m in _LINK_RE.finditer(content)})[:_MAX_LINKS_PER_FILE]
        semaphore = asyncio.Semaphore(_LINK_CONCURRENCY)
        async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:

            async def check(url: str) -> str | None:
                async with semaphore:
                    problem = await self._link_problem(client, url)
                return f"{url} ({problem})" if problem else None

            results = await asyncio.gather(*(check(u) for u in urls))
        dead = [r for r in results if r]
        return (not dead), dead

    async def _link_problem(self, client: httpx.AsyncClient, url: str) -> str | None:
        """Follow redirects by hand so that every hop passes the SSRF guard."""
        current = url
        for _ in range(_MAX_REDIRECTS + 1):
            if not await is_public_url(current):
                return "unresolvable or non-public address"
            try:
                response = await client.head(current)
                if response.status_code in _REDIRECT_CODES and response.headers.get("location"):
                    current = urljoin(current, response.headers["location"])
                    continue
                status = response.status_code
                if status >= 400 and status not in _BOT_BLOCK_CODES:
                    # Some servers mishandle HEAD; ask properly before judging.
                    status = await self._get_status(client, current)
            except Exception:
                return "unreachable"
            if status >= 400 and status not in _BOT_BLOCK_CODES:
                return str(status)
            return None
        return "too many redirects"

    @staticmethod
    async def _get_status(client: httpx.AsyncClient, url: str) -> int:
        async with client.stream("GET", url) as response:  # the body is never read
            return response.status_code

    @staticmethod
    def _unlink(content: str, urls: list[str]) -> str:
        return _LINK_RE.sub(lambda m: m.group(1) if m.group(2) in urls else m.group(0), content)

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
        self, new_content: str, existing: dict[str, Any] | None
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
        improvement_plan: list[dict[str, Any]],
    ) -> tuple[bool | None, str]:
        """Ask the LLM whether the content covers the planned changes.

        Returns ``None`` when no verdict was obtained. That used to count as a
        pass, which hid that this check had never once run successfully.
        """
        relevant_actions = [p for p in improvement_plan if p.get("target_path") == file_path]
        if not relevant_actions:
            return True, "No specific improvement actions for this file"

        topics = ", ".join(
            ": ".join(filter(None, (p.get("topic", ""), p.get("subtopic"))))
            for p in relevant_actions
        )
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
                f"Required topics: {topics}\n\nContent:\n{content[:_COMPLETENESS_PREVIEW_CHARS]}"
            )
        )
        try:
            resp = await self._llm.ainvoke([system, human])
            self._last_usage = self._last_usage + extract_usage(resp, self._s.model_name)
            match = re.search(r"\d+", response_text(resp))
            if match is None:
                raise ValueError("no number in response")
            coverage = min(100, int(match.group()))
            return coverage >= _PASSING_COVERAGE, f"Coverage estimated at {coverage}%"
        except Exception as exc:
            self._llm_failures += 1
            log.warning("qa_validator.completeness_check_failed", error=str(exc))
            return None, "Completeness check skipped (LLM error)"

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

        scores: list[float] = []

        for result in results:
            evaluated = [c for c in result.checks if not c.skipped]
            total = sum(check_weights.get(c.check_name, 0) for c in evaluated)
            earned = sum(check_weights.get(c.check_name, 0) for c in evaluated if c.passed)
            scores.append(earned / total * 100 if total else 0.0)

        return round(sum(scores) / len(scores), 1)

    def _build_llm(self) -> BaseChatModel:
        # Short answer ("reply with a single integer"); see llm_factory for why
        # the thinking headroom is not this agent's concern.
        return build_chat_llm(self._s, max_output_tokens=256, temperature=0.0)

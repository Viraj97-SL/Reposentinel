"""Synthesis Engine Agent — transforms discovered content into repo-ready materials."""

from __future__ import annotations

import asyncio
import time
from collections import defaultdict

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel

from reposentinel.agents.base import BaseAgent
from reposentinel.config.settings import Settings
from reposentinel.schemas.core import (
    AgentContext,
    AgentOutput,
    AgentStatus,
    ChangeManifestEntry,
    Citation,
    DiscoveredItem,
    LLMUsage,
    SynthesisEngineOutput,
)
from reposentinel.services.github_client import GitHubClient
from reposentinel.services.llm_factory import build_chat_llm, extract_usage
from reposentinel.utils.logging import get_logger

log = get_logger(__name__)

_CREATE_SYSTEM = (
    "You are a technical writer for a data science learning repository. "
    "Write clear, concise educational content in GitHub-flavoured Markdown. "
    "Include: an Overview paragraph, a curated Resources list, "
    "and a short Projects/Exercises section. "
    "Do NOT fabricate URLs. Use only the URLs provided. "
    "Keep the tone practical and beginner-friendly."
)

_UPDATE_SYSTEM = (
    "You are updating an existing learning resource in a data science repository. "
    "Merge the new information into the existing content. "
    "Preserve sections that are still accurate and well-written. "
    "Improve or replace stale sections. "
    "Add new resources to the Resources list without duplicating existing entries. "
    "Keep the existing heading structure unless there is a strong reason to change it. "
    "Do NOT truncate existing content. "
    "Output the complete updated Markdown file."
)


class SynthesisEngineAgent(BaseAgent):
    """Aggregate discovered resources into structured, repo-ready Markdown files."""

    def __init__(
        self,
        settings: Settings,
        github_client: GitHubClient | None = None,
        memory_store=None,
    ) -> None:
        self._s = settings
        self._gh = github_client
        self._memory = memory_store
        self._llm = self._build_llm()
        self._high_token_llm = self._build_high_token_llm()
        # Accumulated across every concurrently-gathered _synthesize_one
        # task. Safe under asyncio's cooperative scheduling: the
        # read-modify-write in _synthesize_section happens synchronously
        # right after its own `await ainvoke(...)`, with no further await
        # in between, so no other task's turn can interleave mid-update.
        self._last_usage = LLMUsage()

    # ------------------------------------------------------------------
    # BaseAgent interface
    # ------------------------------------------------------------------

    @property
    def name(self) -> str:
        return "synthesis_engine"

    def get_schema(self) -> type[BaseModel]:
        return SynthesisEngineOutput

    async def validate_input(self, context: AgentContext) -> bool:
        return bool(context.payload.get("discovered_content"))

    async def execute(self, context: AgentContext) -> AgentOutput:
        log.info("synthesis_engine.started", run_id=context.run_id)
        t0 = time.monotonic()
        self._last_usage = LLMUsage()

        discovered: list[dict] = context.payload.get("discovered_content", [])
        inventory: list[dict] = context.payload.get("content_inventory", [])
        improvement_plan: list[dict] = context.payload.get("improvement_plan", [])

        items = [DiscoveredItem(**d) for d in discovered]
        existing_paths = {ci["path"] for ci in inventory}

        path_to_topic = {p["target_path"]: p["topic"] for p in improvement_plan}
        grouped: dict[str, list[DiscoveredItem]] = defaultdict(list)
        for item in items:
            for action in improvement_plan:
                if action["topic"].lower() in item.gap_topic.lower():
                    grouped[action["target_path"]].append(item)
                    break

        # Build synthesis tasks and run them all in parallel
        async def _synthesize_one(
            target_path: str, resources: list[DiscoveredItem]
        ) -> tuple[str, str, list[Citation], ChangeManifestEntry] | None:
            if not resources:
                return None
            topic = path_to_topic.get(target_path, target_path)
            action = "update" if target_path in existing_paths else "create"

            # For updates, read the actual existing file content for in-place merging
            existing_content: str | None = None
            if action == "update" and self._gh is not None:
                existing_content = self._gh.get_file_content(
                    target_path, context.target_branch
                )

            content, citations = await self._synthesize_section(
                topic, resources, action, existing_content=existing_content
            )
            entry = ChangeManifestEntry(
                path=target_path,
                action=action,
                summary=f"{action.title()}d '{topic}' section with {len(resources)} resources",
                rationale=f"Gap identified; {len(resources)} high-quality sources found",
            )
            log.info("synthesis_engine.file_ready", path=target_path, action=action)
            return target_path, content, citations, entry

        tasks = [
            _synthesize_one(target_path, resources)
            for target_path, resources in grouped.items()
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        generated_files: dict[str, str] = {}
        change_manifest: list[ChangeManifestEntry] = []
        all_citations: list[Citation] = []

        for result in results:
            # BaseException, not Exception: asyncio.CancelledError inherits
            # from BaseException directly, so an Exception-only check lets a
            # cancelled sub-task fall through to the tuple-unpack below and
            # crash instead of being logged and skipped like any other
            # per-task failure.
            if isinstance(result, BaseException):
                log.error("synthesis_engine.task_failed", error=str(result))
                continue
            if result is None:
                continue
            target_path, content, citations, entry = result
            generated_files[target_path] = content
            all_citations.extend(citations)
            change_manifest.append(entry)

        elapsed_ms = int((time.monotonic() - t0) * 1000)
        log.info(
            "synthesis_engine.completed",
            run_id=context.run_id,
            files=len(generated_files),
            ms=elapsed_ms,
        )

        output = SynthesisEngineOutput(
            generated_files=generated_files,
            change_manifest=change_manifest,
            citations=all_citations,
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
    # Synthesis
    # ------------------------------------------------------------------

    async def _synthesize_section(
        self,
        topic: str,
        resources: list[DiscoveredItem],
        action: str,
        existing_content: str | None = None,
    ) -> tuple[str, list[Citation]]:
        resource_block = "\n".join(
            f"- [{r.title}]({r.url}) ({r.source}) — {r.summary[:200]}"
            for r in resources
        )

        if existing_content:
            system = SystemMessage(content=_UPDATE_SYSTEM)
            human = HumanMessage(
                content=(
                    f"Topic: {topic}\n\n"
                    f"EXISTING CONTENT:\n{existing_content}\n\n"
                    f"NEW RESOURCES TO INTEGRATE:\n{resource_block}\n\n"
                    "Output the complete updated Markdown file."
                )
            )
        else:
            system = SystemMessage(content=_CREATE_SYSTEM)
            human = HumanMessage(
                content=(
                    f"Topic: {topic}\n\n"
                    f"Available resources:\n{resource_block}\n\n"
                    f"Action: {action} this section in the repository README. "
                    "Generate complete Markdown content."
                )
            )

        try:
            llm = self._high_token_llm if existing_content else self._llm
            resp = await llm.ainvoke([system, human])
            self._last_usage = self._last_usage + extract_usage(resp, self._s.model_name)
            content = resp.content
        except Exception as exc:
            log.error("synthesis_engine.llm_failed", topic=topic, error=str(exc))
            content = self._fallback_content(topic, resources)

        citations = [
            Citation(title=r.title, url=r.url, source=r.source) for r in resources if r.url
        ]
        return content, citations

    def _fallback_content(self, topic: str, resources: list[DiscoveredItem]) -> str:
        resources_md = "\n".join(
            f"- [{r.title}]({r.url}) — {r.summary[:200]}" for r in resources
        )
        return (
            f"# {topic}\n\n"
            "## Learning Resources\n\n"
            f"{resources_md}\n\n"
            "_Content auto-generated by RepoSentinel._\n"
        )

    def _build_llm(self):
        return build_chat_llm(self._s)

    def _build_high_token_llm(self):
        """Larger token budget for merge/update prompts that need to emit the full file."""
        return build_chat_llm(self._s, max_output_tokens=self._s.synthesis_max_tokens)

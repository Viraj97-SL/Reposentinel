"""Repo Analyst Agent — inspects the target repo and produces a gap analysis."""

from __future__ import annotations

import time
from pathlib import PurePosixPath
from typing import Any, Dict, List, Optional, Type

import yaml
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_openai import ChatOpenAI
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel

from reposentinel.agents.base import BaseAgent
from reposentinel.config.settings import Settings
from reposentinel.schemas.core import (
    AgentContext,
    AgentOutput,
    AgentStatus,
    ContentItem,
    FreshnessEntry,
    GapItem,
    ImprovementAction,
    Priority,
    RepoAnalystOutput,
)
from reposentinel.services.github_client import GitHubClient
from reposentinel.utils.logging import get_logger

log = get_logger(__name__)

_TAXONOMY_PATH = (
    __file__
    .__class__
    .__module__  # trick to locate package root at runtime
    and None  # evaluated away; actual path resolved below
)

import importlib.resources as _res
import pathlib as _pl

_PKG_DIR = _pl.Path(__file__).parent.parent  # src/reposentinel/


class RepoAnalystAgent(BaseAgent):
    """Deep-inspect the repository; emit a prioritised improvement plan."""

    def __init__(self, github_client: GitHubClient, settings: Settings) -> None:
        self._gh = github_client
        self._s = settings
        self._llm = self._build_llm()
        self._taxonomy = self._load_taxonomy()

    # ------------------------------------------------------------------
    # BaseAgent interface
    # ------------------------------------------------------------------

    @property
    def name(self) -> str:
        return "repo_analyst"

    def get_schema(self) -> Type[BaseModel]:
        return RepoAnalystOutput

    async def validate_input(self, context: AgentContext) -> bool:
        return bool(context.repo_url and context.target_branch)

    async def execute(self, context: AgentContext) -> AgentOutput:
        log.info("repo_analyst.started", run_id=context.run_id)
        t0 = time.monotonic()

        tree = self._gh.get_repo_tree(context.target_branch)
        head_sha = self._gh.get_latest_commit_sha(context.target_branch)

        inventory = self._build_inventory(tree, context.target_branch)
        freshness = self._score_freshness(inventory, context.target_branch)
        gap_analysis = await self._identify_gaps(inventory)
        improvement_plan = self._generate_improvement_plan(gap_analysis)

        elapsed_ms = int((time.monotonic() - t0) * 1000)
        log.info(
            "repo_analyst.completed",
            run_id=context.run_id,
            gaps=len(gap_analysis),
            actions=len(improvement_plan),
            ms=elapsed_ms,
        )

        output = RepoAnalystOutput(
            content_inventory=inventory,
            gap_analysis=gap_analysis,
            improvement_plan=improvement_plan,
            freshness_report=freshness,
        )
        return AgentOutput(
            run_id=context.run_id,
            agent_name=self.name,
            status=AgentStatus.SUCCESS,
            data=output.model_dump(),
            execution_time_ms=elapsed_ms,
        )

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _build_llm(self):
        if self._s.provider == "gemini":
            return ChatGoogleGenerativeAI(
                model=self._s.model_name,
                temperature=self._s.temperature,
                max_output_tokens=self._s.max_tokens_per_call,
                google_api_key=self._s.gemini_api_key or None,
            )
        return ChatOpenAI(
            model=self._s.model_name,
            temperature=self._s.temperature,
            max_tokens=self._s.max_tokens_per_call,
        )

    def _load_taxonomy(self) -> List[Dict[str, Any]]:
        taxonomy_path = _PKG_DIR / "config" / "taxonomy.yaml"
        if not taxonomy_path.exists():
            log.warning("repo_analyst.taxonomy_missing")
            return []
        with taxonomy_path.open() as fh:
            data = yaml.safe_load(fh)
        return data.get("topics", [])

    def _build_inventory(self, tree: List[Dict], branch: str) -> List[ContentItem]:
        """Convert the raw repo tree into structured ContentItem records."""
        items: List[ContentItem] = []
        for node in tree:
            if node["type"] != "blob":
                continue
            path = node["path"]
            suffix = PurePosixPath(path).suffix.lower()
            file_type = {
                ".md": "markdown",
                ".ipynb": "notebook",
                ".py": "python",
                ".yaml": "yaml",
                ".yml": "yaml",
                ".txt": "text",
            }.get(suffix, "other")

            word_count = 0
            if file_type in ("markdown", "text") and (node.get("size") or 0) < 200_000:
                raw = self._gh.get_file_content(path, branch)
                word_count = len(raw.split()) if raw else 0

            topics = self._infer_topics(path)
            items.append(
                ContentItem(
                    path=path,
                    file_type=file_type,
                    word_count=word_count,
                    topics=topics,
                )
            )
        return items

    def _infer_topics(self, path: str) -> List[str]:
        """Heuristically map a file path to taxonomy topics."""
        lowered = path.lower()
        matched: List[str] = []
        for topic in self._taxonomy:
            name_slug = topic["name"].lower().replace(" ", "_").replace("&", "and")
            if any(kw in lowered for kw in name_slug.split("_")):
                matched.append(topic["name"])
        return matched

    def _score_freshness(
        self, inventory: List[ContentItem], branch: str
    ) -> List[FreshnessEntry]:
        """Score each file's freshness (1.0 = updated today, 0.0 = never / very old)."""
        from datetime import datetime, timezone

        entries: List[FreshnessEntry] = []
        for item in inventory:
            last_mod_str = self._gh.get_file_last_modified(item.path, branch)
            days: Optional[int] = None
            score = 0.5  # default for unknown

            if last_mod_str:
                try:
                    last_mod = datetime.fromisoformat(last_mod_str.replace("Z", "+00:00"))
                    delta = datetime.now(timezone.utc) - last_mod
                    days = delta.days
                    # Freshness decays over 365 days
                    score = max(0.0, 1.0 - days / 365)
                except ValueError:
                    pass

            entries.append(
                FreshnessEntry(
                    path=item.path,
                    days_since_update=days,
                    freshness_score=round(score, 3),
                )
            )
        return entries

    async def _identify_gaps(self, inventory: List[ContentItem]) -> List[GapItem]:
        """Compare existing topics against the taxonomy using the LLM."""
        covered_topics = set()
        for item in inventory:
            covered_topics.update(item.topics)

        taxonomy_str = yaml.dump(
            [{"name": t["name"], "subtopics": t["subtopics"]} for t in self._taxonomy],
            default_flow_style=False,
        )
        covered_str = "\n".join(f"- {t}" for t in sorted(covered_topics)) or "None detected"

        system = SystemMessage(
            content=(
                "You are a curriculum analyst for a data science learning repository. "
                "Identify gaps between what's covered and the target taxonomy. "
                "Respond with a JSON array of gap objects, each with: "
                "topic, subtopic (optional), priority (P0-P3), reason, suggested_actions (list). "
                "P0 = critical missing; P3 = nice to have. Return ONLY valid JSON."
            )
        )
        human = HumanMessage(
            content=(
                f"Target taxonomy:\n{taxonomy_str}\n\n"
                f"Currently covered topics:\n{covered_str}\n\n"
                "What is missing or under-represented?"
            )
        )

        try:
            response = await self._llm.ainvoke([system, human])
            import json, re

            raw = response.content
            # Extract JSON array from response
            match = re.search(r"\[[\s\S]*\]", raw)
            if not match:
                log.warning("repo_analyst.gap_parse_failed")
                return []
            gaps_raw = json.loads(match.group())
            return [
                GapItem(
                    topic=g.get("topic", "Unknown"),
                    subtopic=g.get("subtopic"),
                    priority=Priority(g.get("priority", "P2")),
                    reason=g.get("reason", ""),
                    suggested_actions=g.get("suggested_actions", []),
                )
                for g in gaps_raw
            ]
        except Exception as exc:
            log.error("repo_analyst.gap_analysis_failed", error=str(exc))
            return []

    def _generate_improvement_plan(
        self, gap_analysis: List[GapItem]
    ) -> List[ImprovementAction]:
        """Convert gap items into ordered improvement actions."""
        priority_order = {Priority.P0: 0, Priority.P1: 1, Priority.P2: 2, Priority.P3: 3}
        sorted_gaps = sorted(gap_analysis, key=lambda g: priority_order.get(g.priority, 99))

        actions: List[ImprovementAction] = []
        for gap in sorted_gaps:
            for action_text in gap.suggested_actions or ["add_topic"]:
                action_type = "add_topic"
                if "update" in action_text.lower():
                    action_type = "update_content"
                elif "project" in action_text.lower():
                    action_type = "add_project"

                slug = gap.topic.lower().replace(" ", "_").replace("&", "and").replace("/", "_")
                subtopic_slug = ""
                if gap.subtopic:
                    subtopic_slug = "/" + gap.subtopic.lower().replace(" ", "_")
                target_path = f"docs/{slug}{subtopic_slug}/README.md"

                effort = "medium"
                if gap.priority == Priority.P0:
                    effort = "high"
                elif gap.priority == Priority.P3:
                    effort = "low"

                actions.append(
                    ImprovementAction(
                        action=action_type,
                        target_path=target_path,
                        topic=gap.topic,
                        priority=gap.priority,
                        estimated_effort=effort,
                    )
                )

        return actions

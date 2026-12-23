"""Repo Analyst Agent — inspects the target repo and produces a gap analysis."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

import yaml
from github import GithubException
from langchain_core.language_models import BaseChatModel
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
    LLMUsage,
    Priority,
    RepoAnalystOutput,
)
from reposentinel.services.github_client import GitHubClient
from reposentinel.services.llm_factory import build_chat_llm, extract_usage
from reposentinel.services.memory_store import MemoryStore
from reposentinel.utils.content_safety import is_safe_target_path, slugify
from reposentinel.utils.llm_output import is_truncated, response_text
from reposentinel.utils.logging import get_logger

log = get_logger(__name__)

_PKG_DIR = Path(__file__).parent.parent  # src/reposentinel/
_GAP_ANALYSIS_ATTEMPTS = 2
_GAP_ANALYSIS_MAX_TOKENS = 8192
_EFFORT_BY_PRIORITY = {Priority.P0: "high", Priority.P3: "low"}


class GapAnalysisError(RuntimeError):
    """The LLM gave no usable gap list, so there is nothing to build a run on."""


class RepoAnalystAgent(BaseAgent):
    """Deep-inspect the repository; emit a prioritised improvement plan."""

    def __init__(
        self,
        github_client: GitHubClient,
        settings: Settings,
        memory_store: MemoryStore | None = None,
        state_store: Any | None = None,
    ) -> None:
        self._gh = github_client
        self._s = settings
        self._memory = memory_store
        self._state_store = state_store
        self._llm = self._build_llm()
        self._taxonomy = self._load_taxonomy()
        # Reset at the top of execute() and updated by whichever internal
        # method makes the LLM call, so execute() can read the real usage
        # without every private helper needing to change its return type.
        self._last_usage = LLMUsage()
        self._last_parse_failed = False

    # ------------------------------------------------------------------
    # BaseAgent interface
    # ------------------------------------------------------------------

    @property
    def name(self) -> str:
        return "repo_analyst"

    def get_schema(self) -> type[BaseModel]:
        return RepoAnalystOutput

    async def validate_input(self, context: AgentContext) -> bool:
        return bool(context.repo_url and context.target_branch)

    async def execute(self, context: AgentContext) -> AgentOutput:
        log.info("repo_analyst.started", run_id=context.run_id)
        t0 = time.monotonic()
        self._last_usage = LLMUsage()
        self._last_parse_failed = False

        tree = self._gh.get_repo_tree(context.target_branch)
        head_sha = self._gh.get_latest_commit_sha(context.target_branch)

        inventory = self._build_inventory(tree, context.target_branch)
        freshness = await self._score_freshness_parallel(inventory, context.target_branch)

        # Load cross-run memory to inform the gap analysis
        prior_knowledge: dict[str, Any] = {}
        if self._memory and self._s.memory_enabled:
            all_topics = [t["name"] for t in self._taxonomy]
            prior_knowledge = self._memory.get_repo_knowledge(all_topics)
            log.info(
                "repo_analyst.prior_knowledge_loaded",
                run_id=context.run_id,
                known_topics=len(prior_knowledge),
            )

        gap_analysis = await self._identify_gaps(inventory, prior_knowledge)
        improvement_plan = self._generate_improvement_plan(gap_analysis, inventory)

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
            head_sha=head_sha,
            llm_parse_failures=1 if self._last_parse_failed else 0,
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
    # Internals
    # ------------------------------------------------------------------

    def _build_llm(self) -> BaseChatModel:
        return build_chat_llm(self._s, max_output_tokens=_GAP_ANALYSIS_MAX_TOKENS, json_mode=True)

    def _load_taxonomy(self) -> list[dict[str, Any]]:
        taxonomy_path = _PKG_DIR / "config" / "taxonomy.yaml"
        if not taxonomy_path.exists():
            log.warning("repo_analyst.taxonomy_missing")
            return []
        with taxonomy_path.open() as fh:
            data = yaml.safe_load(fh)
        topics: list[dict[str, Any]] = data.get("topics", [])
        return topics

    def _build_inventory(self, tree: list[dict[str, Any]], branch: str) -> list[ContentItem]:
        """Convert the raw repo tree into structured ContentItem records."""
        items: list[ContentItem] = []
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
                try:
                    raw = self._gh.get_file_content(path, branch)
                    word_count = len(raw.split()) if raw else 0
                except GithubException as exc:
                    # Only a statistic: not worth losing the run over.
                    log.warning("repo_analyst.word_count_failed", path=path, error=str(exc))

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

    # Generic connector tokens produced by the "&" -> "and" slug replacement
    # (and other short stopwords). Matching these as standalone keywords is
    # what let "Statistics & Mathematics" fire on a path like
    # "random/unknown/file.txt" — "and" is a literal substring of "random".
    _TOPIC_MATCH_STOPWORDS = frozenset({"and", "or", "the", "a", "of", "for"})

    def _infer_topics(self, path: str) -> list[str]:
        """Heuristically map a file path to taxonomy topics."""
        lowered = path.lower()
        matched: list[str] = []
        for topic in self._taxonomy:
            name_slug = topic["name"].lower().replace(" ", "_").replace("&", "and")
            keywords = [
                kw
                for kw in name_slug.split("_")
                if kw not in self._TOPIC_MATCH_STOPWORDS and len(kw) >= 3
            ]
            if keywords and any(kw in lowered for kw in keywords):
                matched.append(topic["name"])
        return matched

    def _score_freshness(self, inventory: list[ContentItem], branch: str) -> list[FreshnessEntry]:
        """Score a single file's freshness (1.0 = updated today, 0.0 = very old)."""
        entries: list[FreshnessEntry] = []
        for item in inventory:
            last_mod_str = self._gh.get_file_last_modified(item.path, branch)
            days: int | None = None
            score = 0.5

            if last_mod_str:
                try:
                    last_mod = datetime.fromisoformat(last_mod_str.replace("Z", "+00:00"))
                    delta = datetime.now(UTC) - last_mod
                    days = delta.days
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

    async def _score_freshness_parallel(
        self, inventory: list[ContentItem], branch: str
    ) -> list[FreshnessEntry]:
        """Parallel freshness scoring using asyncio.gather over batched groups."""
        import asyncio

        sem = asyncio.Semaphore(5)  # cap concurrent GitHub API calls

        async def _score_one(item: ContentItem) -> FreshnessEntry:
            async with sem:
                loop = asyncio.get_event_loop()
                last_mod_str = await loop.run_in_executor(
                    None, self._gh.get_file_last_modified, item.path, branch
                )
            days: int | None = None
            score = 0.5
            if last_mod_str:
                try:
                    last_mod = datetime.fromisoformat(last_mod_str.replace("Z", "+00:00"))
                    delta = datetime.now(UTC) - last_mod
                    days = delta.days
                    score = max(0.0, 1.0 - days / 365)
                except ValueError:
                    pass
            return FreshnessEntry(
                path=item.path,
                days_since_update=days,
                freshness_score=round(score, 3),
            )

        results = await asyncio.gather(
            *[_score_one(item) for item in inventory], return_exceptions=True
        )
        entries: list[FreshnessEntry] = []
        for item, result in zip(inventory, results):
            if isinstance(result, Exception):
                log.warning("repo_analyst.freshness_failed", path=item.path, error=str(result))
                entries.append(FreshnessEntry(path=item.path, freshness_score=0.5))
            else:
                entries.append(result)  # type: ignore[arg-type]
        return entries

    async def _identify_gaps(
        self, inventory: list[ContentItem], prior_knowledge: dict[str, Any] | None = None
    ) -> list[GapItem]:
        """Compare existing topics against the taxonomy using the LLM."""
        covered_topics = set()
        for item in inventory:
            covered_topics.update(item.topics)

        taxonomy_str = yaml.dump(
            [{"name": t["name"], "subtopics": t["subtopics"]} for t in self._taxonomy],
            default_flow_style=False,
        )
        covered_str = "\n".join(f"- {t}" for t in sorted(covered_topics)) or "None detected"

        prior_block = ""
        if prior_knowledge:
            lines = []
            for topic, info in prior_knowledge.items():
                score = info.get("best_quality_score", 0)
                last = info.get("last_covered_at", "unknown")
                lines.append(f"- {topic}: quality={score:.0f}/100, last covered={last}")
            prior_block = (
                "\n\nPreviously covered topics (with quality scores from past runs):\n"
                + "\n".join(lines)
                + "\n\nTopics with quality < 70 need improvement and should be rated higher priority. "
                "Topics with quality >= 80 covered within the last 30 days can be skipped (P3 or omit)."
            )

        system = SystemMessage(
            content=(
                "You are a curriculum analyst for a data science learning repository. "
                "Identify gaps between what's covered and the target taxonomy. "
                "Respond with a JSON array of gap objects, each with: "
                "topic, subtopic (optional), priority (P0-P3), reason, suggested_actions (list). "
                "P0 = critical missing; P3 = nice to have. "
                "Limit your response to the top 15 most important gaps. "
                "Return ONLY valid JSON — no markdown fences, no trailing text."
            )
        )
        human = HumanMessage(
            content=(
                f"Target taxonomy:\n{taxonomy_str}\n\n"
                f"Currently covered topics:\n{covered_str}"
                f"{prior_block}\n\n"
                "What is missing or under-represented?"
            )
        )

        last_error = ""
        for attempt in range(1, _GAP_ANALYSIS_ATTEMPTS + 1):
            try:
                response = await self._llm.ainvoke([system, human])
            except Exception as exc:
                # The client already retried transient errors.
                self._last_parse_failed = True
                raise GapAnalysisError(f"gap analysis LLM call failed: {exc}") from exc
            self._last_usage = self._last_usage + extract_usage(response, self._s.model_name)
            raw = response_text(response)
            gaps_raw = None if is_truncated(response) else self._parse_json_array(raw)
            if gaps_raw is not None:
                return [self._to_gap(g) for g in gaps_raw if isinstance(g, dict)]
            self._last_parse_failed = True
            last_error = "truncated" if is_truncated(response) else "not a JSON array"
            log.warning(
                "repo_analyst.gap_parse_failed",
                attempt=attempt,
                reason=last_error,
                output_tokens=self._last_usage.completion_tokens,
                raw_length=len(raw),
                raw_head=raw[:300],
                raw_tail=raw[-300:],
            )
        raise GapAnalysisError(
            f"gap analysis response was {last_error} after {_GAP_ANALYSIS_ATTEMPTS} attempts"
        )

    @staticmethod
    def _to_gap(raw: dict[str, Any]) -> GapItem:
        """Build a GapItem, tolerating one bad field instead of losing every gap."""
        priority = str(raw.get("priority", "")).upper()
        actions = raw.get("suggested_actions") or []
        return GapItem(
            topic=str(raw.get("topic") or "Unknown"),
            subtopic=str(raw["subtopic"]) if raw.get("subtopic") else None,
            priority=Priority(priority) if priority in Priority.__members__ else Priority.P2,
            reason=str(raw.get("reason", "")),
            suggested_actions=[str(a) for a in actions]
            if isinstance(actions, list)
            else [str(actions)],
        )

    @staticmethod
    def _extract_outermost_array(text: str) -> str | None:
        """Scan character-by-character to extract the first complete [...] block."""
        start = text.find("[")
        if start == -1:
            return None
        depth = 0
        in_string = False
        escape_next = False
        for i, ch in enumerate(text[start:], start):
            if escape_next:
                escape_next = False
                continue
            if ch == "\\" and in_string:
                escape_next = True
                continue
            if ch == '"':
                in_string = not in_string
                continue
            if in_string:
                continue
            if ch == "[":
                depth += 1
            elif ch == "]":
                depth -= 1
                if depth == 0:
                    return text[start : i + 1]
        return None

    @staticmethod
    def _strip_trailing_commas(text: str) -> str:
        import re

        return re.sub(r",\s*([}\]])", r"\1", text)

    @staticmethod
    def _parse_json_array(raw: str) -> list[Any] | None:
        """Try several strategies to extract and parse a JSON array from *raw*."""
        import json
        import re

        candidates: list[str] = [raw.strip()]

        # Strip common markdown fences
        stripped = re.sub(r"```(?:json)?\s*|\s*```", "", raw).strip()
        if stripped != candidates[0]:
            candidates.append(stripped)

        for text in candidates:
            # Direct parse
            try:
                data = json.loads(text)
                if isinstance(data, list):
                    return data
            except json.JSONDecodeError:
                pass

            # Trailing-comma removal (common LLM quirk)
            fixed = RepoAnalystAgent._strip_trailing_commas(text)
            if fixed != text:
                try:
                    data = json.loads(fixed)
                    if isinstance(data, list):
                        return data
                except json.JSONDecodeError:
                    pass

            # Bracket-depth scan to find the outermost array
            segment = RepoAnalystAgent._extract_outermost_array(text)
            if segment:
                try:
                    parsed: list[Any] = json.loads(segment)
                    return parsed
                except json.JSONDecodeError:
                    # Also try with trailing commas removed
                    try:
                        repaired: list[Any] = json.loads(
                            RepoAnalystAgent._strip_trailing_commas(segment)
                        )
                        return repaired
                    except json.JSONDecodeError:
                        pass

        return None

    def _build_folder_index(self, inventory: list[ContentItem]) -> dict[str, str]:
        """Map normalised folder-name tokens → the actual folder path in the repo.

        Each directory component in the tree is indexed so we can find the
        best existing home for a new topic without creating a duplicate folder.
        """
        folders: dict[str, str] = {}
        for item in inventory:
            parts = PurePosixPath(item.path).parts
            # Walk every directory level (skip the filename itself)
            for depth in range(1, len(parts)):
                folder_path = "/".join(parts[:depth])
                folder_name = parts[depth - 1]
                # Normalise: lowercase, collapse separators
                key = folder_name.lower().replace("-", "_").replace(" ", "_")
                # Prefer shallower (more general) folders when there's a conflict
                if key not in folders:
                    folders[key] = folder_path
        return folders

    def _find_best_matching_folder(
        self, topic_slug: str, folder_index: dict[str, str]
    ) -> str | None:
        """Return the existing folder path that best matches *topic_slug*, or None.

        Matching strategy (in order of preference):
        1. Exact token match (e.g. slug == folder key)
        2. All slug tokens appear inside the folder key
        3. Majority overlap (≥ half the slug tokens match)
        """
        slug_tokens = set(topic_slug.split("_")) - {"and", "or", "the", "a"}

        # 1. Exact match
        if topic_slug in folder_index:
            return folder_index[topic_slug]

        best_path: str | None = None
        best_score = 0.0

        for folder_key, folder_path in folder_index.items():
            folder_tokens = set(folder_key.split("_")) - {"and", "or", "the", "a"}
            overlap = len(slug_tokens & folder_tokens)
            if overlap == 0:
                continue
            # Require at least half the slug tokens to overlap
            if overlap >= max(1, len(slug_tokens) // 2):
                score = overlap / max(len(slug_tokens), len(folder_tokens))
                if score > best_score:
                    best_score = score
                    best_path = folder_path

        return best_path

    def _generate_improvement_plan(
        self, gap_analysis: list[GapItem], inventory: list[ContentItem]
    ) -> list[ImprovementAction]:
        """Convert gap items into ordered improvement actions.

        For each gap the target path is resolved as follows:
        - If an existing folder in the repo semantically matches the topic,
          the new file is placed *inside* that folder (no duplicate directory).
        - Otherwise a new folder is created under ``docs/``.
        """
        priority_order = {Priority.P0: 0, Priority.P1: 1, Priority.P2: 2, Priority.P3: 3}
        sorted_gaps = sorted(gap_analysis, key=lambda g: priority_order.get(g.priority, 99))

        folder_index = self._build_folder_index(inventory)
        existing_paths = {item.path for item in inventory}

        # One action per file. The LLM suggests several actions per gap, all
        # resolving to the same path; keeping them made the scout spend most
        # of its search slots repeating identical queries.
        actions: dict[str, ImprovementAction] = {}
        for gap in sorted_gaps:
            target_path = self._resolve_target_path(gap, folder_index, existing_paths)
            if target_path in actions:
                continue
            if not is_safe_target_path(target_path):
                log.warning("repo_analyst.unsafe_path_skipped", path=target_path)
                continue
            actions[target_path] = ImprovementAction(
                action=self._action_type(gap.suggested_actions),
                target_path=target_path,
                topic=gap.topic,
                subtopic=gap.subtopic,
                priority=gap.priority,
                estimated_effort=_EFFORT_BY_PRIORITY.get(gap.priority, "medium"),
            )
        return list(actions.values())

    @staticmethod
    def _action_type(suggested_actions: list[str]) -> str:
        text = suggested_actions[0].lower() if suggested_actions else ""
        if "update" in text:
            return "update_content"
        return "add_project" if "project" in text else "add_topic"

    def _resolve_target_path(
        self, gap: GapItem, folder_index: dict[str, str], existing_paths: set[str]
    ) -> str:
        slug = slugify(gap.topic)
        subtopic_slug = slugify(gap.subtopic) if gap.subtopic else ""
        folder = self._find_best_matching_folder(slug, folder_index)
        if not folder:
            sub = f"/{subtopic_slug}" if subtopic_slug else ""
            return f"docs/{slug}{sub}/README.md"
        if gap.subtopic:
            # Files created before slugs were cleaned look like
            # "rag_(retrieval-augmented_generation).md": keep updating those
            # rather than starting a duplicate beside them.
            legacy = f"{folder}/{gap.subtopic.lower().replace(' ', '_')}.md"
            if legacy in existing_paths:
                return legacy
        return f"{folder}/{subtopic_slug or 'README'}.md"

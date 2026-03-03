"""Publisher Agent — commits approved changes and opens a GitHub Pull Request."""

from __future__ import annotations

import time
from datetime import datetime
from typing import Dict, List, Type

from pydantic import BaseModel

from reposentinel.agents.base import BaseAgent
from reposentinel.config.settings import Settings
from reposentinel.schemas.core import (
    AgentContext,
    AgentOutput,
    AgentStatus,
    ChangeManifestEntry,
    PublisherOutput,
)
from reposentinel.services.github_client import GitHubClient
from reposentinel.utils.logging import get_logger

log = get_logger(__name__)


class PublisherAgent(BaseAgent):
    """Create a branch, commit all approved files, and open a PR."""

    def __init__(self, settings: Settings, github_client: GitHubClient) -> None:
        self._s = settings
        self._gh = github_client

    # ------------------------------------------------------------------
    # BaseAgent interface
    # ------------------------------------------------------------------

    @property
    def name(self) -> str:
        return "publisher"

    def get_schema(self) -> Type[BaseModel]:
        return PublisherOutput

    async def validate_input(self, context: AgentContext) -> bool:
        return bool(context.payload.get("generated_files"))

    async def execute(self, context: AgentContext) -> AgentOutput:
        log.info("publisher.started", run_id=context.run_id)
        t0 = time.monotonic()

        generated_files: Dict[str, str] = context.payload.get("generated_files", {})
        change_manifest: List[Dict] = context.payload.get("change_manifest", [])
        quality_score: float = context.payload.get("quality_score", 0.0)

        date_str = datetime.utcnow().strftime("%Y%m%d")
        branch_name = f"reposentinel/update-{date_str}-{context.run_id[:8]}"

        # 1. Create the feature branch
        self._gh.create_branch(branch_name, context.target_branch)

        # 2. Commit each file
        last_sha = None
        for file_path, content in generated_files.items():
            commit_msg = f"RepoSentinel: {'update' if '.' in file_path else 'add'} {file_path}"
            last_sha = self._gh.create_or_update_file(
                path=file_path,
                content=content,
                message=commit_msg,
                branch=branch_name,
            )
            log.info("publisher.file_committed", path=file_path, sha=(last_sha or "")[:8])

        # 3. Open Pull Request
        pr_title = f"[RepoSentinel] Weekly content update — {date_str}"
        pr_body = self._build_pr_body(
            context.run_id, change_manifest, quality_score, date_str
        )
        pr_url = self._gh.create_pull_request(
            title=pr_title,
            body=pr_body,
            head=branch_name,
            base=context.target_branch,
        )

        elapsed_ms = int((time.monotonic() - t0) * 1000)
        log.info(
            "publisher.completed",
            run_id=context.run_id,
            branch=branch_name,
            pr=pr_url,
            files=len(generated_files),
            ms=elapsed_ms,
        )

        output = PublisherOutput(
            branch_name=branch_name,
            pr_url=pr_url,
            files_published=len(generated_files),
            commit_sha=last_sha,
        )
        return AgentOutput(
            run_id=context.run_id,
            agent_name=self.name,
            status=AgentStatus.SUCCESS,
            data=output.model_dump(),
            execution_time_ms=elapsed_ms,
        )

    # ------------------------------------------------------------------
    # PR body composition
    # ------------------------------------------------------------------

    def _build_pr_body(
        self,
        run_id: str,
        change_manifest: List[Dict],
        quality_score: float,
        date_str: str,
    ) -> str:
        changes_table = "\n".join(
            f"| `{e.get('path', '')}` | {e.get('action', '')} | {e.get('summary', '')} |"
            for e in change_manifest
        )

        return f"""## RepoSentinel Weekly Content Update — {date_str}

**Run ID:** `{run_id}`
**Quality Score:** {quality_score:.1f} / 100
**Files Changed:** {len(change_manifest)}

### Change Manifest

| File | Action | Summary |
|------|--------|---------|
{changes_table}

### Process

This PR was generated autonomously by [RepoSentinel](https://github.com/yourusername/reposentinel):

1. 🔍 **Repo Analyst** identified gaps against the taxonomy
2. 🌐 **Content Scout** discovered resources (Tavily, arXiv, YouTube, GitHub)
3. ✍️ **Synthesis Engine** generated Markdown content
4. ✅ **QA Validator** verified quality (score: {quality_score:.1f}/100)
5. 📧 **Email Gateway** obtained human approval
6. 🚀 **Publisher** committed and opened this PR

> Review and merge at your discretion. All sources are cited within each file.
"""
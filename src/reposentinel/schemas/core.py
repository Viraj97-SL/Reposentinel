"""Pydantic models for all inter-agent payloads and pipeline state."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# Enumerations
# ---------------------------------------------------------------------------


class PipelineStatus(str, Enum):
    INITIALIZED = "INITIALIZED"
    PLANNING = "PLANNING"
    ANALYZING = "ANALYZING"
    SCOUTING = "SCOUTING"
    SYNTHESIZING = "SYNTHESIZING"
    VALIDATING = "VALIDATING"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    PUBLISHING = "PUBLISHING"
    COMPLETED = "COMPLETED"
    REJECTED = "REJECTED"
    FAILED = "FAILED"
    POST_ANALYZING = "POST_ANALYZING"


class AgentStatus(str, Enum):
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    RETRY = "RETRY"


class QADecision(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"


class ApprovalStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    TIMEOUT = "timeout"


class Priority(str, Enum):
    P0 = "P0"
    P1 = "P1"
    P2 = "P2"
    P3 = "P3"


# ---------------------------------------------------------------------------
# Core agent I/O
# ---------------------------------------------------------------------------


class TopicMemoryEntry(BaseModel):
    """Prior-run knowledge for a single topic."""

    topic: str
    last_covered_at: datetime | None = None
    last_run_id: str | None = None
    best_quality_score: float = 0.0
    file_paths: list[str] = Field(default_factory=list)
    classification: str = "new"  # new | refresh | skip


class RunMetrics(BaseModel):
    """KPIs persisted after each completed run."""

    run_id: str
    quality_score: float = 0.0
    files_created: int = 0
    files_updated: int = 0
    topics_covered: list[str] = Field(default_factory=list)
    agent_timings_ms: dict[str, int] = Field(default_factory=dict)
    human_approved: bool | None = None


class AgentContext(BaseModel):
    """Context threaded through the pipeline from agent to agent."""

    run_id: str = Field(..., description="Unique identifier for the current pipeline run")
    repo_url: str | None = None
    target_branch: str = "main"
    payload: dict[str, Any] = Field(
        default_factory=dict,
        description="Structured data produced by the previous agent",
    )
    prior_knowledge: dict[str, Any] = Field(
        default_factory=dict,
        description="Cross-run memory: topic coverage, source quality, etc.",
    )


class LLMUsage(BaseModel):
    """Token/cost accounting for a single LLM call, or summed across many."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cost_usd: float = 0.0

    def __add__(self, other: LLMUsage) -> LLMUsage:
        return LLMUsage(
            prompt_tokens=self.prompt_tokens + other.prompt_tokens,
            completion_tokens=self.completion_tokens + other.completion_tokens,
            total_tokens=self.total_tokens + other.total_tokens,
            cost_usd=self.cost_usd + other.cost_usd,
        )


class AgentOutput(BaseModel):
    """Standardised output envelope returned by every agent."""

    run_id: str
    agent_name: str
    status: AgentStatus
    data: dict[str, Any] = Field(default_factory=dict)
    error_message: str | None = None
    execution_time_ms: int | None = None
    timestamp: datetime = Field(default_factory=datetime.utcnow)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cost_usd: float = 0.0


# ---------------------------------------------------------------------------
# Repo Analyst schemas
# ---------------------------------------------------------------------------


class ContentItem(BaseModel):
    path: str
    file_type: str
    word_count: int = 0
    last_modified: str | None = None
    topics: list[str] = Field(default_factory=list)


class GapItem(BaseModel):
    topic: str
    subtopic: str | None = None
    priority: Priority
    reason: str
    suggested_actions: list[str] = Field(default_factory=list)


class ImprovementAction(BaseModel):
    action: str  # add_topic | update_content | add_project
    target_path: str
    topic: str
    subtopic: str | None = None
    priority: Priority
    estimated_effort: str  # low | medium | high

    @property
    def focus(self) -> str:
        """What the file is actually about: "Data Engineering: dbt", not just
        "Data Engineering" -- which is what dbt.md used to be filled with."""
        return f"{self.topic}: {self.subtopic}" if self.subtopic else self.topic


class FreshnessEntry(BaseModel):
    path: str
    days_since_update: int | None = None
    freshness_score: float  # 0-1, 1 = very fresh


class RepoAnalystOutput(BaseModel):
    content_inventory: list[ContentItem]
    gap_analysis: list[GapItem]
    improvement_plan: list[ImprovementAction]
    freshness_report: list[FreshnessEntry]
    head_sha: str | None = None
    llm_parse_failures: int = 0


# ---------------------------------------------------------------------------
# Content Scout schemas
# ---------------------------------------------------------------------------


class DiscoveredItem(BaseModel):
    title: str
    url: str
    source: str  # tavily | arxiv | youtube | github
    published_date: str | None = None
    summary: str = ""
    relevance_score: float = 0.0
    gap_topic: str = ""


class SourceStatistics(BaseModel):
    source: str
    total_found: int
    after_filter: int
    avg_relevance: float


class ContentScoutOutput(BaseModel):
    discovered_content: list[DiscoveredItem]
    source_statistics: list[SourceStatistics]
    search_log: list[dict[str, Any]] = Field(default_factory=list)
    llm_parse_failures: int = 0


# ---------------------------------------------------------------------------
# Synthesis Engine schemas
# ---------------------------------------------------------------------------


class Citation(BaseModel):
    title: str
    url: str
    source: str


class ChangeManifestEntry(BaseModel):
    path: str
    action: str  # create | update | reorganize
    summary: str
    rationale: str


class SynthesisEngineOutput(BaseModel):
    generated_files: dict[str, str]  # file_path -> content
    change_manifest: list[ChangeManifestEntry]
    citations: list[Citation]
    llm_parse_failures: int = 0
    skipped_files: list[str] = Field(default_factory=list)  # "path: reason"


# ---------------------------------------------------------------------------
# QA Validator schemas
# ---------------------------------------------------------------------------


class ValidationCheck(BaseModel):
    check_name: str
    passed: bool
    severity: str  # info | warning | error
    details: str = ""
    auto_fixed: bool = False
    skipped: bool = False  # could not be evaluated; excluded from the score


class FileValidationResult(BaseModel):
    file_path: str
    checks: list[ValidationCheck]
    passed: bool


class QAValidatorOutput(BaseModel):
    validation_report: list[FileValidationResult]
    quality_score: float  # 0-100
    auto_fixes_applied: list[str]
    decision: QADecision
    generated_files: dict[str, str]  # may include auto-fixed content
    llm_parse_failures: int = 0


# ---------------------------------------------------------------------------
# Publisher schemas
# ---------------------------------------------------------------------------


class PublisherOutput(BaseModel):
    branch_name: str
    pr_url: str
    files_published: int
    commit_sha: str | None = None


# ---------------------------------------------------------------------------
# Pipeline / approval schemas
# ---------------------------------------------------------------------------


class ApprovalToken(BaseModel):
    token_hash: str
    run_id: str
    status: ApprovalStatus = ApprovalStatus.PENDING
    feedback: str | None = None
    expires_at: datetime
    responded_at: datetime | None = None


class PipelineRun(BaseModel):
    run_id: str
    trigger_time: datetime
    status: PipelineStatus
    current_agent: str | None = None
    config_snapshot: dict[str, Any] = Field(default_factory=dict)
    started_at: datetime | None = None
    completed_at: datetime | None = None
    error_log: str | None = None

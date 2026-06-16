"""Pydantic models for all inter-agent payloads and pipeline state."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional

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
    last_covered_at: Optional[datetime] = None
    last_run_id: Optional[str] = None
    best_quality_score: float = 0.0
    file_paths: List[str] = Field(default_factory=list)
    classification: str = "new"  # new | refresh | skip


class RunMetrics(BaseModel):
    """KPIs persisted after each completed run."""

    run_id: str
    quality_score: float = 0.0
    files_created: int = 0
    files_updated: int = 0
    topics_covered: List[str] = Field(default_factory=list)
    agent_timings_ms: Dict[str, int] = Field(default_factory=dict)
    human_approved: Optional[bool] = None


class AgentContext(BaseModel):
    """Context threaded through the pipeline from agent to agent."""

    run_id: str = Field(..., description="Unique identifier for the current pipeline run")
    repo_url: Optional[str] = None
    target_branch: str = "main"
    payload: Dict[str, Any] = Field(
        default_factory=dict,
        description="Structured data produced by the previous agent",
    )
    prior_knowledge: Dict[str, Any] = Field(
        default_factory=dict,
        description="Cross-run memory: topic coverage, source quality, etc.",
    )


class AgentOutput(BaseModel):
    """Standardised output envelope returned by every agent."""

    run_id: str
    agent_name: str
    status: AgentStatus
    data: Dict[str, Any] = Field(default_factory=dict)
    error_message: Optional[str] = None
    execution_time_ms: Optional[int] = None
    timestamp: datetime = Field(default_factory=datetime.utcnow)


# ---------------------------------------------------------------------------
# Repo Analyst schemas
# ---------------------------------------------------------------------------

class ContentItem(BaseModel):
    path: str
    file_type: str
    word_count: int = 0
    last_modified: Optional[str] = None
    topics: List[str] = Field(default_factory=list)


class GapItem(BaseModel):
    topic: str
    subtopic: Optional[str] = None
    priority: Priority
    reason: str
    suggested_actions: List[str] = Field(default_factory=list)


class ImprovementAction(BaseModel):
    action: str  # add_topic | update_content | add_project
    target_path: str
    topic: str
    priority: Priority
    estimated_effort: str  # low | medium | high


class FreshnessEntry(BaseModel):
    path: str
    days_since_update: Optional[int] = None
    freshness_score: float  # 0-1, 1 = very fresh


class RepoAnalystOutput(BaseModel):
    content_inventory: List[ContentItem]
    gap_analysis: List[GapItem]
    improvement_plan: List[ImprovementAction]
    freshness_report: List[FreshnessEntry]
    head_sha: Optional[str] = None


# ---------------------------------------------------------------------------
# Content Scout schemas
# ---------------------------------------------------------------------------

class DiscoveredItem(BaseModel):
    title: str
    url: str
    source: str  # tavily | arxiv | youtube | github
    published_date: Optional[str] = None
    summary: str = ""
    relevance_score: float = 0.0
    gap_topic: str = ""


class SourceStatistics(BaseModel):
    source: str
    total_found: int
    after_filter: int
    avg_relevance: float


class ContentScoutOutput(BaseModel):
    discovered_content: List[DiscoveredItem]
    source_statistics: List[SourceStatistics]
    search_log: List[Dict[str, Any]] = Field(default_factory=list)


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
    generated_files: Dict[str, str]  # file_path -> content
    change_manifest: List[ChangeManifestEntry]
    citations: List[Citation]


# ---------------------------------------------------------------------------
# QA Validator schemas
# ---------------------------------------------------------------------------

class ValidationCheck(BaseModel):
    check_name: str
    passed: bool
    severity: str  # info | warning | error
    details: str = ""
    auto_fixed: bool = False


class FileValidationResult(BaseModel):
    file_path: str
    checks: List[ValidationCheck]
    passed: bool


class QAValidatorOutput(BaseModel):
    validation_report: List[FileValidationResult]
    quality_score: float  # 0-100
    auto_fixes_applied: List[str]
    decision: QADecision
    generated_files: Dict[str, str]  # may include auto-fixed content


# ---------------------------------------------------------------------------
# Publisher schemas
# ---------------------------------------------------------------------------

class PublisherOutput(BaseModel):
    branch_name: str
    pr_url: str
    files_published: int
    commit_sha: Optional[str] = None


# ---------------------------------------------------------------------------
# Pipeline / approval schemas
# ---------------------------------------------------------------------------

class ApprovalToken(BaseModel):
    token_hash: str
    run_id: str
    status: ApprovalStatus = ApprovalStatus.PENDING
    feedback: Optional[str] = None
    expires_at: datetime
    responded_at: Optional[datetime] = None


class PipelineRun(BaseModel):
    run_id: str
    trigger_time: datetime
    status: PipelineStatus
    current_agent: Optional[str] = None
    config_snapshot: Dict[str, Any] = Field(default_factory=dict)
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    error_log: Optional[str] = None

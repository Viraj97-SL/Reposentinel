"""LangGraph state threaded through the pipeline nodes."""

from __future__ import annotations

from typing import Any

from typing_extensions import TypedDict


class NodeUpdate(TypedDict, total=False):
    """The part of the state one node returns; keys match ``PipelineState``."""

    prior_knowledge: dict[str, Any] | None
    run_plan: dict[str, Any] | None
    repo_analyst_data: dict[str, Any] | None
    content_scout_data: dict[str, Any] | None
    synthesis_data: dict[str, Any] | None
    validation_data: dict[str, Any] | None
    approval_status: str | None
    publisher_data: dict[str, Any] | None
    post_run_analysis: dict[str, Any] | None
    agent_timings_ms: dict[str, int]
    total_tokens: int
    retry_count: int
    error: str | None
    status: str


class PipelineState(TypedDict):
    run_id: str
    repo_url: str
    target_branch: str
    # Per-agent outputs (all Optional until the agent runs)
    prior_knowledge: dict[str, Any] | None
    run_plan: dict[str, Any] | None  # PlannerAgent
    repo_analyst_data: dict[str, Any] | None
    content_scout_data: dict[str, Any] | None
    synthesis_data: dict[str, Any] | None
    validation_data: dict[str, Any] | None
    approval_status: str | None
    publisher_data: dict[str, Any] | None
    post_run_analysis: dict[str, Any] | None  # PostRunAnalystAgent
    # Accumulated metrics
    agent_timings_ms: dict[str, int]
    total_tokens: int
    # Control
    retry_count: int
    error: str | None
    status: str

"""Run health scoring -- degradation detection from signals the pipeline
already captures but has never thresholded or surfaced.

The recurring pattern in this codebase's incident history: a source
returning zero results, or an LLM response failing to parse, was always
individually caught, logged as a warning, and the run "succeeded" anyway --
YouTube 403s, GitHub search's swallowed IndexError, and a silently-truncated
completeness check all ran undetected for months this way, because nothing
ever looked at the per-source/per-agent signal and asked "is this actually
healthy?" `evaluate()` is that question, asked once per run, against
explicit named thresholds -- not a replacement for those individual log
lines, a layer on top of them.
"""

from __future__ import annotations

from collections.abc import Sequence
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

from reposentinel.utils.logging import get_logger

log = get_logger(__name__)

# Named, independently-tunable thresholds. Deliberately loose on day one --
# ship warn-only and calibrate against real runs before tightening any of
# these, per the same lesson as the QA quality_threshold: a strict gate with
# no real-world calibration just produces noise nobody trusts.
MIN_DISCOVERED_ITEMS = 1
MIN_GENERATED_FILES = 1
MAX_LLM_PARSE_FAILURES = 0

# state[...] dict keys whose value carries an "llm_parse_failures" count.
_PARSE_FAILURE_SOURCES = (
    "run_plan",
    "repo_analyst_data",
    "content_scout_data",
    "synthesis_data",
    "validation_data",
    "post_run_analysis",
)


class RunVerdict(str, Enum):
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    FAILED = "failed"


class HealthSignal(BaseModel):
    name: str
    detail: str


class RunHealth(BaseModel):
    verdict: RunVerdict
    signals: list[HealthSignal] = Field(default_factory=list)

    @property
    def is_healthy(self) -> bool:
        return self.verdict == RunVerdict.HEALTHY


def evaluate(state: dict[str, Any]) -> RunHealth:
    """Derive a health verdict from a pipeline run's final state dict.

    FAILED short-circuits everything else -- an explicit pipeline error is
    definitionally not "degraded". Otherwise each signal below is additive:
    any one of them present marks the run DEGRADED, and multiple signals
    just accumulate in the list rather than escalating the verdict further.
    """
    if state.get("error") or state.get("status") == "FAILED":
        return RunHealth(
            verdict=RunVerdict.FAILED,
            signals=[
                HealthSignal(
                    name="pipeline_error",
                    detail=str(state.get("error") or "unknown error"),
                )
            ],
        )

    signals: list[HealthSignal] = []
    signals.extend(_source_zero_result_signals(state))
    signals.extend(_low_output_signals(state))
    signals.extend(_parse_failure_signals(state))

    verdict = RunVerdict.DEGRADED if signals else RunVerdict.HEALTHY
    return RunHealth(verdict=verdict, signals=signals)


def evaluate_lesson(error: str | None, signals: Sequence[HealthSignal]) -> RunHealth:
    """The verdict of a v2 lesson run. *error* is why no lesson is ready, if none is."""
    if error is not None:
        reason = HealthSignal(name="lesson_not_ready", detail=error)
        return RunHealth(verdict=RunVerdict.FAILED, signals=[reason, *signals])
    verdict = RunVerdict.DEGRADED if signals else RunVerdict.HEALTHY
    return RunHealth(verdict=verdict, signals=list(signals))


def _source_zero_result_signals(state: dict[str, Any]) -> list[HealthSignal]:
    content_scout = state.get("content_scout_data") or {}
    signals = []
    for stat in content_scout.get("source_statistics", []):
        if stat.get("total_found", 0) == 0:
            signals.append(
                HealthSignal(
                    name="source_zero_results",
                    detail=f"{stat.get('source', 'unknown')} returned 0 results this run",
                )
            )
    return signals


def _low_output_signals(state: dict[str, Any]) -> list[HealthSignal]:
    signals = []
    content_scout = state.get("content_scout_data") or {}
    discovered = content_scout.get("discovered_content", [])
    if len(discovered) < MIN_DISCOVERED_ITEMS:
        signals.append(
            HealthSignal(
                name="low_discovered_items",
                detail=f"only {len(discovered)} item(s) discovered (minimum {MIN_DISCOVERED_ITEMS})",
            )
        )

    synthesis = state.get("synthesis_data") or {}
    generated_files = synthesis.get("generated_files", {})
    if len(generated_files) < MIN_GENERATED_FILES:
        signals.append(
            HealthSignal(
                name="low_generated_files",
                detail=f"only {len(generated_files)} file(s) generated (minimum {MIN_GENERATED_FILES})",
            )
        )
    return signals


def _parse_failure_signals(state: dict[str, Any]) -> list[HealthSignal]:
    total = 0
    for key in _PARSE_FAILURE_SOURCES:
        data = state.get(key) or {}
        total += data.get("llm_parse_failures", 0)
    if total > MAX_LLM_PARSE_FAILURES:
        return [
            HealthSignal(
                name="llm_parse_failures",
                detail=f"{total} LLM response(s) failed to parse and fell back to a default this run",
            )
        ]
    return []

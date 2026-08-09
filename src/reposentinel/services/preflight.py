"""Startup configuration validation.

The YouTube 403s that filled the logs for months were never fatal — every
call was individually caught, logged as a per-query warning, and the pipeline
carried on and "succeeded" in a degraded state. Nobody reads a wall of
duplicate warnings closely enough to notice a structural misconfiguration
(bad/restricted key, missing secret) versus a one-off transient hiccup.

This module runs cheap, local, no-network checks against ``Settings`` at
Orchestrator construction time so a missing/placeholder required value is a
loud, immediate startup failure instead of a silent months-long degradation.
Optional services (search providers that already degrade gracefully) only
produce warnings — they must never block the run.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List

from github import GithubException

from reposentinel.config.settings import Settings
from reposentinel.services.github_client import GitHubClient
from reposentinel.utils.logging import get_logger

log = get_logger(__name__)

_PLACEHOLDER_REPO_URL = "https://github.com/yourusername/your-learning-repo"
_PLACEHOLDER_RECIPIENT = "admin@example.com"


@dataclass(frozen=True)
class PreflightReport:
    critical_errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.critical_errors


def validate_settings(settings: Settings) -> PreflightReport:
    """Sanity-check required configuration before the pipeline spends any
    budget on LLM calls or network requests.

    Critical gaps (nothing in the pipeline can function without them) are
    collected and should cause the caller to refuse to start. Optional gaps
    (a search source that will just come back empty) are warnings only.
    """
    errors: List[str] = []
    warnings: List[str] = []

    if not settings.github_pat:
        errors.append("github_pat is empty — publishing will fail")
    if settings.github_repo_url == _PLACEHOLDER_REPO_URL:
        errors.append("github_repo_url is still the placeholder default")
    if settings.provider == "gemini" and not settings.gemini_api_key:
        errors.append("provider is 'gemini' but gemini_api_key is empty")
    if not settings.database_url:
        errors.append("database_url is empty")

    if not settings.youtube_api_key:
        warnings.append("youtube_api_key is empty — YouTube search disabled this run")
    if not settings.tavily_api_key:
        warnings.append("tavily_api_key is empty — Tavily search disabled this run")
    if settings.recipient_email == _PLACEHOLDER_RECIPIENT:
        warnings.append("recipient_email is still the placeholder default — approval emails will not reach anyone")

    report = PreflightReport(critical_errors=errors, warnings=warnings)

    if report.critical_errors:
        log.error("preflight.critical_errors", errors=report.critical_errors)
    if report.warnings:
        log.warning("preflight.warnings", warnings=report.warnings)
    if report.ok and not report.warnings:
        log.info("preflight.ok")

    return report


def check_github_auth(gh_client: GitHubClient) -> None:
    """Verify the configured GitHub PAT actually authenticates, and raise a
    clear, actionable error immediately if it doesn't.

    Without this, an expired/rotated/revoked token surfaces as a raw
    ``BadCredentialsException`` three pipeline stages deep inside
    ``repo_analyst``, after ``load_memory`` and ``plan`` have already spent
    time and LLM budget — which is exactly what happened in production for
    two consecutive weekly runs (2026-08-02 and 2026-08-09) before this
    check existed. Failing here, before any other node runs, turns that into
    a one-line diagnosis instead of a stack trace to reverse-engineer.
    """
    try:
        _ = gh_client.repo
    except GithubException as exc:
        raise RuntimeError(
            "Refusing to start — GitHub authentication failed "
            f"({exc.status}): {exc.data}. The GITHUB_PAT is very likely "
            "expired, revoked, or rotated without updating the deployment's "
            "env var — generate a new PAT and update it."
        ) from exc

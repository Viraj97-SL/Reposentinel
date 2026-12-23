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
from datetime import UTC, datetime

from github import GithubException

from reposentinel.config.settings import Settings
from reposentinel.services.github_client import GitHubClient
from reposentinel.services.llm_factory import RETIRED_MODELS, build_chat_llm
from reposentinel.utils.logging import get_logger

log = get_logger(__name__)

TOKEN_EXPIRY_WARNING_DAYS = 14
_LLM_AUTH_STATUSES = {400, 401, 403, 404}
_LLM_AUTH_MARKERS = (
    "api key not valid",
    "api_key_invalid",
    "permission_denied",
    "unauthenticated",
    "not_found",
)

_PLACEHOLDER_REPO_URL = "https://github.com/yourusername/your-learning-repo"
_PLACEHOLDER_RECIPIENT = "admin@example.com"


@dataclass(frozen=True)
class PreflightReport:
    critical_errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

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
    errors: list[str] = []
    warnings: list[str] = []

    if bool(settings.github_app_id) != bool(settings.github_app_private_key):
        errors.append("only one of github_app_id and github_app_private_key is set")
    elif not settings.github_pat and not settings.uses_github_app:
        errors.append("github_pat is empty and no GitHub App is set up — publishing will fail")
    if settings.github_repo_url == _PLACEHOLDER_REPO_URL:
        errors.append("github_repo_url is still the placeholder default")
    if settings.provider == "gemini" and not settings.gemini_api_key:
        errors.append("provider is 'gemini' but gemini_api_key is empty")
    if not settings.database_url:
        errors.append("database_url is empty")

    if settings.model_name in RETIRED_MODELS:
        warnings.append(
            f"model_name {settings.model_name!r} is retired and rerouted by Google — "
            f"set MODEL_NAME={RETIRED_MODELS[settings.model_name]}"
        )
    if not settings.youtube_api_key:
        warnings.append("youtube_api_key is empty — YouTube search disabled this run")
    if not settings.tavily_api_key:
        warnings.append("tavily_api_key is empty — Tavily search disabled this run")
    if settings.recipient_email == _PLACEHOLDER_RECIPIENT:
        warnings.append(
            "recipient_email is still the placeholder default — approval emails will not reach anyone"
        )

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
            f"({exc.status}): {exc.data}. With a GITHUB_PAT, it is very likely "
            "expired, revoked, or rotated without updating the deployment's "
            "env var — generate a new PAT and update it. With a GitHub App, check that "
            "it is installed on the repository and that its private key is current."
        ) from exc


def github_token_warning(gh_client: GitHubClient) -> str | None:
    """Warn while an expiring PAT can still be replaced without downtime."""
    expiry = gh_client.token_expiry()
    if expiry is None:
        return None
    days_left = (expiry - datetime.now(UTC)).days
    if days_left > TOKEN_EXPIRY_WARNING_DAYS:
        return None
    return (
        f"GITHUB_PAT expires in {days_left} day(s), on {expiry:%Y-%m-%d}. Generate a "
        "replacement and update it on every Railway service that uses it."
    )


def _is_permanent_llm_error(exc: Exception) -> bool:
    # langchain wraps the provider error; the HTTP status is on the cause.
    status = next(
        (
            code
            for err in (exc, exc.__cause__)
            for code in (getattr(err, "code", None), getattr(err, "status_code", None))
            if code
        ),
        None,
    )
    text = str(exc).lower()
    return status in _LLM_AUTH_STATUSES or any(marker in text for marker in _LLM_AUTH_MARKERS)


def check_llm(settings: Settings) -> None:
    """Make one tiny real call so a dead key or model stops the run up front.

    On 2026-10-25 and 2026-11-01 a rejected Gemini key was caught agent by
    agent and reported as "QA validation failed, score 0.0". Only permanent
    errors are fatal here; a rate limit or outage may clear before it matters.
    """
    try:
        build_chat_llm(settings, max_output_tokens=16).invoke("Reply with OK.")
    except Exception as exc:
        if not _is_permanent_llm_error(exc):
            log.warning("preflight.llm_check_inconclusive", error=str(exc))
            return
        raise RuntimeError(
            f"Refusing to start — {settings.provider} rejected model "
            f"{settings.model_name!r}: {exc}. Check the API key and MODEL_NAME."
        ) from exc

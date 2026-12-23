"""Midweek check that every key still works (SPEC-002, FR-1, FR-2).

Dead keys stopped the pipeline for weeks because nothing used them until Sunday.
Each check makes the cheapest real call that needs the key, and writes no content.
"""

from __future__ import annotations

import smtplib
import ssl
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass

import httpx
from pydantic import AliasChoices, BaseModel, Field

from reposentinel.config.settings import Settings
from reposentinel.schemas.core import PipelineStatus
from reposentinel.services.email_gateway import EmailGateway
from reposentinel.services.github_client import connect
from reposentinel.services.llm_factory import build_chat_llm
from reposentinel.services.preflight import github_token_warning
from reposentinel.services.state_store import StateStore
from reposentinel.utils.logging import get_logger
from reposentinel.utils.redact import redact

log = get_logger(__name__)

# Marks these rows in pipeline_runs, so they are not taken for lesson runs.
KEY_CHECK_WORKFLOW = "key-check"
_RETRY_DELAYS_SECONDS = (5, 20)
_TIMEOUT_SECONDS = 20
_MAX_ERROR_CHARS = 300
_TAVILY_USAGE_URL = "https://api.tavily.com/usage"
_YOUTUBE_URL = "https://www.googleapis.com/youtube/v3/i18nLanguages?part=snippet"


@dataclass(frozen=True)
class CheckResult:
    name: str
    problem: str | None = None
    # Works today, but will stop soon.
    warning: str | None = None


def run_key_check(settings: Settings, sleep: Callable[[float], None] = time.sleep) -> bool:
    """Check every service, store the result and email only about problems.

    Returns False if a check failed or a needed email could not be sent, so that
    Railway shows the job as failed even when email is what broke.
    """
    results = [_attempt(name, check, settings, sleep) for name, check in _CHECKS.items()]
    failed = [f"{r.name}: {r.problem}" for r in results if r.problem]
    warnings = [r.warning for r in results if r.warning]
    log.info("key_check.finished", failed=failed, warnings=warnings)
    store = StateStore(settings.database_url)
    is_stored = _store(store, failed, warnings)
    if not failed and not warnings:
        return is_stored
    title = "A key or service stopped working" if failed else "A key expires soon"
    is_sent = EmailGateway(settings, store).send_warning(title, [*failed, *warnings])
    return is_stored and is_sent and not failed


def _attempt(
    name: str,
    check: Callable[[Settings], str | None],
    settings: Settings,
    sleep: Callable[[float], None],
) -> CheckResult:
    problem = ""
    for delay in (*_RETRY_DELAYS_SECONDS, None):
        try:
            return CheckResult(name, warning=check(settings))
        except Exception as exc:
            problem = redact(f"{type(exc).__name__}: {exc}")[:_MAX_ERROR_CHARS]
        if delay is not None:
            sleep(delay)
    return CheckResult(name, problem=problem)


def _github(settings: Settings) -> str | None:
    client = connect(settings)
    if missing := client.missing_permissions():
        raise RuntimeError(f"the sign-in works but lacks: {', '.join(missing)}")
    reachable = client.reachable_repos()
    if reachable is not None and reachable > 1:
        return f"The GitHub App can reach {reachable} repositories. Limit it to the learning repo."
    return github_token_warning(client)


def _model(settings: Settings) -> str | None:
    build_chat_llm(settings, max_output_tokens=16).invoke("Reply with OK.")
    return None


def _tavily(settings: Settings) -> str | None:
    if not settings.tavily_api_key:
        return None
    headers = {"Authorization": f"Bearer {settings.tavily_api_key}"}
    response = httpx.get(_TAVILY_USAGE_URL, headers=headers, timeout=_TIMEOUT_SECONDS)
    usage = _TavilyUsage.model_validate(response.raise_for_status().json())
    if usage.key.is_spent or usage.account.is_spent:
        raise RuntimeError("the key works but its credits are used up")
    return None


class _Allowance(BaseModel):
    """Used and allowed credits. A missing limit means there is none."""

    used: float = Field(0, validation_alias=AliasChoices("usage", "plan_usage"))
    limit: float | None = Field(None, validation_alias=AliasChoices("limit", "plan_limit"))
    extra_used: float = Field(0, validation_alias="paygo_usage")
    extra_limit: float | None = Field(None, validation_alias="paygo_limit")

    @property
    def is_spent(self) -> bool:
        left = (self.extra_limit or 0) - self.extra_used
        return self.limit is not None and self.used >= self.limit and left <= 0


class _TavilyUsage(BaseModel):
    key: _Allowance
    account: _Allowance


def _youtube(settings: Settings) -> str | None:
    if settings.youtube_api_key:
        # In a header, because an address can end up in an error message.
        headers = {"X-Goog-Api-Key": settings.youtube_api_key}
        httpx.get(_YOUTUBE_URL, headers=headers, timeout=_TIMEOUT_SECONDS).raise_for_status()
    return None


def _email(settings: Settings) -> str | None:
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=_TIMEOUT_SECONDS) as server:
        if settings.smtp_user:
            server.starttls(context=ssl.create_default_context())
            server.login(settings.smtp_user, settings.smtp_password)
        server.noop()
    return None


def _database(settings: Settings) -> str | None:
    store = StateStore(settings.database_url)
    try:
        store.connect()
        store.initialise_schema()
    finally:
        store.close()
    return None


_CHECKS: dict[str, Callable[[Settings], str | None]] = {
    "GitHub": _github,
    "Gemini": _model,
    "Tavily": _tavily,
    "YouTube": _youtube,
    "Email": _email,
    "Database": _database,
}


def _store(store: StateStore, failed: list[str], warnings: list[str]) -> bool:
    """Record the check as a run, so that ``/runs`` shows it."""
    run_id = str(uuid.uuid4())
    try:
        store.connect()
        store.create_run(run_id, config_snapshot={"workflow": KEY_CHECK_WORKFLOW})
        store.log_event(run_id, "key_check", {"failed": failed, "warnings": warnings})
        status = PipelineStatus.FAILED if failed else PipelineStatus.COMPLETED
        store.update_run_status(run_id, status, "key check", "; ".join(failed) or None)
    except Exception as exc:
        log.error("key_check.store_failed", error=str(exc))
        return False
    finally:
        store.close()
    return True

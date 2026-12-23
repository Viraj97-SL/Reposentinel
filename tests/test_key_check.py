"""The midweek key check (SPEC-002)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import httpx
import pytest

from reposentinel.agents import orchestrator
from reposentinel.config.settings import Settings
from reposentinel.services import key_check
from reposentinel.utils.redact import register_secrets

SETTINGS = Settings(
    _env_file=None,
    github_pat="made-up-github-value",
    gemini_api_key="made-up-gemini-value",
    tavily_api_key="made-up-tavily-value",
    youtube_api_key="made-up-youtube-value",
    smtp_user="me",
    smtp_password="made-up-mail-value",
)
NAMES = ("GitHub", "Gemini", "Tavily", "YouTube", "Email", "Database")


class Services:
    """Every outside service, working unless a test breaks it."""

    def __init__(self) -> None:
        self.store, self.email, self.model = MagicMock(), MagicMock(), MagicMock()
        self.email.send_warning.return_value = True
        self.expiry = MagicMock(return_value=None)
        self.get = MagicMock(side_effect=self._answer)
        self.credits = {"usage": 5, "limit": 1000}
        self.github = MagicMock()
        self.github.reachable_repos.return_value = None
        self.github.missing_permissions.return_value = []
        self.smtp = MagicMock()
        self.waits: list[float] = []

    def _answer(self, url: str, **kwargs: object) -> httpx.Response:
        account = {"plan_usage": 5, "plan_limit": 1000, "paygo_usage": 0, "paygo_limit": None}
        body = {"key": self.credits, "account": account}
        return httpx.Response(200, json=body, request=httpx.Request("GET", url))

    def check(self) -> bool:
        return key_check.run_key_check(SETTINGS, self.waits.append)

    def reported(self) -> str:
        title, lines = self.email.send_warning.call_args.args
        return "\n".join([title, *lines])


@pytest.fixture()
def services() -> Iterator[Services]:
    register_secrets(SETTINGS.secret_values())
    made = Services()
    with (
        patch.object(key_check, "StateStore", return_value=made.store),
        patch.object(key_check, "EmailGateway", return_value=made.email),
        patch.object(key_check, "connect", return_value=made.github),
        patch.object(key_check, "github_token_warning", made.expiry),
        patch.object(key_check, "build_chat_llm", return_value=made.model),
        patch.object(key_check.httpx, "get", made.get),
        patch.object(key_check.smtplib, "SMTP", made.smtp),
    ):
        yield made


def test_working_keys_send_no_email_and_are_stored(services: Services) -> None:
    """AC-2."""
    assert services.check()
    services.email.send_warning.assert_not_called()
    assert services.store.log_event.call_args.args[1:] == (
        "key_check",
        {"failed": [], "warnings": []},
    )
    assert services.waits == []


def test_rejected_gemini_key_is_named(services: Services) -> None:
    """AC-1."""
    services.model.invoke.side_effect = RuntimeError("API key not valid")
    assert not services.check()
    report = services.reported()
    assert "Gemini: RuntimeError: API key not valid" in report
    assert not any(f"{name}:" in report for name in NAMES if name != "Gemini")


def test_a_short_outage_is_not_reported(services: Services) -> None:
    services.model.invoke.side_effect = [RuntimeError("503"), "OK"]
    assert services.check() and services.waits == [5]


def test_an_expiring_token_warns_but_does_not_fail(services: Services) -> None:
    """FR-2."""
    services.expiry.return_value = "GITHUB_PAT expires in 9 day(s)"
    assert services.check()
    assert "expires in 9" in services.reported()


def test_an_app_with_too_much_access_is_reported(services: Services) -> None:
    """SPEC-002 AC-3."""
    services.github.reachable_repos.return_value = 4
    assert services.check()
    assert "can reach 4 repositories" in services.reported()


def test_no_key_value_is_ever_reported(services: Services) -> None:
    """AC-6."""
    secrets = SETTINGS.secret_values()
    leaky = RuntimeError(f"refused: {secrets}")
    services.model.invoke.side_effect = services.expiry.side_effect = leaky
    services.get.side_effect = services.smtp.side_effect = leaky
    assert not services.check()
    stored = str(services.store.method_calls)
    assert not any(s and (s in services.reported() or s in stored) for s in secrets)


def test_unsent_email_fails_the_job(services: Services) -> None:
    """AC-7: even for a warning."""
    services.expiry.return_value = "expires soon"
    services.email.send_warning.return_value = False
    assert not services.check()


def test_dead_database_is_still_emailed(services: Services) -> None:
    """NFR-2."""
    services.store.connect.side_effect = RuntimeError("no route")
    assert not services.check()
    assert "Database: RuntimeError: no route" in services.reported()


def test_keys_travel_in_headers_and_refusals_count(services: Services) -> None:
    refused = httpx.Response(403, request=httpx.Request("GET", "https://x.example"))
    services.get.side_effect = None
    services.get.return_value = refused
    assert not services.check()
    assert "Tavily: HTTPStatusError" in services.reported()
    assert "YouTube: HTTPStatusError" in services.reported()
    assert not any("made-up" in str(call.args) for call in services.get.call_args_list)


def test_optional_keys_may_be_missing(services: Services) -> None:
    bare = SETTINGS.model_copy(
        update={"tavily_api_key": "", "youtube_api_key": "", "smtp_user": ""}
    )
    assert key_check.run_key_check(bare, services.waits.append)
    services.get.assert_not_called()


SUNDAY, WEDNESDAY = (datetime(2026, 12, day, 8, tzinfo=UTC) for day in (27, 30))


@pytest.mark.parametrize(
    "mode,now,expected",
    [
        ("auto", WEDNESDAY, True),
        ("auto", SUNDAY, False),
        ("run", WEDNESDAY, False),
        ("check", SUNDAY, True),
    ],
)
def test_wednesday_only_checks(mode: str, now: datetime, expected: bool) -> None:
    """FR-1."""
    assert orchestrator.is_check_day(mode, now) is expected


@pytest.mark.parametrize("works,code", [(True, 0), (False, 1)])
def test_check_never_starts_a_run(works: bool, code: int) -> None:
    """AC-1, NFR-2."""
    settings = Settings(_env_file=None, run_mode="check")
    with (
        patch.object(orchestrator, "get_settings", return_value=settings),
        patch.object(orchestrator, "configure_logging"),
        patch.object(orchestrator, "run_key_check", return_value=works),
        patch.object(orchestrator, "Orchestrator", side_effect=AssertionError) as run,
    ):
        assert orchestrator.main() == code
    run.assert_not_called()


def test_a_read_only_github_sign_in_is_reported(services: Services) -> None:
    """G1: it reads the public repo, but Sunday's run could not publish."""
    services.github.missing_permissions.return_value = ["Pull requests (write)"]
    assert not services.check()
    assert "lacks: Pull requests (write)" in services.reported()


def test_used_up_search_credits_are_reported(services: Services) -> None:
    services.credits = {"usage": 1000, "limit": 1000}
    assert not services.check()
    assert "credits are used up" in services.reported()


def test_no_limit_means_credits_cannot_run_out(services: Services) -> None:
    services.credits = {"usage": 1000, "limit": None}  # type: ignore[dict-item]
    assert services.check()


def test_database_password_is_a_secret() -> None:
    """AC-6: a driver can quote part of a badly encoded address."""
    url = "postgresql://u:made%2Fup-password@db/x"
    secrets = Settings(_env_file=None, database_url=url).secret_values()
    assert {"made%2Fup-password", "made/up-password"} <= set(secrets)
    assert "postgres" not in Settings(_env_file=None).secret_values()

"""Signing in as a GitHub App, with the personal token as fallback (SPEC-002, FR-3)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from github import Auth
from github.Requester import Requester

from reposentinel.config.settings import Settings
from reposentinel.services import github_client
from reposentinel.services.github_client import connect
from reposentinel.services.preflight import validate_settings

URL = "https://github.com/o/hub"


@pytest.fixture(scope="module")
def private_key() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    ).decode()


def settings(**values: str) -> Settings:
    return Settings(_env_file=None, github_repo_url=URL, gemini_api_key="x", **values)  # type: ignore[arg-type]


class FakeGitHub:
    """Answers the requests PyGithub makes, and records who made them."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, Any]] = []
        self.issued = 0

    def __call__(self, requester: Requester, verb: str, url: str, *args: Any, **kw: Any) -> Any:
        sender = requester.auth.token if requester.auth else ""
        self.calls.append((verb, url, kw.get("input") or (args[2] if len(args) > 2 else None)))
        if url.endswith("/installation"):
            return {}, {"id": 42, "url": "/app/installations/42"}
        if url.endswith("/access_tokens"):
            self.issued += 1
            expires = datetime.now(UTC) + timedelta(hours=1)
            stamp = expires.strftime("%Y-%m-%dT%H:%M:%SZ")
            return {}, {"token": f"short-lived-{self.issued}", "expires_at": stamp}
        assert sender.startswith("short-lived"), f"{url} was asked for without an App token"
        if url == "/installation/repositories":
            return {}, {"total_count": 1}
        return {}, {"full_name": "o/hub", "url": "/repos/o/hub"}


@pytest.mark.parametrize("escaped", [False, True])
def test_app_uses_short_lived_tokens_with_few_permissions(private_key: str, escaped: bool) -> None:
    """AC-3."""
    key = private_key.replace("\n", "\\n") if escaped else private_key
    fake = FakeGitHub()
    with patch.object(
        Requester, "requestJsonAndCheck", lambda self, *a, **kw: fake(self, *a, **kw)
    ):
        client = connect(settings(github_app_id="7", github_app_private_key=key, github_pat="old"))
        assert client.repo.full_name == "o/hub"
        assert client.reachable_repos() == 1
        assert client.token_expiry() is None
    request = next(call for call in fake.calls if call[1].endswith("/access_tokens"))
    assert request[2]["permissions"] == {
        "contents": "write",
        "pull_requests": "write",
        "actions": "read",
        "metadata": "read",
    }


def test_personal_token_is_the_fallback() -> None:
    """AC-4."""
    with patch.object(github_client, "Github") as github:
        client = connect(settings(github_pat="personal"))
        assert client.repo is github.return_value.get_repo.return_value
    auth = github.call_args.kwargs["auth"]
    assert isinstance(auth, Auth.Token) and auth.token == "personal"
    assert client.reachable_repos() is None


def test_settings_accept_either_way_but_not_half_an_app() -> None:
    app = {"github_app_id": "7", "github_app_private_key": "k"}
    assert validate_settings(settings(**app)).ok
    assert validate_settings(settings(github_pat="p")).ok
    assert not validate_settings(settings()).ok
    half = validate_settings(settings(github_app_id="7", github_pat="p"))
    assert "only one of" in half.critical_errors[0]


def test_private_key_is_treated_as_a_secret() -> None:
    """AC-6."""
    made = settings(github_app_id="7", github_app_private_key="very-private")
    assert "very-private" in made.secret_values() and "very-private" not in repr(made)


@pytest.mark.parametrize(
    "refs,pulls,missing",
    [
        (422, 422, []),
        (403, 422, ["Contents (write)"]),
        (404, 403, ["Contents (write)", "Pull requests (write)"]),
    ],
)
def test_permissions_are_found_without_creating_anything(
    refs: int, pulls: int, missing: list[str]
) -> None:
    """SPEC-002 FR-1. The live answers were checked on 2026-12-23."""
    with patch.object(github_client, "Github") as github:
        client = connect(settings(github_pat="personal"))
        client.repo.url = "https://api.github.com/repos/o/hub"
        ask = github.return_value.get_repo.return_value.requester.requestJson
        ask.side_effect = [(refs, {}, ""), (pulls, {}, "")]
        assert client.missing_permissions() == missing
    assert all("no-such" in str(c) or "0123456789" in str(c) for c in ask.call_args_list)


def test_an_outage_is_not_mistaken_for_a_permission() -> None:
    with patch.object(github_client, "Github") as github:
        client = connect(settings(github_pat="personal"))
        ask = github.return_value.get_repo.return_value.requester.requestJson
        ask.return_value = (500, {}, "")
        with pytest.raises(RuntimeError, match="unexpected answer 500"):
            client.missing_permissions()

"""Tests for startup configuration validation (services/preflight.py).

These exist because the pipeline's actual failure mode for months was
never a crash — every misconfigured/rejected external call was individually
caught and logged as a per-query warning, so the run "succeeded" in a
degraded state and nobody noticed. `validate_settings` is the fail-fast
counter-measure: required config gaps must be loud at startup, before any
LLM/network budget is spent.
"""

from __future__ import annotations

from unittest.mock import MagicMock, PropertyMock

import pytest
from github import GithubException

from reposentinel.services.preflight import check_github_auth, validate_settings


class TestValidateSettings:
    def test_fully_configured_settings_is_ok_with_no_warnings(self, settings):
        report = validate_settings(settings)
        assert report.ok
        assert report.critical_errors == []
        assert report.warnings == []

    def test_missing_github_pat_is_critical(self, settings):
        settings.github_pat = ""
        report = validate_settings(settings)
        assert not report.ok
        assert any("github_pat" in e for e in report.critical_errors)

    def test_placeholder_repo_url_is_critical(self, settings):
        settings.github_repo_url = "https://github.com/yourusername/your-learning-repo"
        report = validate_settings(settings)
        assert not report.ok
        assert any("github_repo_url" in e for e in report.critical_errors)

    def test_missing_gemini_key_with_gemini_provider_is_critical(self, settings):
        settings.provider = "gemini"
        settings.gemini_api_key = ""
        report = validate_settings(settings)
        assert not report.ok
        assert any("gemini_api_key" in e for e in report.critical_errors)

    def test_missing_gemini_key_with_openai_provider_is_not_critical(self, settings):
        settings.provider = "openai"
        settings.gemini_api_key = ""
        report = validate_settings(settings)
        assert report.ok

    def test_missing_database_url_is_critical(self, settings):
        settings.database_url = ""
        report = validate_settings(settings)
        assert not report.ok
        assert any("database_url" in e for e in report.critical_errors)

    def test_missing_youtube_key_is_a_warning_not_critical(self, settings):
        settings.youtube_api_key = ""
        report = validate_settings(settings)
        assert report.ok
        assert any("youtube_api_key" in w for w in report.warnings)

    def test_missing_tavily_key_is_a_warning_not_critical(self, settings):
        settings.tavily_api_key = ""
        report = validate_settings(settings)
        assert report.ok
        assert any("tavily_api_key" in w for w in report.warnings)

    def test_placeholder_recipient_email_is_a_warning_not_critical(self, settings):
        settings.recipient_email = "admin@example.com"
        report = validate_settings(settings)
        assert report.ok
        assert any("recipient_email" in w for w in report.warnings)

    def test_multiple_critical_errors_are_all_collected(self, settings):
        settings.github_pat = ""
        settings.database_url = ""
        report = validate_settings(settings)
        assert not report.ok
        assert len(report.critical_errors) == 2


class TestCheckGithubAuth:
    """Regression coverage for the actual cause of the 2026-08-02 and
    2026-08-09 production failures: an expired/rotated GITHUB_PAT surfacing
    as a raw BadCredentialsException three pipeline stages deep inside
    repo_analyst instead of a clear startup error.
    """

    def test_passes_silently_when_credentials_are_valid(self):
        gh_client = MagicMock()
        gh_client.repo = MagicMock()
        check_github_auth(gh_client)  # must not raise

    def test_raises_clear_runtime_error_on_bad_credentials(self):
        gh_client = MagicMock()
        type(gh_client).repo = PropertyMock(
            side_effect=GithubException(401, {"message": "Bad credentials"}, {})
        )
        with pytest.raises(RuntimeError, match="GitHub authentication failed"):
            check_github_auth(gh_client)

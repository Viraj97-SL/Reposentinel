"""Application settings loaded from environment variables / .env file."""

from __future__ import annotations

from typing import Literal, Self
from urllib.parse import unquote, urlsplit

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_MIN_SECRET_LENGTH = 8


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        # An error about two settings would otherwise print all of them, keys included.
        hide_input_in_errors=True,
    )

    # Pipeline. "auto" only checks the keys on a Wednesday, and runs on other days.
    run_mode: Literal["auto", "run", "check"] = "auto"
    global_timeout_minutes: int = 45
    max_retries: int = 2
    quality_threshold: int = 75

    # "v1" writes loose files; "v2" writes curriculum lessons (SPEC-001).
    workflow_version: Literal["v1", "v2"] = "v2"
    lesson_token_limit: int = 400_000
    # v2 only. "report" lists outdated code in the run email; "fix" also gives a broken
    # lesson the weekly slot (SPEC-004).
    outdated_lessons: Literal["off", "report", "fix"] = "report"
    # v2 only. "report" lists merged lessons to check again in the run email; "fix" also
    # gives one the weekly slot, at most once in four weeks (SPEC-006).
    lesson_recheck: Literal["off", "report", "fix"] = "report"
    # v2 only. "on" plans the next lesson on a Wednesday that RUN_MODE=auto starts, and lets the
    # owner reject or narrow it (SPEC-006). Needs MEMORY_ENABLED.
    lesson_plan: Literal["off", "on"] = "on"
    # v2 only. "claims" checks a lesson claim by claim (SPEC-005, ADR-0005).
    lesson_reviewer: Literal["scores", "claims"] = "scores"
    # Set by Railway on each deployment, and stored with every model call (SPEC-005).
    railway_git_commit_sha: str = ""
    # v2 only. "on" checks the claims of a lesson that the "scores" reviewer passed, and lists
    # the doubts in the pull request. It never stops a lesson (SPEC-005, FR-16).
    claim_advice: Literal["off", "on"] = "on"
    # v2 only. "on" tests the claims that the "claims" reviewer found (SPEC-005, ADR-0007).
    claim_tests: Literal["off", "on"] = "off"

    # Repository
    github_repo_url: str = "https://github.com/yourusername/your-learning-repo"
    target_branch: str = "main"
    github_pat: str = Field(default="", repr=False)
    # A GitHub App replaces the token, which expires (ADR-0003). Set both or neither.
    github_app_id: str = ""
    github_app_private_key: str = Field(default="", repr=False)

    # Search
    tavily_api_key: str = Field(default="", repr=False)
    youtube_api_key: str = Field(default="", repr=False)
    max_results_per_source: int = 5
    relevance_threshold: float = 0.7
    max_topics_per_run: int = 5

    # Email / SMTP
    smtp_host: str = "localhost"
    smtp_port: int = 1025
    smtp_user: str = ""
    smtp_password: str = Field(default="", repr=False)
    recipient_email: str = "admin@example.com"
    approval_ttl_hours: int = 72

    # LLM
    provider: str = "gemini"
    model_name: str = "gemini-3.8-flash"
    gemini_api_key: str = Field(default="", repr=False)
    openai_api_key: str = Field(default="", repr=False)
    temperature: float = 0.0
    max_tokens_per_call: int = 4096
    token_budget_per_run: int = 100_000

    # Database
    database_url: str = Field(
        default="postgresql://postgres:postgres@localhost:5432/reposentinel", repr=False
    )

    # Approval / monitoring API
    api_base_url: str = "https://generous-motivation-production.up.railway.app"
    api_auth_token: str = Field(default="", repr=False)

    # Memory & self-improvement
    memory_enabled: bool = True
    synthesis_max_tokens: int = 8192  # higher headroom for in-place merge prompts
    log_retention_days: int = 90
    search_retention_days: int = 30

    @model_validator(mode="after")
    def _claim_tests_need_claims(self) -> Self:
        if self.claim_tests == "on" and self.lesson_reviewer != "claims":
            raise ValueError("CLAIM_TESTS=on needs LESSON_REVIEWER=claims, which finds the claims")
        return self

    def secret_values(self) -> list[str]:
        """Every configured credential, for exact-match log redaction."""
        return [
            self.github_pat,
            self.github_app_private_key,
            self.tavily_api_key,
            self.youtube_api_key,
            self.smtp_password,
            self.gemini_api_key,
            self.openai_api_key,
            self.api_auth_token,
            *self._database_passwords(),
        ]

    def _database_passwords(self) -> set[str]:
        """As written in the URL and decoded. Short ones are ordinary words in logs."""
        try:
            password = urlsplit(self.database_url).password or ""
        except ValueError:
            return set()
        return {p for p in (password, unquote(password)) if len(p) > _MIN_SECRET_LENGTH}

    @property
    def code_version(self) -> str:
        return self.railway_git_commit_sha or "unknown"

    @property
    def uses_lesson_plans(self) -> bool:
        return self.lesson_plan == "on" and self.workflow_version == "v2" and self.memory_enabled

    @property
    def uses_github_app(self) -> bool:
        return bool(self.github_app_id and self.github_app_private_key)

    @property
    def github_repo_name(self) -> str:
        """Extract 'owner/repo' from the full GitHub URL."""
        parts = self.github_repo_url.rstrip("/").removesuffix(".git").split("/")
        return f"{parts[-2]}/{parts[-1]}"


_settings: Settings | None = None


def get_settings() -> Settings:
    """Return a cached Settings singleton."""
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings

"""Application settings loaded from environment variables / .env file."""

from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Pipeline
    global_timeout_minutes: int = 45
    max_retries: int = 2
    quality_threshold: int = 75

    # Repository
    github_repo_url: str = "https://github.com/yourusername/your-learning-repo"
    target_branch: str = "main"
    github_pat: str = ""

    # Search
    tavily_api_key: str = ""
    youtube_api_key: str = ""
    max_results_per_source: int = 5
    relevance_threshold: float = 0.7

    # Email / SMTP
    smtp_host: str = "localhost"
    smtp_port: int = 1025
    smtp_user: str = ""
    smtp_password: str = ""
    recipient_email: str = "admin@example.com"
    approval_ttl_hours: int = 72

    # LLM
    provider: str = "gemini"
    model_name: str = "gemini-3.5-flash"
    gemini_api_key: str = ""
    temperature: float = 0.0
    max_tokens_per_call: int = 4096
    token_budget_per_run: int = 100_000

    # Database
    database_url: str = "postgresql://postgres:postgres@localhost:5432/reposentinel"

    # Memory & self-improvement
    memory_enabled: bool = True
    synthesis_max_tokens: int = 8192  # higher headroom for in-place merge prompts
    log_retention_days: int = 90
    search_retention_days: int = 30

    @property
    def github_repo_name(self) -> str:
        """Extract 'owner/repo' from the full GitHub URL."""
        parts = self.github_repo_url.rstrip("/").split("/")
        return f"{parts[-2]}/{parts[-1]}"


_settings: Settings | None = None


def get_settings() -> Settings:
    """Return a cached Settings singleton."""
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings

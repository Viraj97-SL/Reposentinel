"""GitHub API wrapper built on PyGithub."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from github import Auth, Github, GithubException, GithubIntegration, UnknownObjectException
from github.Repository import Repository

from reposentinel.config.settings import Settings
from reposentinel.utils.logging import get_logger

log = get_logger(__name__)


_NO_SUCH_COMMIT = "0123456789" * 4
_UNPROCESSABLE = 422
# Nothing else is asked for, even if the App was given more.
_APP_PERMISSIONS = {
    "contents": "write",
    "pull_requests": "write",
    "actions": "read",
    "metadata": "read",
}


def connect(settings: Settings) -> GitHubClient:
    """Sign in as the GitHub App if it is set up, otherwise with the personal token."""
    app = None
    if settings.uses_github_app:
        # Some dashboards store line breaks as the two characters "\\n".
        key = settings.github_app_private_key.replace("\\n", "\n")
        app = Auth.AppAuth(settings.github_app_id, key)
    return GitHubClient(settings.github_pat, settings.github_repo_url, app)


class GitHubClient:
    """Thin, retry-aware wrapper around PyGithub for repo operations."""

    def __init__(self, token: str, repo_url: str, app: Auth.AppAuth | None = None) -> None:
        self._token = token
        self._app = app
        self._client: Github | None = None
        parts = repo_url.rstrip("/").removesuffix(".git").split("/")
        self._repo_name = f"{parts[-2]}/{parts[-1]}"
        self._repo: Repository | None = None

    @property
    def repo(self) -> Repository:
        if self._repo is None:
            self._repo = self._github().get_repo(self._repo_name)
            log.info("github.repo_loaded", repo=self._repo_name, app=self._app is not None)
        return self._repo

    def _github(self) -> Github:
        if self._client is None:
            self._client = Github(auth=self._auth(), per_page=100, timeout=30)
        return self._client

    def _auth(self) -> Auth.Auth:
        """An App token lasts an hour, and PyGithub renews it when needed."""
        if self._app is None:
            return Auth.Token(self._token)
        owner, name = self._repo_name.split("/")
        installation = GithubIntegration(auth=self._app).get_repo_installation(owner, name)
        return Auth.AppInstallationAuth(self._app, installation.id, _APP_PERMISSIONS)

    def reachable_repos(self) -> int | None:
        """How many repositories the App can reach, or None for a personal token."""
        if self._app is None:
            return None
        _, data = self.repo.requester.requestJsonAndCheck("GET", "/installation/repositories")
        return int(data["total_count"])

    def missing_permissions(self) -> list[str]:
        """What publishing needs and this sign-in lacks, found without creating anything.

        Any token can read a public repository, so reading proves little. These requests
        name things that do not exist: 422 means GitHub would have allowed a real one.
        """
        probes = {
            "Contents (write)": (
                f"{self.repo.url}/git/refs",
                {"ref": "refs/heads/reposentinel/permission-check", "sha": _NO_SUCH_COMMIT},
            ),
            "Pull requests (write)": (
                f"{self.repo.url}/pulls",
                {
                    "title": "permission check",
                    "head": "reposentinel/no-such-branch",
                    "base": self.repo.default_branch,
                },
            ),
        }
        missing = []
        for name, (url, body) in probes.items():
            status, _, _ = self.repo.requester.requestJson("POST", url, input=body)
            if status in (401, 403, 404):
                missing.append(name)
            elif status != _UNPROCESSABLE:
                raise RuntimeError(f"unexpected answer {status} while checking {name}")
        return missing

    def token_expiry(self) -> datetime | None:
        """When the PAT expires, or None if GitHub did not say (no expiry set)."""
        raw = self.repo.raw_headers.get("github-authentication-token-expiration")
        if not isinstance(raw, str):
            return None
        for fmt in ("%Y-%m-%d %H:%M:%S %Z", "%Y-%m-%d %H:%M:%S %z"):
            try:
                parsed = datetime.strptime(raw, fmt)
            except ValueError:
                continue
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        log.warning("github.unparsed_token_expiry", raw=raw)
        return None

    # ------------------------------------------------------------------
    # Read operations
    # ------------------------------------------------------------------

    def get_repo_tree(self, branch: str = "main") -> list[dict[str, Any]]:
        """Return the full repo file tree as a list of dicts."""
        try:
            tree = self.repo.get_git_tree(branch, recursive=True)
            return [
                {
                    "path": item.path,
                    "type": item.type,  # "blob" | "tree"
                    "size": item.size,
                    "sha": item.sha,
                }
                for item in tree.tree
            ]
        except GithubException as exc:
            log.error("github.get_tree_failed", error=str(exc))
            raise

    def get_latest_commit_sha(self, branch: str = "main") -> str:
        return self.repo.get_branch(branch).commit.sha

    def get_file_content(self, path: str, branch: str = "main") -> str | None:
        """Fetch a single file's decoded text content. Returns None if not found.

        Only a real 404 means "not found". Any other API error propagates:
        treating a timeout or 5xx as a missing file would make the synthesis
        step regenerate -- and overwrite -- a file that actually exists.
        """
        try:
            content_file = self.repo.get_contents(path, ref=branch)
            if isinstance(content_file, list):
                return None
            return content_file.decoded_content.decode("utf-8")
        except UnknownObjectException:
            return None

    def get_file_last_modified(self, path: str, branch: str = "main") -> str | None:
        """Return the ISO date of the last commit that touched *path*."""
        try:
            commits = self.repo.get_commits(sha=branch, path=path)
            first = next(iter(commits), None)
            if first and first.commit.author.date:
                return first.commit.author.date.isoformat()
        except GithubException:
            pass
        return None

    # ------------------------------------------------------------------
    # Write operations
    # ------------------------------------------------------------------

    def create_branch(self, branch_name: str, from_branch: str = "main") -> bool:
        """Create *branch_name* off *from_branch*. Returns True on success."""
        try:
            base_sha = self.repo.get_branch(from_branch).commit.sha
            self.repo.create_git_ref(f"refs/heads/{branch_name}", base_sha)
            log.info("github.branch_created", branch=branch_name)
            return True
        except GithubException as exc:
            log.error("github.create_branch_failed", branch=branch_name, error=str(exc))
            raise

    def create_or_update_file(
        self,
        path: str,
        content: str,
        message: str,
        branch: str,
    ) -> str:
        """Create or update a file. Returns the resulting commit SHA."""
        try:
            existing = self.repo.get_contents(path, ref=branch)
            if isinstance(existing, list):
                raise ValueError(f"{path!r} resolved to a directory")
            result = self.repo.update_file(path, message, content, existing.sha, branch=branch)
        except UnknownObjectException:
            result = self.repo.create_file(path, message, content, branch=branch)
        sha: str = result["commit"].sha
        log.info("github.file_committed", path=path, sha=sha[:8])
        return sha

    def create_pull_request(
        self,
        title: str,
        body: str,
        head: str,
        base: str,
    ) -> str:
        """Open a PR and return its HTML URL."""
        pr = self.repo.create_pull(title=title, body=body, head=head, base=base)
        log.info("github.pr_created", pr=pr.number, url=pr.html_url)
        return pr.html_url

    def search_repositories(self, query: str, max_results: int = 5) -> list[dict[str, Any]]:
        """Search public GitHub repositories matching *query*."""
        try:
            results = self._github().search_repositories(query=query, sort="stars", order="desc")
            items = []
            # `results[:max_results]` looked equivalent but isn't: PaginatedList
            # slicing fetches pages lazily and indexes into them internally, and
            # when the search returns fewer results than max_results the last
            # page fetch can come up short, raising a bare IndexError from deep
            # inside PyGithub — not a GithubException, so it skipped the except
            # below entirely and silently killed every single GitHub search for
            # months (content_scout.github_search_failed / "list index out of
            # range", every query, every run). Manual bounded iteration has no
            # such edge case: it just stops early if the iterator runs dry.
            for i, repo in enumerate(results):
                if i >= max_results:
                    break
                items.append(
                    {
                        "title": repo.full_name,
                        "url": repo.html_url,
                        "description": repo.description or "",
                        "stars": repo.stargazers_count,
                        "updated": repo.updated_at.isoformat() if repo.updated_at else None,
                    }
                )
            return items
        except GithubException as exc:
            log.warning("github.search_failed", query=query, error=str(exc))
            return []

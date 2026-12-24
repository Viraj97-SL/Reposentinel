"""Publish a lesson as one commit on a draft PR (FR-5, FR-13; ADR-0002).

Nothing here can merge: a person does that. Every write is limited to approved
lesson folders and index files, and to the bot's own ``reposentinel/`` branches.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from itertools import islice

import requests
from github import GithubException, InputGitTreeElement, UnknownObjectException
from github.File import File
from github.GitCommit import GitCommit
from github.PullRequest import PullRequest
from github.Repository import Repository

from reposentinel.curriculum.models import Curriculum, LessonFormat, PlacedOrder
from reposentinel.curriculum.outdated import Finding
from reposentinel.curriculum.placement import is_approved_path
from reposentinel.lessons.models import (
    ExecutionReport,
    LessonStoppedError,
    ResearchNotes,
    ReviewReport,
)
from reposentinel.schemas.core import LLMUsage
from reposentinel.utils.logging import get_logger
from reposentinel.utils.redact import redact

log = get_logger(__name__)

BRANCH_PREFIX = "reposentinel/"
_BRANCH_RE = re.compile(r"reposentinel/[A-Za-z0-9_-]+(?:[./][A-Za-z0-9_-]+)*")
_SHARED_FILES = ("PROGRESS.md", "CHANGELOG.md", "requirements.txt", ".mkdocs/mkdocs.yml")
# Anyone can open a pull request from a fork, so what forks reserve is bounded: at most
# 10 x 3 lesson paths, about a quarter of today's 113 lessons. The oldest count, so new
# ones cannot push out an honest one. One page of files is one request.
MAX_FORK_PRS = 10
MAX_FORK_PATHS = 3
MAX_FORK_FILES = 100
# GitHub refuses a description over 65,536 characters. The rest is for a failure block.
MAX_BODY_CHARS = 60_000
_SHORTENED = "\n\n(This section was shortened: the description was too long for GitHub.)"
_FAIL_START = "<!-- reposentinel:failure -->"
_FAIL_END = "<!-- /reposentinel:failure -->"
_FAILURE_BLOCK = re.compile(rf"\n*{_FAIL_START}.*?{_FAIL_END}", re.DOTALL)
_SOURCE_URL = re.compile(r"https://[^\s<>()\[\]`|@]+")
_RUN_URL = re.compile(r"https://github\.com/[\w./-]+")
# After each of these, a zero-width space stops GitHub acting on the text.
_BREAK_RE = re.compile(r"(?i)@|#|:(?=//)|<!(?=--)|\bGH(?=-\d)")


@contextmanager
def _github(action: str) -> Iterator[None]:
    """Turn API and network errors into a recorded stop reason (NFR-3)."""
    try:
        yield
    except (GithubException, requests.RequestException, OSError) as exc:
        raise LessonStoppedError(redact(f"GitHub failed to {action}: {exc}")) from exc


class DraftPR:
    """Create and update the bot's draft pull requests."""

    def __init__(self, repo: Repository, base_branch: str, curriculum: Curriculum) -> None:
        self._repo = repo
        self._base = base_branch
        self._curriculum = curriculum
        homes = curriculum.homes
        self._index_files = frozenset(_SHARED_FILES).union(*(h.index_files for h in homes))

    def is_allowed(self, path: str) -> bool:
        """True for an index file, or a lesson directly inside an approved home."""
        return path in self._index_files or is_approved_path(path, self._curriculum)

    def open_paths(self) -> frozenset[str]:
        """Files that open pull requests change, whoever opened them, so none is done twice.

        A fork reserves only a few lesson paths: anyone can open one (SPEC-005 FR-7).
        """
        paths: set[str] = set()
        with _github("list open pull requests"):
            same_repo, forks = self._open_prs()
            for pr in same_repo:
                paths.update(_reserve(pr, _changed_paths(pr.get_files()), fork=False))
            for pr in forks[:MAX_FORK_PRS]:
                paths.update(_reserve(pr, self._fork_paths(pr), fork=True))
        if ignored := forks[MAX_FORK_PRS:]:
            log.warning("open_pr.forks_ignored", count=len(ignored), first=ignored[0].number)
        return frozenset(paths)

    def open_lessons(self) -> dict[str, str | None]:
        """New lessons in open pull requests; ``None`` for one that cannot be read.

        Both the names and the texts reach prompts, so forks are left out entirely.
        """
        waiting: dict[str, str | None] = {}
        with _github("read the lessons in open pull requests"):
            same_repo, _ = self._open_prs()
            for pr in same_repo:
                for file in pr.get_files():
                    is_lesson = is_approved_path(file.filename, self._curriculum)
                    if file.status == "added" and is_lesson:
                        waiting[file.filename] = self._read(file.filename, pr.head.sha)
        return waiting

    def _open_prs(self) -> tuple[list[PullRequest], list[PullRequest]]:
        """Open pull requests, oldest first: from this repository, and from forks."""
        same_repo: list[PullRequest] = []
        forks: list[PullRequest] = []
        for pr in self._repo.get_pulls(state="open", sort="created", direction="asc"):
            (same_repo if self._is_same_repo(pr) else forks).append(pr)
        return same_repo, forks

    def _fork_paths(self, pr: PullRequest) -> list[str]:
        """The first lesson paths of a fork. One that GitHub cannot list must not stop a run."""
        try:
            changed = _changed_paths(islice(pr.get_files(), MAX_FORK_FILES))
        except (GithubException, requests.RequestException) as exc:
            log.warning("open_pr.fork_unreadable", number=pr.number, error=redact(str(exc)))
            return []
        lessons = [path for path in changed if is_approved_path(path, self._curriculum)]
        return lessons[:MAX_FORK_PATHS]

    def _read(self, path: str, ref: str) -> str | None:
        found = self._repo.get_contents(path, ref=ref)
        # GitHub sends no content for a file over 1 MB.
        if isinstance(found, list) or found.encoding != "base64":
            return None
        try:
            return found.decoded_content.decode("utf-8")
        except UnicodeDecodeError:
            return None

    def publish(
        self, files: Mapping[str, str], base_sha: str, title: str, body: str, branch: str
    ) -> int:
        """Commit *files* once on a new *branch* and open a draft PR."""
        self._check_paths(files)
        if not _BRANCH_RE.fullmatch(branch):
            raise LessonStoppedError(f"branch name not allowed: {branch!r}")
        title = _safe_title(title)
        with _github("create the branch"):
            head = self._repo.get_branch(self._base).commit.sha
            if head != base_sha:
                self._check_unchanged(files, base_sha, head)
            commit = self._commit(files, head, title)
            ref = self._repo.create_git_ref(f"refs/heads/{branch}", commit.sha)
        try:
            pr = self._repo.create_pull(
                base=self._base, head=branch, title=title, body=redact(body), draft=True
            )
        except Exception as exc:  # any failure must not leave an orphan branch
            with _github(f"delete the orphan branch {branch}"):
                ref.delete()
            raise LessonStoppedError(redact(f"could not open the draft PR: {exc}")) from exc
        log.info("draft_pr.opened", number=pr.number, branch=branch, files=len(files))
        return pr.number

    def amend(
        self, pr_number: int, files: Mapping[str, str], expected_head: str, base_sha: str
    ) -> str:
        """Add a commit to the PR's branch, fast-forward only. Returns its SHA.

        Stops if the branch is not at *expected_head* (a person has pushed to it), or if
        the base branch changed one of *files* after *base_sha*, which they are based on.
        """
        self._check_paths(files)
        pr = self._our_pr(pr_number)
        with _github("update the branch"):
            base = self._repo.get_branch(self._base).commit.sha
            if base != base_sha:
                self._check_unchanged(files, base_sha, base)
            ref = self._repo.get_git_ref(f"heads/{pr.head.ref}")
            if ref.object.sha != expected_head:
                raise LessonStoppedError(f"PR #{pr_number} was changed by someone else")
            commit = self._commit(files, ref.object.sha, "fix: repair lesson")
            ref.edit(commit.sha, force=False)
        return commit.sha

    def head_sha(self, pr_number: int) -> str:
        pr = self._our_pr(pr_number)
        with _github("read the pull request"):
            return pr.head.sha

    def update_body(self, pr_number: int, body: str) -> None:
        """Replace the description. This starts no notebook run; the next commit does."""
        pr = self._our_pr(pr_number)
        with _github("update the description"):
            pr.edit(body=redact(body))

    def mark_ready(self, pr_number: int, body: str | None = None) -> None:
        """Ask for review, optionally replacing the body with the final evidence."""
        pr = self._our_pr(pr_number)
        with _github("mark the pull request ready"):
            if body is not None:
                pr.edit(body=redact(body))
            if pr.draft:
                pr.mark_ready_for_review()

    def mark_failed(self, pr_number: int, reason: str, body: str | None = None) -> None:
        """Keep the PR a draft and record why, below *body* or the current text."""
        pr = self._our_pr(pr_number)
        block = (
            f"{_FAIL_START}\n## Failed\n\n{_code(reason, 2000)}\n\n"
            f"This PR stays a draft. Do not merge it as it is.\n{_FAIL_END}"
        )
        with _github("mark the pull request failed"):
            kept = _FAILURE_BLOCK.sub("", redact(body) if body else pr.body or "").rstrip()
            kept = _fit([kept])
            pr.edit(body=f"{kept}\n\n{block}".lstrip())
            if not pr.draft:
                pr.convert_to_draft()

    def _is_ours(self, pr: PullRequest) -> bool:
        """The bot's own pull requests, the only ones it may change."""
        return pr.head.ref.startswith(BRANCH_PREFIX) and self._is_same_repo(pr)

    def _is_same_repo(self, pr: PullRequest) -> bool:
        """False for a fork, also one that was deleted since (it has no repository)."""
        repo = pr.head.repo
        return repo is not None and repo.full_name == self._repo.full_name

    def _our_pr(self, pr_number: int) -> PullRequest:
        with _github("read the pull request"):
            pr = self._repo.get_pull(pr_number)
            if pr.state != "open" or not self._is_ours(pr):
                raise LessonStoppedError(f"PR #{pr_number} is not an open RepoSentinel PR")
        return pr

    def _check_paths(self, files: Mapping[str, str]) -> None:
        if not files:
            raise LessonStoppedError("there are no files to publish")
        refused = sorted(path for path in files if not self.is_allowed(path))
        if refused:
            raise LessonStoppedError(f"paths not allowed: {', '.join(map(repr, refused))}")

    def _blob_sha(self, path: str, ref: str) -> str | None:
        try:
            content = self._repo.get_contents(path, ref=ref)
        except UnknownObjectException:
            return None
        if isinstance(content, list):
            raise LessonStoppedError(f"{path} is a folder on the base branch")
        return content.sha

    def _check_unchanged(self, files: Mapping[str, str], old: str, new: str) -> None:
        changed = [p for p in files if self._blob_sha(p, old) != self._blob_sha(p, new)]
        if changed:
            raise LessonStoppedError(
                f"these files changed on {self._base} during the run: {', '.join(changed)}"
            )

    def _commit(self, files: Mapping[str, str], parent_sha: str, message: str) -> GitCommit:
        parent = self._repo.get_git_commit(parent_sha)
        elements = [
            InputGitTreeElement(
                path, "100644", "blob", sha=self._repo.create_git_blob(text, "utf-8").sha
            )
            for path, text in files.items()
        ]
        tree = self._repo.create_git_tree(elements, base_tree=parent.tree)
        return self._repo.create_git_commit(message, tree, [parent])


def _changed_paths(files: Iterable[File]) -> list[str]:
    """Every path that *files* touch, with the old name of a renamed one."""
    names = (name for file in files for name in (file.filename, file.previous_filename))
    return [name for name in names if isinstance(name, str)]


def _reserve(pr: PullRequest, paths: list[str], *, fork: bool) -> list[str]:
    """Log who holds *paths*, so that an abandoned pull request can be found."""
    if paths:
        log.info("open_pr.reserves", number=pr.number, fork=fork, paths=paths)
    return paths


def _defuse(text: str) -> str:
    """Break @mentions, issue references, links and markers with a zero-width space."""
    text = " ".join("".join(c if c.isprintable() else " " for c in redact(text)).split())
    return _BREAK_RE.sub(lambda m: m.group() + "\u200b", text)


def _safe_title(title: str) -> str:
    return _defuse(title)[:120] or "RepoSentinel lesson"


def _code(text: str, limit: int = 300) -> str:
    """Untrusted text as a code span: GitHub renders no link, HTML or mention in it."""
    cleaned = _defuse(text[:limit]).replace("`", "'").replace("|", "\\|")
    span = f"`{cleaned or '-'}`"
    # Masking runs again on the whole text and can take a closing backtick for a part of a
    # secret. Markdown drops one space on each side.
    return span if redact(span) == span else f"` {cleaned} `"


def _link(url: str) -> str:
    return f"<{url}>" if _SOURCE_URL.fullmatch(url) else _code(url)


def _fit(sections: Sequence[str]) -> str:
    """*sections* as one text. If it is too long, the longest lose lines at their end."""
    parts = [section for section in sections if section]
    while (excess := len("\n\n".join(parts)) - MAX_BODY_CHARS) > 0:
        longest = max(range(len(parts)), key=lambda n: len(parts[n]))
        text = parts[longest].removesuffix(_SHORTENED)
        cut = text[: max(0, len(text) - excess - len(_SHORTENED))]
        parts[longest] = cut.rpartition("\n")[0].rstrip() + _SHORTENED
    return "\n\n".join(parts)


def build_body(
    placed: PlacedOrder,
    notes: ResearchNotes,
    review: ReviewReport,
    report: ExecutionReport | None,
    usage: LLMUsage,
    untested_notes: Sequence[str] = (),
    new_packages: Sequence[str] = (),
    fixes: Sequence[Finding] = (),
    first: str = "",
    claim_tests: str = "",
) -> str:
    """The PR description. *first* says what to check, *claim_tests* how the claims did."""
    sections = (
        first,
        _why(placed),
        _fixes(fixes),
        _sources(notes),
        _scores(review),
        _run_result(report, untested_notes, placed.format),
        claim_tests,
        _packages(new_packages),
        f"## Cost\n\n{usage.total_tokens:,} tokens, about ${usage.cost_usd:.2f}",
        "Opened by RepoSentinel. A person reviews and merges; nothing merges by itself.",
    )
    return _fit([redact(section) for section in sections])


def _fixes(findings: Sequence[Finding]) -> str:
    if not findings:
        return ""
    rows = [
        f"| {f.where} | {_code(f.name)} | {_code(f.replacement)} | <{f.source}> | {f.checked} |"
        for f in findings
    ]
    head = ["| Where | Old | Replacement | Source | Checked |", "|---|---|---|---|---|"]
    return "\n".join(["## Outdated code fixed", "", *head, *rows])


def _packages(names: Sequence[str]) -> str:
    if not names:
        return ""
    lines = [
        "## New packages: check each one before merging",
        "",
        "Readers will install these. Make sure each is the real project on PyPI.",
        "",
    ]
    return "\n".join([*lines, *(f"- {_code(name)}" for name in names)])


def _why(placed: PlacedOrder) -> str:
    order = placed.order
    lines = [
        "## Why",
        "",
        f"- Change: {order.operation.value} {_code(placed.path)}",
        f"- Title: {_code(order.title)}",
        f"- Reason: {_code(order.rationale, 1000)}",
    ]
    if placed.note:
        lines.append(f"- Placement: {_code(placed.note)}")
    return "\n".join(lines)


def _sources(notes: ResearchNotes) -> str:
    def line(url: str, title: str) -> str:
        count = sum(claim.source_url == url for claim in notes.claims)
        return f"- {_link(url)} {_code(title)} ({count} claims)"

    lines = ["## Sources", "", *(line(s.url, s.title) for s in notes.sources)]
    if notes.official:
        lines += ["", "Official documentation, with the newest release on that day:"]
    lines += [
        f"- {_code(page.technology)} version {_code(page.version)}, "
        f"checked {page.checked}: {_link(page.url)}"
        for page in notes.official
    ]
    return "\n".join(lines)


def _scores(review: ReviewReport) -> str:
    lines = [f"## Review: {'passed' if review.passed else 'did not pass'}"]
    if review.is_scored:
        names = ("accuracy", "depth", "teaching", "grounding")
        rows = [f"| {name.capitalize()} | {getattr(review, name)} |" for name in names]
        lines += ["", "| Score (1 to 5) | |", "|---|---|", *rows]
    if review.issues:
        issues = (f"- {i.severity}: {_code(i.location)} {_code(i.problem)}" for i in review.issues)
        lines += ["", *issues]
    return "\n".join(lines)


def _run_result(
    report: ExecutionReport | None, untested_notes: Sequence[str], lesson_format: LessonFormat
) -> str:
    lines = ["## Run result", ""]
    if lesson_format is LessonFormat.MARKDOWN:
        lines.append("This lesson is a Markdown page, so there is no notebook to run.")
    elif report is None:
        lines.append("pending: the notebook has not finished running.")
    else:
        lines.append(f"**{report.outcome.value}**")
        if report.run_url and _RUN_URL.fullmatch(report.run_url):
            lines.append(f"- Run: <{report.run_url}>")
        if report.failed_cell is not None:
            lines.append(f"- Failed cell: {report.failed_cell}")
        if report.skipped_cells:
            cells = ", ".join(map(str, report.skipped_cells))
            lines.append(f"- Cells not fully tested: {cells}")
        if report.error:
            lines.append(f"- Detail: {_code(report.error, 2000)}")
    if untested_notes:
        lines += ["", "Not fully tested (stated by the author):"]
        lines += [f"- {_code(note)}" for note in untested_notes]
    return "\n".join(lines)

"""What a person changed in a lesson before merging it (SPEC-006, FR-1, FR-2)."""

from __future__ import annotations

import base64
import re
from collections.abc import Sequence
from datetime import datetime
from difflib import SequenceMatcher
from enum import StrEnum
from itertools import zip_longest
from typing import Literal

from github import UnknownObjectException
from github.PullRequest import PullRequest
from github.Repository import Repository

from reposentinel.curriculum.models import Frozen
from reposentinel.lessons.draft_pr import BRANCH_PREFIX
from reposentinel.lessons.models import Cell, LessonStoppedError
from reposentinel.lessons.notebook_edit import markdown_headings, read_cells
from reposentinel.utils.untrusted import clean_text

_WRITE_ACCESS = {"admin", "maintain", "write"}
# A notebook with saved outputs can be large. The lesson reader has the same limit.
_MAX_FILE_BYTES = 5_000_000
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,}")


class CorrectionStatus(StrEnum):
    CORRECTED = "corrected"
    UNCHANGED = "no correction"
    # Nothing is stored from it, and trying again would not help.
    SKIPPED = "skipped"


class CellChange(Frozen):
    """One changed notebook cell, or one changed section of a page."""

    kind: Literal["markdown", "code"]
    # None: the cell was added.
    before: str | None
    # None: the cell was removed.
    after: str | None


class Correction(Frozen):
    status: CorrectionStatus
    reason: str | None = None
    merge_commit: str | None = None
    merged_at: datetime | None = None
    changes: tuple[CellChange, ...] = ()


class CorrectionReadError(RuntimeError):
    """GitHub did not give an answer this time. A later run tries again."""


def _skipped(reason: str) -> Correction:
    return Correction(status=CorrectionStatus.SKIPPED, reason=reason)


def lesson_cells(content: str, path: str) -> tuple[Cell, ...]:
    """The cells of a notebook, or a page cut before each heading."""
    if path.endswith(".ipynb"):
        return read_cells(content)
    headings = [line for _, line in markdown_headings(content)]
    sections: list[list[str]] = [[]]
    for line in content.split("\n"):
        if headings and line.rstrip() == headings[0]:
            headings.pop(0)
            sections.append([])
        sections[-1].append(line)
    texts = ("\n".join(lines) for lines in sections)
    return tuple(Cell(kind="markdown", source=text) for text in texts if text.strip())


def _plain(cell: Cell) -> tuple[Literal["markdown", "code"], str]:
    """Without what no reader sees: line endings, trailing spaces, hidden characters."""
    lines = clean_text(cell.source).split("\n")
    return cell.kind, "\n".join(line.rstrip() for line in lines).strip("\n")


def _without_people(text: str) -> str:
    """Email addresses are not stored (NFR-4)."""
    return _EMAIL_RE.sub("[email]", text)


def compare(before: Sequence[Cell], after: Sequence[Cell]) -> tuple[CellChange, ...]:
    """The cells that differ, in order. Outputs and metadata do not count."""
    old, new = [_plain(cell) for cell in before], [_plain(cell) for cell in after]
    changes: list[CellChange] = []
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        for was, now in zip_longest(old[i1:i2], new[j1:j2]):
            kind = (now or was)[0]
            before_text = _without_people(was[1]) if was else None
            after_text = _without_people(now[1]) if now else None
            if before_text != after_text:
                changes.append(CellChange(kind=kind, before=before_text, after=after_text))
    return tuple(changes)


def _can_write(repo: Repository, pr: PullRequest) -> bool:
    """Whether the account that merged has write access. Fails closed.

    Errors here name the account in their address, so only their type is passed on.
    """
    if pr.merged_by is None:
        return False
    try:
        return repo.get_collaborator_permission(pr.merged_by.login) in _WRITE_ACCESS
    except UnknownObjectException:
        return False
    except Exception as exc:
        kind = type(exc).__name__
        raise CorrectionReadError(f"the merger's access could not be checked: {kind}") from None


def _refusal(repo: Repository, pr: PullRequest) -> str | None:
    if not pr.merged:
        return "it is not merged"
    head = pr.head.repo
    # The repository of a deleted branch is still known; that of a deleted fork is not.
    if head is None or head.full_name != repo.full_name:
        return "it came from another repository"
    if not pr.head.ref.startswith(BRANCH_PREFIX):
        return "its branch is not one of the bot's"
    if not _can_write(repo, pr):
        return "the account that merged it has no write access"
    return None


def _read(repo: Repository, path: str, sha: str) -> str | None:
    """The file at a commit, or None if that commit does not have it.

    A missing commit raises instead: GitHub answers 404 for both.
    """
    repo.get_git_commit(sha)
    try:
        found = repo.get_contents(path, ref=sha)
    except UnknownObjectException:
        return None
    if isinstance(found, list) or found.size > _MAX_FILE_BYTES:
        raise LessonStoppedError(f"{path} is not a file that can be read")
    # GitHub sends no content for a file over 1 MB, but its blob can be read.
    data = found if found.encoding == "base64" else repo.get_git_blob(found.sha)
    if data.encoding != "base64":
        raise LessonStoppedError(f"{path} could not be decoded")
    return base64.b64decode(data.content).decode("utf-8")


def read_correction(repo: Repository, number: int, path: str | None, bot_commit: str) -> Correction:
    """Compare the bot's last commit with the lesson as it was merged. Blocking.

    The merge commit is used, and never the branch: it exists for a merge, a squash and a
    rebase, and stays when the branch is deleted. Raises when a later try could work.
    """
    if not bot_commit or not path:
        return _skipped("the bot's last commit was not recorded")
    pr = repo.get_pull(number)
    if reason := _refusal(repo, pr):
        return _skipped(reason)
    merge_commit = pr.merge_commit_sha
    if not merge_commit:
        raise CorrectionReadError("GitHub did not name the merge commit")
    try:
        texts = [_read(repo, path, sha) for sha in (bot_commit, merge_commit)]
        if None in texts:
            return _skipped(f"{path} is not in both commits: it was moved or removed")
        before, after = (lesson_cells(text or "", path) for text in texts)
    except (LessonStoppedError, UnicodeDecodeError) as exc:
        return _skipped(f"the lesson cannot be compared: {exc}")
    changes = compare(before, after)
    return Correction(
        status=CorrectionStatus.CORRECTED if changes else CorrectionStatus.UNCHANGED,
        merge_commit=merge_commit,
        merged_at=pr.merged_at,
        changes=changes,
    )

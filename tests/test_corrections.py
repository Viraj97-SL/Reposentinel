"""What a person changed before merging a lesson (SPEC-006, FR-1, FR-2, FR-3, FR-8)."""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock

import pytest
import requests
from github import GithubException, UnknownObjectException
from hypothesis import given
from hypothesis import strategies as st

from reposentinel.agents.lesson_learning import Learner
from reposentinel.lessons.corrections import (
    CellChange,
    Correction,
    CorrectionReadError,
    CorrectionStatus,
    compare,
    lesson_cells,
    read_correction,
)
from reposentinel.lessons.models import Cell, LessonStoppedError
from reposentinel.lessons.notebook_edit import build_notebook
from reposentinel.lessons.rules import DraftAnswer, RepeatAnswer
from reposentinel.schemas.core import LLMUsage
from reposentinel.services.lesson_memory import MergedLesson, StoredCorrection
from tests.test_lesson_rules import drafted, rule

PATH = "03_AI_Engineer/intermediate/02_x.ipynb"
BOT, MERGE = "b" * 40, "c" * 40
URL = "https://github.com/o/hub"


def notebook(*sources: str) -> str:
    return build_notebook([Cell(kind="code", source=s) for s in sources], PATH)


def github_file(text: str, encoding: str = "base64") -> MagicMock:
    content = base64.b64encode(text.encode()).decode()
    return MagicMock(size=len(text), encoding=encoding, content=content, sha=f"blob:{text}")


def repo_with(before: str | None, after: str | None, **pr: Any) -> MagicMock:
    """A repository whose pull request 7 was merged by an account with write access."""
    repo = MagicMock(full_name="o/hub")
    found = MagicMock(
        merged=True, merge_commit_sha=MERGE, merged_at=datetime(2026, 12, 20, tzinfo=UTC)
    )
    found.head.repo.full_name = "o/hub"
    found.head.ref = "reposentinel/x-1"
    found.merged_by.login = "some-person"
    for name, value in pr.items():
        setattr(found, name, value)
    texts = {BOT: before, MERGE: after}

    def contents(path: str, ref: str) -> MagicMock:
        assert path == PATH
        text = texts[ref]
        if text is None:
            raise UnknownObjectException(404, {"message": "Not Found"}, {})
        return github_file(text)

    repo.get_pull.return_value = found
    repo.get_contents.side_effect = contents
    repo.get_collaborator_permission.return_value = "write"
    return repo


def read(repo: MagicMock, commit: str = BOT) -> Correction:
    return read_correction(repo, 7, PATH, commit)


# -- Comparing ---------------------------------------------------------------


def test_changed_cells_are_found_with_both_versions() -> None:
    """FR-1, AC-1."""
    found = read(repo_with(notebook("a = 1", "b = 2"), notebook("a = 1", "b = 3")))
    assert found.status is CorrectionStatus.CORRECTED and found.merge_commit == MERGE
    assert found.changes == (CellChange(kind="code", before="b = 2", after="b = 3"),)


def test_unchanged_merge_is_no_correction() -> None:
    """FR-1, AC-1: a run that saved outputs and other metadata changed nothing."""
    data = json.loads(notebook("a = 1"))
    data["cells"][-1]["outputs"] = [{"output_type": "stream", "name": "stdout", "text": ["1"]}]
    data["cells"][-1]["execution_count"] = 4
    found = read(repo_with(notebook("a = 1"), json.dumps(data)))
    assert found.status is CorrectionStatus.UNCHANGED and found.changes == ()


def test_added_and_removed_cells() -> None:
    """FR-1, AC-1."""
    a, b, c = (Cell(kind="code", source=s) for s in ("a", "b", "c"))
    assert compare([a, b], [a, c, b]) == (CellChange(kind="code", before=None, after="c"),)
    assert compare([a, b, c], [a, c]) == (CellChange(kind="code", before="b", after=None),)


def test_invisible_differences_do_not_count() -> None:
    """FR-1: line endings, trailing spaces and hidden characters."""
    old = [Cell(kind="markdown", source="One\nTwo")]
    assert compare(old, [Cell(kind="markdown", source="One  \r\nT\u200bwo\n")]) == ()


def test_email_addresses_are_not_stored() -> None:
    """NFR-4."""
    old, new = Cell(kind="markdown", source="Hi"), Cell(kind="markdown", source="Ask jo@site.org")
    [change] = compare([old], [new])
    assert change.after == "Ask [email]"
    assert compare([new], [Cell(kind="markdown", source="Ask al@site.org")]) == ()


def test_page_is_compared_by_section() -> None:
    """FR-1, AC-1: a heading inside a code block starts no section."""
    page = "# T\n\nIntro\n\n## A\n\n```\n# no heading\n```\n\n## B\n\nOld"
    cells = lesson_cells(page, "a/01_x.md")
    assert [cell.source.split("\n")[0] for cell in cells] == ["# T", "## A", "## B"]
    [change] = compare(cells, lesson_cells(page.replace("Old", "New"), "a/01_x.md"))
    assert change.before == "## B\n\nOld" and change.after == "## B\n\nNew"


@given(st.text(alphabet="# `ab\n", max_size=80))
def test_cutting_a_page_loses_nothing(page: str) -> None:
    """FR-1."""
    kept = "".join("".join(cell.source.split()) for cell in lesson_cells(page, "x.md"))
    assert kept == "".join(page.split())


@given(st.lists(st.sampled_from("abcd"), max_size=6), st.lists(st.sampled_from("abcd"), max_size=6))
def test_comparison_is_empty_only_for_equal_lessons(old: list[str], new: list[str]) -> None:
    """FR-1."""
    cells = [[Cell(kind="code", source=s) for s in side] for side in (old, new)]
    assert (compare(*cells) == ()) == (old == new)


# -- Reading from GitHub -----------------------------------------------------


def test_the_merge_commit_is_read_and_never_the_branch() -> None:
    """FR-1: so merges, squashes and deleted branches all work."""
    repo = repo_with(notebook("a"), notebook("b"))
    read(repo)
    assert [call.kwargs["ref"] for call in repo.get_contents.call_args_list] == [BOT, MERGE]
    repo.get_branch.assert_not_called()


def test_large_notebook_is_read_as_a_blob() -> None:
    """FR-1: GitHub sends no content over 1 MB, and saved outputs can be that large."""
    repo = repo_with(None, None)
    texts = {BOT: notebook("a"), MERGE: notebook("b")}
    repo.get_contents.side_effect = lambda path, ref: github_file(texts[ref], "none")
    repo.get_git_blob.side_effect = lambda sha: github_file(sha.removeprefix("blob:"))
    assert read(repo).status is CorrectionStatus.CORRECTED


@pytest.mark.parametrize("permission", ["read", "none", "triage", ""])
def test_merger_without_write_access_is_refused(permission: str) -> None:
    """FR-2, AC-2."""
    repo = repo_with(notebook("a"), notebook("b"))
    repo.get_collaborator_permission.return_value = permission
    found = read(repo)
    assert found.status is CorrectionStatus.SKIPPED and found.changes == ()
    repo.get_contents.assert_not_called()


def test_unknown_merger_is_refused() -> None:
    """FR-2, AC-2: a deleted account, or one that GitHub does not know."""
    assert read(repo_with("", "", merged_by=None)).status is CorrectionStatus.SKIPPED
    repo = repo_with("", "")
    repo.get_collaborator_permission.side_effect = UnknownObjectException(404, {}, {})
    assert read(repo).status is CorrectionStatus.SKIPPED


@pytest.mark.parametrize("error", [requests.ConnectionError, RuntimeError])
def test_failed_permission_check_stores_nothing_and_names_nobody(error: type[Exception]) -> None:
    """FR-2, NFR-4: the address in the error holds the account's name."""
    repo = repo_with(notebook("a"), notebook("b"))
    repo.get_collaborator_permission.side_effect = error("/collaborators/some-person/permission")
    with pytest.raises(CorrectionReadError) as caught:
        read(repo)
    assert "some-person" not in str(caught.value) and caught.value.__suppress_context__


@pytest.mark.parametrize("fork", [None, MagicMock(full_name="stranger/hub")])
def test_pull_request_from_a_fork_is_refused(fork: Any) -> None:
    """FR-2, AC-2."""
    repo = repo_with(notebook("a"), notebook("b"))
    repo.get_pull.return_value.head.repo = fork
    assert read(repo).status is CorrectionStatus.SKIPPED
    repo.get_contents.assert_not_called()


def test_unmerged_or_foreign_branch_is_refused() -> None:
    """FR-2."""
    assert read(repo_with("", "", merged=False)).status is CorrectionStatus.SKIPPED
    repo = repo_with("", "")
    repo.get_pull.return_value.head.ref = "someone/x"
    assert read(repo).status is CorrectionStatus.SKIPPED


def test_moved_or_broken_lesson_is_skipped_with_a_reason() -> None:
    """FR-8: trying again would not help."""
    moved = read(repo_with(notebook("a"), None))
    assert moved.status is CorrectionStatus.SKIPPED and "moved" in (moved.reason or "")
    assert read(repo_with(notebook("a"), "{not json")).status is CorrectionStatus.SKIPPED
    assert read(MagicMock(), commit="").status is CorrectionStatus.SKIPPED


def test_oversized_or_unreadable_file_is_skipped() -> None:
    """FR-8."""
    repo = repo_with(None, None)
    repo.get_contents.side_effect = None
    repo.get_contents.return_value = MagicMock(size=6_000_000)
    assert read(repo).status is CorrectionStatus.SKIPPED
    repo.get_contents.return_value = MagicMock(size=1, encoding="none")
    repo.get_git_blob.return_value = MagicMock(encoding="utf-8")
    assert read(repo).status is CorrectionStatus.SKIPPED


def test_missing_commit_is_an_error_and_not_a_missing_file() -> None:
    """FR-8, AC-8: GitHub answers 404 for both."""
    repo = repo_with(notebook("a"), notebook("b"))
    repo.get_git_commit.side_effect = UnknownObjectException(404, {"message": "no commit"}, {})
    with pytest.raises(UnknownObjectException):
        read(repo)
    with pytest.raises(CorrectionReadError):
        read(repo_with("", "", merge_commit_sha=None))


# -- One run -----------------------------------------------------------------

CHANGE = CellChange(kind="code", before="initialize_agent(x)", after="create_agent(x)")


class Memory:
    """The storage, in memory. The SQL is tested in ``test_decisions.py``."""

    def __init__(self, *lessons: int, active: tuple[Any, ...] = ()) -> None:
        self.lessons = [
            MergedLesson(run_id="r", pr_number=n, path=PATH, bot_commit=BOT) for n in lessons
        ]
        self.active = active
        self.saved: dict[int, Correction] = {}
        self.waiting: list[StoredCorrection] = []
        self.finished: list[tuple[Any, frozenset[int]]] = []
        self.unanswered: tuple[Any, ...] = ()
        self.tries: list[int] = []
        self.tokens: dict[int, int] = {}
        self.sent: list[int] = []
        self.withdrawn: list[str] = []
        self.failed: list[int] = []

    def merged_lessons(self, repo_url: str, limit: int) -> list[MergedLesson]:
        return [item for item in self.lessons if item.pr_number not in self.saved]

    def save_correction(self, repo_url: str, lesson: MergedLesson, found: Correction) -> None:
        self.saved[lesson.pr_number] = found
        if found.status is CorrectionStatus.CORRECTED:
            self.waiting.append(stored(lesson.pr_number, *found.changes))

    def note_failed_read(self, repo_url: str, pr_number: int) -> None:
        self.failed.append(pr_number)
        raise RuntimeError("the reason must survive this")

    def undrafted(self, repo_url: str, limit: int) -> list[StoredCorrection]:
        return list(self.waiting)

    def start_drafting(self, correction_id: int) -> None:
        self.tries.append(correction_id)

    def add_tokens(self, correction_id: int, tokens: int) -> None:
        self.tokens[correction_id] = self.tokens.get(correction_id, 0) + tokens

    def finish_drafting(self, repo_url: str, correction: Any, rules: Any, repeated: Any) -> None:
        self.waiting.remove(correction)
        self.finished.append((rules, frozenset(repeated)))

    def active_rules(self, repo_url: str) -> tuple[Any, ...]:
        return self.active

    def unanswered_rules(self, repo_url: str) -> tuple[Any, ...]:
        return self.unanswered

    def issue_tokens(self, kind: str, subject: str, actions: Any, days: int) -> dict[str, str]:
        return {action: f"{kind}-{subject}-{action}" for action in actions}

    def withdraw_tokens(self, kind: str, subjects: Any) -> None:
        self.withdrawn += subjects

    def mark_sent(self, rule_ids: Any) -> None:
        self.sent += rule_ids


def stored(number: int = 7, *changes: CellChange, used: int = 0) -> StoredCorrection:
    return StoredCorrection(
        correction_id=number,
        pr_number=number,
        lesson_path=PATH,
        changes=changes or (CHANGE,),
        total_tokens=used,
    )


class Model:
    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.prompts: list[tuple[str, str]] = []
        self.usage = LLMUsage()

    async def ask(self, system: str, user: str, schema: Any, max_output_tokens: int) -> Any:
        self.prompts.append((system, user))
        self.usage = self.usage + LLMUsage(total_tokens=100)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        assert isinstance(answer, schema)
        return answer


NOTHING = DraftAnswer(error_types=(), rules=())


async def learn(
    memory: Memory, repo: Any, model: Model | None = None, mailer: Any = None, timeout: float = 30
) -> list[Any]:
    learner = Learner(
        memory,  # type: ignore[arg-type]
        mailer or MagicMock(),
        lambda: repo,
        lambda used: model or Model(NOTHING, NOTHING),
        URL,
    )
    return await learner.run(timeout)


async def test_correction_is_stored_by_the_next_run() -> None:
    """FR-1, AC-1."""
    memory = Memory(7)
    assert await learn(memory, repo_with(notebook("a"), notebook("b"))) == []
    assert memory.saved[7].status is CorrectionStatus.CORRECTED and len(memory.finished) == 1


async def test_unchanged_merge_asks_no_model() -> None:
    """FR-1, AC-1, NFR-2."""
    memory, model = Memory(7), Model()
    assert await learn(memory, repo_with(notebook("a"), notebook("a")), model) == []
    assert memory.saved[7].status is CorrectionStatus.UNCHANGED and model.prompts == []


async def test_unreadable_commit_degrades_the_run_and_is_tried_again() -> None:
    """FR-8, AC-8."""
    memory, repo = Memory(7), repo_with(notebook("a"), notebook("b"))
    repo.get_git_commit.side_effect = GithubException(502, {"message": "bad gateway"}, {})
    [signal] = await learn(memory, repo)
    assert signal.name == "correction_not_stored" and "PR #7" in signal.detail
    assert memory.saved == {} and memory.failed == [7]
    repo.get_git_commit.side_effect = None
    assert await learn(memory, repo) == [] and 7 in memory.saved


async def test_refused_merge_stores_no_change_and_is_reported_once() -> None:
    """FR-2, FR-8, AC-2."""
    memory, repo = Memory(7), repo_with(notebook("a"), notebook("b"))
    repo.get_collaborator_permission.return_value = "read"
    [signal] = await learn(memory, repo)
    assert "write access" in signal.detail and memory.saved[7].changes == ()
    assert await learn(memory, repo) == [] and memory.finished == []


async def test_one_unreadable_lesson_does_not_hide_the_next() -> None:
    """FR-8, NFR-3."""
    memory, repo = Memory(8, 7), repo_with(notebook("a"), notebook("b"))
    good = repo.get_pull.return_value
    repo.get_pull.side_effect = lambda n: good if n == 7 else (_ for _ in ()).throw(OSError("no"))
    [signal] = await learn(memory, repo)
    assert "PR #8" in signal.detail and list(memory.saved) == [7]


async def test_failed_draft_is_tried_again_and_its_tokens_are_kept() -> None:
    """NFR-2, NFR-3."""
    memory, model = Memory(), Model(LessonStoppedError("model call failed"))
    memory.waiting = [stored()]
    [signal] = await learn(memory, None, model)
    assert signal.name == "rules_not_drafted" and "PR #7" in signal.detail
    assert memory.tries == [7] and memory.tokens == {7: 100} and len(memory.waiting) == 1


async def test_no_time_left_asks_no_model() -> None:
    """NFR-3."""
    memory, model = Memory(), Model()
    memory.waiting = [stored()]
    [signal] = await learn(memory, None, model, timeout=0)
    assert signal.name == "rules_not_drafted" and memory.tries == [] and model.prompts == []


async def test_broken_storage_never_stops_the_run() -> None:
    """NFR-3."""
    memory = MagicMock()
    memory.merged_lessons.side_effect = RuntimeError("database gone")
    [signal] = await learn(memory, None)
    assert signal.name == "lesson_memory_failed" and "database gone" in signal.detail


async def test_repeat_is_counted_for_the_rule_of_its_error_type() -> None:
    """FR-7, AC-7: the drafting call never sees the approved rules."""
    same, other = (
        rule(3, text="Use create_agent for agents."),
        rule(4, text="Keep the tone plain.", error_type="style"),
    )
    memory = Memory(active=(same, other))
    memory.waiting = [stored()]
    model = Model(
        DraftAnswer(
            error_types=("outdated API",), rules=(drafted(), drafted(text="A new rule here."))
        ),
        RepeatAnswer(repeated=(3, 4, 99), known=(1,)),
    )
    assert await learn(memory, None, model) == []
    [(rules, repeated)] = memory.finished
    assert repeated == {3} and [r.text for r in rules] == ["A new rule here."]
    assert same.text not in "".join(model.prompts[0]) and same.text in model.prompts[1][1]
    assert other.text not in model.prompts[1][1]


async def test_text_check_that_was_repeated_needs_no_model_to_be_counted() -> None:
    """FR-7, AC-7."""
    memory = Memory(active=(rule(5, forbidden="initialize_agent"),))
    memory.waiting = [stored()]
    assert await learn(memory, None, Model(NOTHING)) == []
    assert memory.finished == [((), frozenset({5}))]


async def test_failed_comparison_keeps_the_new_rules() -> None:
    """FR-7, NFR-3."""
    memory = Memory(active=(rule(3),))
    memory.waiting = [stored()]
    answer = DraftAnswer(error_types=(), rules=(drafted(),))
    [signal] = await learn(memory, None, Model(answer, LessonStoppedError("no tokens")))
    assert signal.name == "repeats_not_counted" and len(memory.finished[0][0]) == 1


async def test_one_email_lists_every_new_rule() -> None:
    """FR-4."""
    memory, mailer = Memory(), MagicMock()
    memory.unanswered = (rule(1, status="proposed"), rule(2, status="proposed"))
    assert await learn(memory, None, mailer=mailer) == []
    [(items,)] = [call.args for call in mailer.send_new_rules.call_args_list]
    assert [item[0].id for item in items] == [1, 2] == memory.sent
    assert items[0][1] == {"approve": "rule-1-approve", "reject": "rule-1-reject"}


async def test_unsent_email_withdraws_its_links() -> None:
    """FR-4: so that the next run sends the rules again."""
    memory, mailer = Memory(), MagicMock()
    memory.unanswered = (rule(1, status="proposed"),)
    mailer.send_new_rules.return_value = False
    [signal] = await learn(memory, None, mailer=mailer)
    assert signal.name == "rules_email_not_sent" and memory.withdrawn == ["1"] and not memory.sent

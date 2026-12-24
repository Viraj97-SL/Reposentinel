"""Merged lessons are looked at again (SPEC-006, FR-9 and FR-10)."""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import Iterable, Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import psycopg2
import pytest

from reposentinel.agents.lesson_health import recheck_signals
from reposentinel.agents.lesson_run import lesson_record
from reposentinel.config.settings import Settings
from reposentinel.curriculum.models import Operation
from reposentinel.curriculum.official_docs import Technology, load_official_docs
from reposentinel.curriculum.outdated import load_rules
from reposentinel.lessons.hub import HubSnapshot
from reposentinel.lessons.models import OfficialPage
from reposentinel.lessons.progress import LessonProgress
from reposentinel.lessons.recheck import (
    LISTED_AFTER_DAYS,
    MAX_LISTED,
    MAX_LOOKUPS,
    MINOR_AFTER_DAYS,
    SLOT_EVERY_DAYS,
    Recheck,
    Rechecks,
    TrackedLesson,
    move,
)
from reposentinel.lessons.repairs import Repairs
from reposentinel.lessons.resume import content_hash
from reposentinel.lessons.review_checks import teaching_objectives
from reposentinel.schemas.core import LLMUsage
from reposentinel.services.lesson_checks import LessonChecks
from reposentinel.services.state_store import StateStore
from tests.test_lesson_author import notes
from tests.test_lesson_run import runs
from tests.test_lesson_workflow import RAG, Run, edit, old_notebook

TODAY = date(2026, 12, 23)
OTHER = "03_AI_Engineer/intermediate/05_agents.ipynb"
URL = os.environ.get("TEST_DATABASE_URL", "")
needs_database = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL is not set")


def lesson(path: str = RAG, days: int = 10, seen: str | None = None, **versions: str) -> Any:
    """A lesson checked *days* ago. ``LangChain="0.3"`` is the version it was written for."""
    return TrackedLesson(
        path=path, checked_on=TODAY - timedelta(days=days), versions=versions, content_hash=seen
    )


class Checks:
    """The table, in memory."""

    def __init__(self, *lessons: TrackedLesson, attempts: dict[str, date] | None = None) -> None:
        self.rows = {item.path: item for item in lessons}
        self.tried = attempts or {}

    def track_merged(self) -> None: ...

    def lessons(self) -> tuple[TrackedLesson, ...]:
        return tuple(self.rows.values())

    def save(self, lessons: Iterable[TrackedLesson]) -> None:
        self.rows |= {item.path: item for item in lessons}

    def attempts(self, days: int) -> dict[str, date]:
        return self.tried


def recheck(checks: Any, current: dict[str, str] | None = None, **changes: Any) -> Recheck:
    async def latest(technology: Technology) -> str:
        return (current or {}).get(technology.name, "unknown")

    return Recheck(**({"store": checks, "latest": latest, "today": TODAY} | changes))


def inspect(
    checks: Checks, current: dict[str, str] | None = None, *missing: str, **changes: Any
) -> Rechecks:
    files: dict[str, str | None] = {p: f"text of {p}" for p in checks.rows if p not in missing}
    return asyncio.run(recheck(checks, current, **changes).inspect(HubSnapshot("sha", files)))


def paths(found: Rechecks) -> list[str]:
    return [item.path for item in found.due]


# Which lessons are due


@pytest.mark.parametrize(
    "written, current, expected",
    [
        ("1.9.0", "2.0.0", "major"),
        ("1.2.0", "1.9.0", None),
        ("0.9.1", "1.0.0", "major"),
        ("0.3.1", "0.4.0", "minor"),
        ("0.3.1", "0.3.9", None),
        ("0.9.0", "0.10.0", "minor"),
        ("9.0", "10.0", "major"),
        ("2.0.0", "1.9.0", None),
        ("0.4.0", "0.3.0", None),
        ("1!1.0", "1!2.0", "major"),
        ("2", "3", "major"),
        ("unknown", "2.0", None),
        ("1.0", "unknown", None),
        ("", "2.0", None),
    ],
)
def test_what_counts_as_a_new_release(written: str, current: str, expected: str | None) -> None:
    """FR-9: "unknown" is never a change, and neither is a release that was withdrawn."""
    assert move(written, current) == expected


def test_a_new_major_release_comes_before_an_older_lesson() -> None:
    """AC-9: with both versions."""
    checks = Checks(lesson("old.md", days=900), lesson("new.md", days=5, LangChain="1.4.0"))
    found = inspect(checks, {"LangChain": "2.0.1"})
    assert paths(found) == ["new.md", "old.md"]
    assert "new.md" in found.lines[0]
    assert "LangChain 1.4.0" in found.lines[0] and "2.0.1" in found.lines[0]


def test_a_lesson_is_listed_from_the_age_limit() -> None:
    """FR-9: by age, oldest first."""
    limit = LISTED_AFTER_DAYS
    found = inspect(
        Checks(lesson("a.md", limit), lesson("b.md", limit - 1), lesson("c.md", limit + 9))
    )
    assert paths(found) == ["c.md", "a.md"]
    assert f"{limit} days" in found.lines[1]


def test_a_minor_release_below_one_counts_only_after_a_while() -> None:
    """FR-9: some 0.x packages have one every two weeks."""
    now = {"vLLM": "0.12.0", "LangChain": "2.0"}
    young, older = (lesson(f"{d}.md", d, vLLM="0.9.0") for d in (89, MINOR_AFTER_DAYS))
    major = lesson("major.md", 1, LangChain="1.0")
    assert paths(inspect(Checks(young, older, major), now)) == ["major.md", "90.md"]


def test_a_lesson_that_is_gone_or_unreadable_is_left_out() -> None:
    """FR-9: it must not cause a failure."""
    checks = Checks(lesson("gone.md", 900), lesson("binary.md", 900), lesson("here.md", 900))
    files = {"binary.md": None, "here.md": "text"}
    found = asyncio.run(recheck(checks).inspect(HubSnapshot("sha", files)))
    assert paths(found) == ["here.md"] and found.failure is None


# Edited since


def test_an_edited_lesson_counts_from_then() -> None:
    """FR-9: both its age and the releases it is compared with."""
    checks = Checks(lesson(RAG, 900, seen="before the edit", LangChain="1.0"))
    current = {"LangChain": "2.0"}
    assert inspect(checks, current).due == ()
    assert checks.rows[RAG] == TrackedLesson(
        path=RAG,
        checked_on=TODAY,
        versions={"LangChain": "2.0"},
        content_hash=content_hash(f"text of {RAG}"),
    )
    assert inspect(checks, current).due == ()
    assert paths(inspect(checks, {"LangChain": "3.0"})) == [RAG]


def test_the_first_look_at_a_lesson_is_not_an_edit() -> None:
    checks = Checks(lesson(days=900))
    assert paths(inspect(checks)) == [RAG] and paths(inspect(checks)) == [RAG]
    assert checks.rows[RAG].checked_on == TODAY - timedelta(days=900)


def test_a_failed_lookup_does_not_erase_the_old_version_of_an_edited_lesson() -> None:
    """FR-9: or a later major release would never be seen."""
    checks = Checks(lesson(seen="before the edit", LangChain="1.0"))
    inspect(checks)
    assert checks.rows[RAG].versions == {"LangChain": "1.0"}


# Lookups


def test_a_failed_lookup_is_reported_as_not_checked() -> None:
    """FR-9: never as up to date. A technology without a package has nothing to look up."""
    versions = {"LangChain": "1.0", "vLLM": "0.1", "Docker": "unknown", "Removed": "1.0"}
    docker = load_official_docs().get("Docker")
    assert docker is not None and docker.package is None

    async def latest(technology: Technology) -> str:
        if technology.name == "vLLM":
            raise RuntimeError("broken")
        return "unknown"

    found = inspect(Checks(lesson(**versions)), latest=latest)
    assert found.due == () and found.failure is None
    (line,) = found.lines
    assert "not checked" in line and "Docker" not in line
    assert all(name in line for name in ("LangChain", "Removed", "vLLM"))


def test_slow_lookups_are_cut_off_and_the_others_still_count() -> None:
    """FR-9: limited in time."""

    async def latest(technology: Technology) -> str:
        await asyncio.sleep(30 if technology.name == "vLLM" else 0)
        return "2.0"

    checks = Checks(lesson(LangChain="1.0", vLLM="1.0"))
    found = inspect(checks, latest=latest, lookup_seconds=0.05)
    assert [m.technology for m in found.due[0].moved] == ["LangChain"]
    assert "not checked" in found.lines[-1] and "vLLM" in found.lines[-1]


def test_lookups_are_limited_and_take_turns() -> None:
    """FR-9: limited in number, but no technology is left out for ever."""
    names = [t.name for t in load_official_docs().technologies if t.package]
    asked: set[str] = set()
    for week in range(-(-len(names) // MAX_LOOKUPS)):
        latest = AsyncMock(return_value="1.0")
        today = TODAY + timedelta(weeks=week)
        checks = Checks(lesson(**dict.fromkeys(names, "1.0")))
        found = inspect(checks, latest=latest, today=today)
        assert latest.await_count == MAX_LOOKUPS
        assert len(found.unchecked) == len(names) - MAX_LOOKUPS
        asked |= {call.args[0].name for call in latest.await_args_list}
    assert asked == set(names)


def test_the_email_does_not_grow_without_end() -> None:
    found = inspect(Checks(*(lesson(f"{n:02}.md", 900) for n in range(MAX_LISTED + 3))))
    assert len(found.lines) == MAX_LISTED + 1 and "3 more" in found.lines[-1]


# The weekly slot


def weekly_run(*lessons: TrackedLesson, **changes: Any) -> Run:
    run = Run()
    checks = Checks(*lessons, attempts=changes.pop("attempts", None))
    run.recheck = recheck(checks, {"LangChain": "2.0.1"}, **({"is_fixing": True} | changes))
    return run


def due(**changes: Any) -> Any:
    return lesson(**({"LangChain": "1.4.0"} | changes))


def test_report_lists_the_lesson_and_edits_nothing() -> None:
    """AC-10."""
    run = weekly_run(due(), is_fixing=False)
    result = run.go()
    assert result.ready and result.placed is not None
    assert result.placed.order.operation is Operation.CREATE
    assert RAG in result.outdated[0]
    assert all(RAG not in files for files, *_ in run.publisher.published)


def test_a_recheck_takes_the_slot_and_reads_the_official_pages_first() -> None:
    """FR-10: an order built by code, so the architect is not asked."""
    run = weekly_run(due())
    result = run.go()
    assert result.ready, result.error
    placed = result.placed
    assert placed is not None and placed.path == RAG and placed.is_recheck
    assert placed.order.operation is Operation.DEEPEN
    assert placed.order.technologies == ("LangChain",)
    langchain = load_official_docs().get("LangChain")
    assert langchain is not None and placed.read_first == langchain.pages
    assert len(run.llm.prompts) == 1  # Only the edit.
    prompt = run.llm.prompts[0]
    assert "LangChain" in prompt and "1.4.0" in prompt and "2.0.1" in prompt
    assert "unchanged" in prompt
    assert "2.0.1" in run.publisher.published[0][3]


@pytest.mark.parametrize("days, is_taken", [(10, False), (27, False), (SLOT_EVERY_DAYS, True)])
def test_the_slot_is_taken_at_most_once_in_four_weeks(days: int, is_taken: bool) -> None:
    """AC-11: whichever lesson the last re-check was for."""
    run = weekly_run(due(), attempts={OTHER: TODAY - timedelta(days=days)})
    result = run.go()
    assert result.ready and result.placed is not None
    assert result.placed.is_recheck is is_taken


def test_a_lesson_that_was_just_tried_lets_the_next_one_go_first() -> None:
    """FR-10: one that always fails must not hold the queue."""
    run = weekly_run(due(), attempts={RAG: TODAY - timedelta(days=30)})
    result = run.go()
    assert result.placed is not None and not result.placed.is_recheck
    assert RAG in result.outdated[0]


def test_a_broken_lesson_goes_first() -> None:
    """FR-10: after SPEC-004."""
    run = weekly_run(due())
    broken = "from langchain.text_splitter import RecursiveCharacterTextSplitter"
    run.files[RAG] = old_notebook().replace("x = 1", broken)
    run.repairs = Repairs(rules=load_rules(), today=TODAY, is_fixing=True)
    result = run.go()
    assert result.fixes and result.placed is not None and not result.placed.is_recheck


def test_a_lesson_that_cannot_be_edited_now_is_skipped() -> None:
    """FR-10: an open pull request, or a page outside the homes."""
    run = weekly_run(due(), due(path="README.md"))
    run.publisher.open_paths = lambda: frozenset({RAG})  # type: ignore[method-assign]
    result = run.go()
    assert result.placed is None or not result.placed.is_recheck


def test_without_official_pages_there_is_nothing_to_check_against() -> None:
    """FR-10: a lesson that names no listed technology is listed, not rewritten."""
    result = weekly_run(lesson(days=900)).go()
    assert result.placed is not None and not result.placed.is_recheck
    assert RAG in result.outdated[0]


def test_a_technology_that_left_the_list_does_not_stop_the_recheck() -> None:
    result = weekly_run(due(Removed="1.0")).go()
    assert result.placed is not None and result.placed.is_recheck


@pytest.mark.parametrize("is_on", [True, False])
def test_a_saved_recheck_is_continued_only_while_it_is_wanted(is_on: bool) -> None:
    """FR-10: ``report`` edits nothing, whatever an earlier run left."""
    first = weekly_run(due())
    first._review = AsyncMock(side_effect=RuntimeError("down"))  # type: ignore[method-assign]
    first.go()
    saved = first.saves[-1]
    assert saved is not None and saved.placed.is_recheck
    second = weekly_run(due(), is_fixing=is_on, attempts={RAG: TODAY - timedelta(days=7)})
    second.saved = saved
    second.llm.answers[type(edit())] = [edit()]
    result = second.go()
    assert result.ready and result.placed is not None
    assert result.placed.is_recheck is is_on


# Failures


def test_a_database_failure_never_stops_the_lesson_and_is_visible() -> None:
    """NFR-3: in the email and in the run's health."""
    run = Run()
    broken = MagicMock(track_merged=MagicMock(side_effect=psycopg2.OperationalError("gone")))
    run.recheck = recheck(broken, is_fixing=True)
    made = runs(run.workflow())
    assert asyncio.run(made.run_lesson())
    assert "not checked" in made._email.send_lesson_ready.call_args.args[3][0]
    signals = made._store.save_run_health.call_args.args[2]
    assert [s["name"] for s in signals] == ["recheck_failed"] and "gone" in signals[0]["detail"]


# Settings and stored evidence


def test_the_setting_decides_what_happens(monkeypatch: pytest.MonkeyPatch) -> None:
    """FR-10: ``report`` is the default."""
    monkeypatch.delenv("LESSON_RECHECK", raising=False)
    assert Settings(_env_file=None).lesson_recheck == "report"
    made = runs(None)
    for mode, is_fixing in (("report", False), ("fix", True)):
        made._s = made._s.model_copy(update={"lesson_recheck": mode})
        found = made._lesson_workflow("run", MagicMock(), {}, 99.0).recheck
        assert found is not None and found.is_fixing is is_fixing
    made._s = made._s.model_copy(update={"lesson_recheck": "off"})
    assert made._lesson_workflow("run", MagicMock(), {}, 99.0).recheck is None
    monkeypatch.setenv("LESSON_RECHECK", "sometimes")
    with pytest.raises(ValueError):
        Settings(_env_file=None)


def test_the_versions_are_stored_with_the_run() -> None:
    """FR-9: the notes themselves are not kept."""
    placed = Run().go().placed
    pages = tuple(
        OfficialPage(technology="LangChain", url=url, version="1.4.0", checked=TODAY)
        for url in ("https://docs.langchain.com/a", "https://docs.langchain.com/b")
    )
    found = notes().model_copy(update={"official": pages})
    order = lesson_record(LessonProgress(placed=placed, notes=found), LLMUsage())["work_order"]
    assert order["versions"] == {"LangChain": "1.4.0"} and order["is_recheck"] is False
    assert lesson_record(LessonProgress(placed=placed), LLMUsage())["work_order"]["versions"] == {}


# With a real database


@pytest.fixture()
def store() -> Iterator[StateStore]:
    item = StateStore(URL)
    item.connect()
    item.initialise_schema()
    yield item
    item.close()


def merged(store: StateStore, repo: str, number: int, days: int = 0, **order: Any) -> str:
    run_id = str(uuid.uuid4())
    store.create_run(run_id, {"repo_url": repo})
    record = {"status": "ready", "pr_number": number, "work_order": order or None}
    store.save_lesson_run(run_id, record)
    store.set_lesson_pr_outcome(repo, number, "merged")
    with store._cursor_tx() as cur:
        cur.execute(
            "UPDATE lesson_runs SET created_at = created_at - make_interval(days => %s) "
            "WHERE run_id = %s",
            (days, run_id),
        )
    return run_id


@needs_database
def test_merged_lessons_outlive_the_runs_that_wrote_them(store: StateStore) -> None:
    """FR-9: runs are deleted after 90 days, before a lesson reaches the age limit."""
    repo = f"https://github.com/o/{uuid.uuid4().hex}"
    checks = LessonChecks(store, f"{repo}.git/")
    run_id = merged(store, repo, 1, days=80, path="a.md", versions={"LangChain": "1.0"})
    merged(store, repo, 2, path="b.md")  # Written before versions were stored.
    merged(store, repo, 3)  # Stopped before a lesson was chosen.
    merged(store, f"{repo}-other", 4, path="c.md")
    checks.track_merged()
    with store._cursor_tx() as cur:
        cur.execute("DELETE FROM pipeline_runs WHERE run_id = %s", (run_id,))
    checks.track_merged()
    found = {item.path: item for item in checks.lessons()}
    assert sorted(found) == ["a.md", "b.md"]
    assert found["a.md"].versions == {"LangChain": "1.0"} and found["b.md"].versions == {}
    assert 79 <= (datetime.now(UTC).date() - found["a.md"].checked_on).days <= 81


@needs_database
def test_only_a_newer_merge_replaces_what_was_seen(store: StateStore) -> None:
    """FR-9: an edit or a re-check since counts from then."""
    repo = f"https://github.com/o/{uuid.uuid4().hex}"
    checks = LessonChecks(store, repo)
    merged(store, repo, 1, days=50, path="a.md", versions={"LangChain": "1.0"})
    checks.track_merged()
    edited = lesson("a.md", 3, seen="hash", LangChain="2.0")
    checks.save([edited])
    checks.track_merged()
    assert checks.lessons() == (edited,)
    merged(store, repo, 2, path="a.md", versions={"LangChain": "3.0"})
    checks.track_merged()
    (now,) = checks.lessons()
    assert now.versions == {"LangChain": "3.0"} and now.content_hash is None


@needs_database
def test_a_newer_merge_keeps_the_releases_it_does_not_know(store: StateStore) -> None:
    """FR-9: a narrow fix, or PyPI being down, must not hide a later major release."""
    repo = f"https://github.com/o/{uuid.uuid4().hex}"
    checks = LessonChecks(store, repo)
    old = {"LangChain": "1.0", "Ragas": "0.3", "vLLM": "0.9"}
    merged(store, repo, 1, path="a.md", versions=old)
    checks.track_merged()
    new = {"LangChain": "unknown", "Ragas": "0.4", "MLflow": "unknown"}
    merged(store, repo, 2, path="a.md", versions=new)
    checks.track_merged()
    (now,) = checks.lessons()
    expected = {"LangChain": "1.0", "Ragas": "0.4", "vLLM": "0.9", "MLflow": "unknown"}
    assert now.versions == expected


@needs_database
def test_rechecks_are_read_back_whatever_came_of_them(store: StateStore) -> None:
    """AC-11: a closed or failed one took the slot too."""
    repo = f"https://github.com/o/{uuid.uuid4().hex}"
    merged(store, repo, 1, days=10, path="a.md", is_recheck=True)
    merged(store, repo, 2, days=40, path="a.md", is_recheck=True)
    merged(store, repo, 3, days=200, path="b.md", is_recheck=True)
    merged(store, repo, 4, path="c.md", is_recheck=False)
    merged(store, repo, 5, path="d.md")
    found = LessonChecks(store, repo).attempts(84)
    assert list(found) == ["a.md"]
    assert 9 <= (datetime.now(UTC).date() - found["a.md"]).days <= 11


def test_instructions_of_a_recheck_are_not_judged_as_objectives() -> None:
    """SPEC-006 FR-10: no cell can "do" them, so every re-check could be refused."""
    placed = weekly_run(due()).go().placed
    assert placed is not None and placed.is_recheck and placed.order.objectives
    assert teaching_objectives(placed) == []
    assert teaching_objectives(placed.model_copy(update={"is_recheck": False})) != []


def test_releases_that_were_not_checked_show_in_the_health() -> None:
    """SPEC-006 NFR-3."""
    (signal,) = recheck_signals(LessonProgress(rechecks=Rechecks(unchecked=("LangChain",))))
    assert signal.name == "releases_not_checked" and "LangChain" in signal.detail

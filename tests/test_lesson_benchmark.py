"""The benchmark of the lesson reviewers on six real lessons (SPEC-005, FR-1 and FR-2)."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage
from pydantic import ValidationError

from reposentinel.config.settings import Settings
from reposentinel.evals import lesson_benchmark
from reposentinel.evals.label_matching import cells_named, match_issues, matches
from reposentinel.evals.lesson_benchmark import (
    LESSON_TOKENS,
    REVIEWERS,
    main,
    plan_text,
    run_benchmark,
)
from reposentinel.evals.lesson_report import render_report
from reposentinel.evals.lesson_set import (
    ERROR_TYPES,
    SET_FOLDER,
    BenchmarkLesson,
    Label,
    load_lessons,
)
from reposentinel.lessons.claim_review import review_claims
from reposentinel.lessons.llm import BudgetedLLM
from reposentinel.lessons.models import (
    LessonDraft,
    LessonStoppedError,
    ResearchNotes,
    ReviewIssue,
    ReviewReport,
)
from reposentinel.lessons.reviewer import review
from reposentinel.schemas.core import LLMUsage

LESSONS = load_lessons()
IDS = [lesson.id for lesson in LESSONS]


class FakeLLM:
    """Never asked by the fake reviewers. Each review costs it 100 tokens."""

    def __init__(self) -> None:
        self.usage = LLMUsage()

    async def ask(self, *args: Any) -> Any:
        raise AssertionError("a fake reviewer asks no model")

    def spend(self) -> None:
        self.usage = self.usage + LLMUsage(total_tokens=100, cost_usd=0.01)


def issue(
    location: str = "cell 1", problem: str = "it is wrong", severity: str = "blocker"
) -> ReviewIssue:
    return ReviewIssue.model_validate(
        {"location": location, "problem": problem, "fix": "correct it", "severity": severity}
    )


def reviewer(
    passed: bool = False, issues: Callable[[LessonDraft], list[ReviewIssue]] = lambda draft: []
) -> Any:
    async def fake(llm: Any, placed: Any, draft: LessonDraft, notes: Any) -> ReviewReport:
        llm.spend()
        return ReviewReport(issues=tuple(issues(draft)), passed=passed)

    return fake


async def report_for(fake: Any, lessons: tuple[BenchmarkLesson, ...] = LESSONS) -> str:
    results = await run_benchmark(lessons, fake, FakeLLM)
    return render_report("fake", "fake-model", results)


def row(report: str, name: str) -> list[str]:
    line = next(line for line in report.splitlines() if line.startswith(f"| {name} |"))
    return [cell.strip() for cell in line.strip("|").split("|")][1:]


# The set (FR-1)


def test_the_set_has_six_pairs_that_differ() -> None:
    """AC-1 (FR-1): all six pairs parse and differ."""
    assert [lesson.pull_request for lesson in LESSONS] == [31, 33, 34, 35, 36, 39]
    for lesson in LESSONS:
        assert len(lesson.generated.cells) > 10
        assert len(lesson.corrected.cells) > 10
        assert lesson.generated.cells != lesson.corrected.cells


@pytest.mark.parametrize("lesson", LESSONS, ids=IDS)
def test_every_label_has_a_type_a_place_and_evidence(lesson: BenchmarkLesson) -> None:
    """AC-1 (FR-1): every label names a type and a place in the generated version, and the
    text it quotes from there is gone from the corrected version."""
    corrected = "\n".join(cell.source for cell in lesson.corrected.cells)
    assert lesson.labels
    for label in lesson.labels:
        assert label.type in ERROR_TYPES
        assert label.quote in lesson.generated.cells[label.cell].source, label.id
        assert label.quote not in corrected, label.id
        assert max(label.cells) < len(lesson.generated.cells), label.id
        assert len(label.fixed_in) == 40


def test_label_ids_are_unique_and_every_type_is_used() -> None:
    """AC-1 (FR-1)"""
    labels = [label for lesson in LESSONS for label in lesson.labels]
    assert max(Counter(label.id for label in labels).values()) == 1
    assert {label.type for label in labels} == set(ERROR_TYPES)


@pytest.mark.parametrize("lesson", LESSONS, ids=IDS)
def test_the_copies_are_the_files_of_the_named_commits(lesson: BenchmarkLesson) -> None:
    """FR-1: the Git object ID shows that nobody edited a copy."""
    for version in (lesson.generated, lesson.corrected):
        data = version.content.encode("utf-8")
        blob = hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()
        assert blob == version.blob
        assert len(version.commit) == 40


def test_two_lessons_are_held_out_and_their_types_are_also_seen_elsewhere() -> None:
    """FR-2"""
    held_out = [lesson for lesson in LESSONS if lesson.held_out]
    others = {label.type for le in LESSONS if not le.held_out for label in le.labels}
    assert len(held_out) == 2
    assert {label.type for lesson in held_out for label in lesson.labels} <= others


def test_a_label_without_a_cell_is_refused() -> None:
    """AC-1 (FR-1)"""
    good = LESSONS[0].labels[0].model_dump(mode="json")
    with pytest.raises(ValidationError):
        Label.model_validate(good | {"place": "somewhere"})
    with pytest.raises(ValidationError):
        Label.model_validate(good | {"type": "typo"})


@pytest.mark.parametrize("lesson", LESSONS, ids=IDS)
def test_notes_hold_only_text_of_the_listed_sources(lesson: BenchmarkLesson) -> None:
    """FR-2: the notes were not saved, so nothing in them may be made up."""
    texts = {source.url: source.text for source in lesson.notes.sources}
    assert lesson.notes.claims
    for claim in lesson.notes.claims:
        assert claim.text == claim.quote
        assert claim.quote in texts[claim.source_url]


@pytest.mark.parametrize("lesson", LESSONS, ids=IDS)
def test_each_version_is_judged_by_the_objectives_it_states(lesson: BenchmarkLesson) -> None:
    """FR-2: the corrections changed objectives that the lesson could not keep."""
    for version in (lesson.generated, lesson.corrected):
        order = version.placed.order
        assert len(order.objectives) >= 4
        assert all(f"- {text}" in version.cells[1].source for text in order.objectives)
        assert f"# {order.title}" in version.cells[1].source


# Matching (FR-2)


@pytest.mark.parametrize(
    ("location", "expected"),
    [
        ("cell 7", {7}),
        ("Cell 7 (Exercise 1)", {7}),
        ("[cell 4]", {4}),
        ("cells 3, 5 and 8", {3, 5, 8}),
        ("cell 3 and cell 9", {3, 9}),
        ("cells 3-5", {3, 4, 5}),
        ("cell 99", set()),
        ("whole lesson", None),
        ("Exercise 1", set()),
        ("", set()),
        ("## Decoupled Asynchronous Architectures for ML Systems", {2}),
        ("Decoupled Asynchronous Architectures for ML Systems", {2}),
    ],
)
def test_cells_named(location: str, expected: set[int] | None) -> None:
    """FR-2: a location is a cell number, a heading or the whole lesson (None)."""
    assert cells_named(location, LESSONS[0].generated.cells) == expected


def test_an_issue_matches_by_place_and_word() -> None:
    """FR-2: code decides, by the place and one of the label's words."""
    lesson = LESSONS[0]
    label = lesson.labels[0]
    cells = lesson.generated.cells
    assert matches(issue("cell 1", "there is no Celery here"), label, cells)
    assert matches(issue("whole lesson", "objective not met: Celery/RQ"), label, cells)
    assert not matches(issue("cell 1", "the time is too short"), label, cells)
    assert not matches(issue("cell 16", "there is no Celery here"), label, cells)


def test_a_word_matches_only_from_its_start() -> None:
    """FR-2: the lesson of PR 36 had this very error."""
    lesson = LESSONS[0]
    label = lesson.labels[0].model_copy(update={"words": ("ip",)})
    assert not matches(issue("cell 1", "a long description"), label, lesson.generated.cells)
    assert matches(issue("cell 1", "the IP is wrong"), label, lesson.generated.cells)


def test_the_text_of_the_fix_does_not_count() -> None:
    """FR-2: every broken promise has the same fix text, whatever the error is."""
    lesson = LESSONS[0]
    found = issue("cell 1", "wrong").model_copy(update={"fix": "use Celery"})
    assert not matches(found, lesson.labels[0], lesson.generated.cells)


def test_issues_that_match_nothing_are_kept_for_a_person() -> None:
    """FR-2"""
    lesson = LESSONS[0]
    hit, miss = issue("cell 1", "no Celery"), issue("cell 0", "the badge is broken")
    found = match_issues(lesson.labels, (hit, miss), lesson.generated.cells)
    assert found.caught == {lesson.labels[0].id: (hit,)}
    assert found.unmatched == (miss,)


# The report (FR-2)


async def test_a_reviewer_that_rejects_everything() -> None:
    """AC-2 (FR-2): six of six corrected lessons are wrongly rejected."""
    report = await report_for(reviewer(passed=False))
    assert row(report, "Corrected lessons wrongly rejected") == ["4 of 4", "2 of 2", "6 of 6"]
    assert row(report, "Generated lessons rejected") == ["4 of 4", "2 of 2", "6 of 6"]
    # The label texts below the results can quote a percentage from a lesson.
    assert "%" not in report.split("## Known errors")[0]


async def test_a_reviewer_that_passes_everything() -> None:
    """AC-2 (FR-2)"""
    report = await report_for(reviewer(passed=True))
    total = sum(len(lesson.labels) for lesson in LESSONS)
    assert row(report, "Corrected lessons wrongly rejected")[2] == "0 of 6"
    assert row(report, "Errors caught")[2] == f"0 of {total}"


async def test_caught_errors_are_counted_by_type_and_set() -> None:
    """FR-2: held-out lessons are reported apart, and a minor issue is not a blocker."""

    def one(draft: LessonDraft) -> list[ReviewIssue]:
        return [issue("cell 1", "no Celery in the code", "minor")]

    lesson = LESSONS[0]
    assert lesson.held_out
    report = await report_for(reviewer(issues=one), (lesson,))
    oversold = sum(label.type == "oversold" for label in lesson.labels)
    assert row(report, "oversold") == ["0 of 0", f"1 of {oversold}", f"1 of {oversold}"]
    assert row(report, "Errors caught")[1] == f"1 of {len(lesson.labels)}"
    assert row(report, "Errors caught by a blocker")[1] == f"0 of {len(lesson.labels)}"


async def test_tokens_and_cost_are_added_up() -> None:
    """FR-2: two reviews of each lesson, at 100 tokens each."""
    report = await report_for(reviewer())
    assert row(report, "Tokens") == ["800", "400", "1,200"]
    assert row(report, "Cost") == ["$0.08", "$0.04", "$0.12"]


async def test_each_lesson_has_its_own_model_client() -> None:
    """FR-2: one lesson cannot use up the tokens of the next."""
    made: list[FakeLLM] = []

    def make() -> FakeLLM:
        made.append(FakeLLM())
        return made[-1]

    await run_benchmark(LESSONS, reviewer(), make)
    assert [llm.usage.total_tokens for llm in made] == [200] * 6


async def test_a_review_that_stops_is_never_counted_as_a_result() -> None:
    """FR-2, NFR-3: it is neither a rejection nor a missed error."""

    async def stops(llm: Any, placed: Any, draft: LessonDraft, notes: Any) -> ReviewReport:
        if draft.content == LESSONS[1].corrected.content:
            raise LessonStoppedError("the model is away")
        if draft.content == LESSONS[2].generated.content:
            raise LessonStoppedError("the model is away")
        return ReviewReport(passed=False)

    report = await report_for(stops)
    assert row(report, "Corrected lessons wrongly rejected") == ["3 of 3", "2 of 2", "5 of 5"]
    seen = sum(len(le.labels) for le in LESSONS if le is not LESSONS[2])
    assert row(report, "Errors caught")[2] == f"0 of {seen}"
    assert row(report, "Reviews not finished")[2] == "2 of 12"
    assert "the model is away" in report


async def test_text_from_a_model_cannot_format_the_report() -> None:
    """NFR-2: issues quote lessons, which are untrusted."""

    def bad(draft: LessonDraft) -> list[ReviewIssue]:
        return [issue("cell 0", "`</code>` ![x](https://e.example/x)\n# Heading @someone")]

    report = await report_for(reviewer(issues=bad), LESSONS[:1])
    line = next(line for line in report.splitlines() if "e.example" in line)
    assert line.count("`") == 4
    assert "\n# Heading" not in report


async def test_the_report_states_its_limits() -> None:
    """FR-2: above all, that the research notes were not saved."""
    report = await report_for(reviewer())
    assert "research notes" in report.split("## Limits")[1]
    assert "abstract" in report.split("## Limits")[1]


# The command (FR-2)


def settings(**changes: Any) -> Settings:
    return Settings(_env_file=None, **({"gemini_api_key": "", "openai_api_key": ""} | changes))


@pytest.fixture(autouse=True)
def no_environment_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("GEMINI_API_KEY", "OPENAI_API_KEY", "GOOGLE_API_KEY", "PROVIDER", "MODEL_NAME"):
        monkeypatch.delenv(name, raising=False)


def test_without_a_key_the_command_stops(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    """AC-3 (FR-2): it says why, and writes no report."""
    out = tmp_path / "report.md"
    code = main(["--reviewer", "claims", "--output", str(out)], settings())
    assert code != 0
    assert "GEMINI_API_KEY" in capsys.readouterr().err
    assert not list(tmp_path.iterdir())


def test_the_key_of_the_chosen_provider_counts(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    """AC-3 (FR-2)"""
    out = str(tmp_path / "report.md")
    code = main(
        ["--reviewer", "scores", "--output", out],
        settings(provider="openai", gemini_api_key="some-key"),
    )
    assert code != 0
    assert "OPENAI_API_KEY" in capsys.readouterr().err


def test_the_plan_names_lessons_and_tokens() -> None:
    """FR-2: said before the first model call."""
    text = plan_text("claims", LESSONS, settings())
    assert "6 lessons" in text
    assert f"{6 * LESSON_TOKENS:,} tokens" in text


def test_the_command_reviews_the_chosen_lesson(
    tmp_path: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FR-2: the plan is printed before the reviewer runs, and the report is written."""
    printed: list[str] = []

    async def fake(llm: Any, placed: Any, draft: LessonDraft, notes: Any) -> ReviewReport:
        assert isinstance(llm, BudgetedLLM)
        printed.append(capsys.readouterr().out)
        return ReviewReport(passed=True)

    monkeypatch.setitem(REVIEWERS, "claims", fake)
    out = tmp_path / "new" / "report.md"
    args = ["--reviewer", "claims", "--lesson", "pr-33", "--output", str(out)]
    assert main(args, settings(gemini_api_key="some-key")) == 0
    assert "1 lesson " in printed[0]
    assert len(printed) == 2
    report = out.read_text(encoding="utf-8")
    assert "0 of 1" in report
    assert "some-key" not in report


def test_an_existing_report_is_not_replaced(
    tmp_path: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FR-2: found out before any token is spent."""
    monkeypatch.setitem(REVIEWERS, "scores", None)
    out = tmp_path / "report.md"
    out.write_text("old", encoding="utf-8")
    args = ["--reviewer", "scores", "--output", str(out)]
    assert main(args, settings(gemini_api_key="some-key")) != 0
    assert out.read_text(encoding="utf-8") == "old"
    assert "exists" in capsys.readouterr().err


def test_an_unfinished_run_is_reported_and_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NFR-3: the paid results are kept, and the exit code shows the gap."""

    async def stops(*args: Any) -> ReviewReport:
        raise LessonStoppedError("no answer for key some-secret-key")

    monkeypatch.setitem(REVIEWERS, "scores", stops)
    out = tmp_path / "report.md"
    args = ["--reviewer", "scores", "--output", str(out)]
    assert main(args, settings(gemini_api_key="some-secret-key")) == 1
    assert "some-secret-key" not in out.read_text(encoding="utf-8")


def test_an_unknown_lesson_or_reviewer_is_refused(capsys: pytest.CaptureFixture) -> None:
    """FR-2"""
    for args in (["--reviewer", "claims", "--lesson", "pr-1"], ["--reviewer", "best"], []):
        with pytest.raises(SystemExit):
            main(args, settings(gemini_api_key="some-key"))
    assert "pr-31" in capsys.readouterr().err


def test_the_default_report_goes_to_the_reports_folder() -> None:
    """FR-2"""
    path = lesson_benchmark.default_output("claims")
    assert path.parent == SET_FOLDER.parent / "reports"
    assert "claims" in path.name


# The two real reviewers, with a fake model


def model_answer(system: str) -> dict[str, Any]:
    """The smallest valid answer to each question of the two reviewers."""
    fields = json.loads(system.split("JSON schema of the answer:\n")[1])["properties"]
    if "promises" in fields:
        promise = {"promise": "p", "location": "cell 1", "code": "", "evidence": "none"}
        flags = {"is_new": True, "is_comparison": False, "is_kept": False}
        return {"promises": [promise | flags] * 3}
    if "accuracy" in fields:
        scores = dict.fromkeys(("accuracy", "depth", "teaching", "grounding"), 5)
        return {"objectives": [], "issues": [], **scores}
    if "claims" in fields:
        claim = {"text": "it uses Celery", "cell": 1, "kind": "code", "is_central": True}
        return {
            "objectives": [],
            "claims": [claim | {"cells": [], "note": None}] * 3,
            "messages": [],
        }
    return {"verdicts": [], "messages": []} if "messages" in fields else {"verdicts": []}


@pytest.mark.parametrize("real", [review, review_claims])
async def test_both_reviewers_take_the_set_as_it_is(real: Any) -> None:
    """FR-2: the two reviewers share one signature, so either can be passed in."""

    class Model:
        async def ainvoke(self, prompt: list[Any]) -> AIMessage:
            usage = {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}
            text = json.dumps(model_answer(prompt[0].content))
            return AIMessage(content=text, usage_metadata=usage)

    def make() -> BudgetedLLM:
        return BudgetedLLM(settings(), LESSON_TOKENS, 1e12, build=lambda *a, **k: Model())

    results = await run_benchmark(LESSONS, real, make)
    assert all(result.generated.report and result.corrected.report for result in results)
    assert all(result.usage.total_tokens > 0 for result in results)
    assert render_report("fake", "fake-model", results)


def test_empty_notes_are_never_given() -> None:
    """FR-2: a reviewer that compares with notes needs some."""
    assert all(lesson.notes != ResearchNotes(sources=(), claims=()) for lesson in LESSONS)

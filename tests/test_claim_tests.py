"""Hidden tests of a lesson's claims, on the bot's side (SPEC-005, FR-13, FR-14)."""

from __future__ import annotations

import ast
import asyncio
import base64
import json
import re
import zlib
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from reposentinel.agents.lesson_health import claim_signals
from reposentinel.config.settings import Settings
from reposentinel.lessons import claim_tests
from reposentinel.lessons.claim_mutations import Mutation, mutations
from reposentinel.lessons.claim_section import claim_section
from reposentinel.lessons.claim_tests import (
    MAX_TESTS,
    MIN_SECONDS_LEFT,
    MIN_TOKENS_LEFT,
    ClaimPlan,
    ClaimTests,
    WrittenTests,
    central_claims,
)
from reposentinel.lessons.code_lines import find_lines
from reposentinel.lessons.llm import RunLimitError
from reposentinel.lessons.models import (
    Cell,
    CheckedClaim,
    ClaimOutcome,
    ClaimTestReport,
    ClaimTestResult,
    ExecutionReport,
    LessonStoppedError,
    ReviewReport,
)
from reposentinel.lessons.progress import LessonProgress
from reposentinel.schemas.core import LLMUsage
from tests.test_claim_review import Model, answer, claim
from tests.test_claim_review import run as run_review
from tests.test_lesson_run import runs
from tests.test_lesson_workflow import FAIL, PASS, Run
from tests.test_reviewer import cells, draft

GUARD = '''import re
from dataclasses import dataclass

LIMIT = 5

@dataclass
class Rule:
    """SECRET DOCSTRING"""
    name: str
    hits: int = 0

    def matches(self, text: str) -> bool:
        return self.name in text

async def is_allowed(ip: str, *, strict: bool = True) -> bool:
    """SECRET DOCSTRING"""
    cleaned = ip.strip()  # SECRET COMMENT
    return cleaned == "10.0.0.1"
'''
LINE = 'return cleaned == "10.0.0.1"'
TEST = "import asyncio\nassert not asyncio.run(is_allowed('10.0.0.10')), 'prefix'"


def checked(text: str = "it blocks unknown addresses", **changes: Any) -> CheckedClaim:
    base = {"text": text, "place": "cell 1", "kind": "safety", "is_central": True}
    return CheckedClaim.model_validate({**base, "verdict": "yes", "code": LINE, **changes})


def reviewed(*claims: CheckedClaim) -> ReviewReport:
    return ReviewReport(claims=claims or (checked(),), passed=True)


class Writer:
    """Answers the one call, or fails."""

    def __init__(self, *codes: str, error: BaseException | None = None) -> None:
        self.codes, self.error = codes or (TEST,), error
        self.prompts: list[tuple[str, str]] = []

    async def ask(self, system: str, user: str, schema: Any, max_output_tokens: int) -> Any:
        assert schema is WrittenTests
        self.prompts.append((system, user))
        if self.error:
            raise self.error
        tests = [{"number": n, "attack": "a", "code": c} for n, c in enumerate(self.codes, 1)]
        return schema.model_validate({"tests": tests})


def maker(left: float = 2_000) -> ClaimTests:
    return ClaimTests(400_000, deadline=left, clock=lambda: 0.0, wall=lambda: 1_000_000.0)


async def plan(writer: Writer, *claims: CheckedClaim, content: str = GUARD) -> ClaimPlan:
    return await maker().plan(writer, draft(cells(content)), reviewed(*claims), LLMUsage())


def unpack(body: str) -> dict[str, Any]:
    (text,) = re.findall(r"<!-- reposentinel:claim-tests:1 (\S+) -->", body)
    found: dict[str, Any] = json.loads(zlib.decompress(base64.b64decode(text)))
    return found


async def test_the_model_never_sees_the_implementation() -> None:
    """FR-13: one call, with the claim, the names and the signatures only."""
    writer = Writer()
    made = await plan(writer)
    ((system, user),) = writer.prompts
    assert "async def is_allowed(ip: str, *, strict: bool=True) -> bool: ..." in user
    assert "class Rule():" in user and "hits: int = ..." in user and "LIMIT = ..." in user
    for hidden in ("SECRET", "10.0.0.1", "strip", "in text", "5"):
        assert hidden not in user
    assert "it blocks unknown addresses" in user and "it blocks" not in system
    (test,) = made.tests
    assert not test.problem and test.mutations[0].after == 'not (cleaned == "10.0.0.1")'


def test_only_five_confirmed_central_claims_about_code_are_tested() -> None:
    """FR-13: the most harmful ones first."""
    wanted = [checked(f"s{n}") for n in range(4)]
    others = [
        checked("side", is_central=False),
        checked("world", kind="fact"),
        checked("false", verdict="no"),
        checked("no line", code=""),
    ]
    code, comparison = checked("c", kind="code"), checked("b", kind="comparison")
    unsure = checked("u", verdict="unclear")
    found = central_claims(reviewed(unsure, *others, code, comparison, *wanted, wanted[0]))
    assert [c.text for c in found] == ["s0", "s1", "s2", "s3", "b"] and len(found) == MAX_TESTS


async def test_the_reviewer_hands_over_only_lines_that_exist() -> None:
    """FR-13: a line that the judge made up proves nothing and is not broken."""
    model = Model(
        claim("real"), claim("made up"), claim(), answers={"made up": answer(code="y = magic()")}
    )
    lines = {c.text: c.code for c in (await run_review(model)).claims}
    assert lines["real"] == "x = 1" and lines["made up"] == ""


@pytest.mark.parametrize(
    ("code", "why"),
    [
        ("", "no test was written"),
        ("assert (", "not valid Python"),
        ("is_allowed('x')", "checks nothing"),
        ("assert is_alowed('x')", "'is_alowed', which the lesson does not have"),
        ("assert True", "uses nothing from the lesson"),
        ("def is_allowed(ip): return False\nassert not is_allowed('x')", "uses nothing"),
        ("import numpy\nassert is_allowed('x')", "imports 'numpy'"),
        ("import shutil\nshutil.rmtree('.')\nassert is_allowed('x')", "not safe"),
        ("assert is_allowed('x')\n" + "#" * 4_000, "too long"),
        ("assert is_allowed('ghp_" + "a" * 30 + "')", "looks like a key"),
    ],
)
async def test_an_unusable_test_is_found_before_it_is_sent(code: str, why: str) -> None:
    """FR-13: it is reported as invalid, and nothing of it reaches the pull request."""
    made = await plan(Writer(code))
    assert why in made.tests[0].problem
    assert maker().attach("Body", made, draft(cells(GUARD))) == "Body"
    assert "| invalid |" in claim_section(made, PASS)


@pytest.mark.parametrize("error", [RunLimitError("no tokens"), ValueError("bug"), TimeoutError()])
async def test_a_failed_call_never_stops_the_lesson(error: Exception) -> None:
    """FR-14, NFR-1."""
    made = await plan(Writer(error=error))
    assert "no tests could be written" in made.reason and len(made.tests) == 1
    section = claim_section(made, PASS)
    assert "| not run | `it blocks unknown addresses` |" in section


async def test_little_budget_time_or_nothing_to_test_costs_no_call() -> None:
    """NFR-1: a repair and the notebook matter more, and the skipping is reported."""
    writer, lesson = Writer(), draft(cells(GUARD))
    used = LLMUsage(total_tokens=400_000 - MIN_TOKENS_LEFT + 1)
    page = draft("# Page", markdown=True)
    skipped = [
        (await maker().plan(writer, lesson, reviewed(), used), "too few tokens"),
        (await maker(MIN_SECONDS_LEFT - 1).plan(writer, lesson, reviewed(), LLMUsage()), "time"),
        (await maker().plan(writer, page, reviewed(), LLMUsage()), "page"),
        (await maker().plan(writer, lesson, reviewed(checked(code="")), LLMUsage()), "no line"),
    ]
    assert writer.prompts == []
    for made, reason in skipped:
        section = claim_section(made, PASS).lower()
        assert reason in made.reason and "not run" in section and reason in section


async def test_the_block_belongs_to_one_version_and_stops_before_the_run_does() -> None:
    """FR-13, NFR-1: hash, stop time and only what the runner needs."""
    lesson = draft(cells(GUARD))
    body = maker(2_000).attach(
        "Body", await plan(Writer(TEST, "bad("), checked(), checked("b")), lesson
    )
    found = unpack(body)
    assert found["path"] == lesson.path and len(found["sha256"]) == 64
    assert found["stop_by"] == 1_000_000 + 2_000 - 180
    (test,) = found["tests"]
    assert test["id"] == 0 and test["code"] == TEST and test["any"] is False
    assert "it blocks" not in json.dumps(found) and body.startswith("Body\n\n<!--")


async def test_a_description_that_would_be_too_long_is_sent_without_tests() -> None:
    """FR-14: GitHub would refuse it, and the lesson would be lost."""
    made, body = await plan(Writer()), "x" * 59_900
    assert maker().attach(body, made, draft(cells(GUARD))) == body


async def test_tests_follow_a_repair_without_another_call() -> None:
    """NFR-1, FR-13: the same tests; one that no longer fits is dropped with a reason."""
    writer = Writer()
    made = await plan(writer)
    moved = draft(cells("y = 1\n" + GUARD))
    again = maker().refit(made, moved)
    assert (
        again.tests[0].mutations[0].edits[0].start == made.tests[0].mutations[0].edits[0].start + 6
    )
    gone = maker().refit(made, draft(cells(GUARD.replace("is_allowed", "check"))))
    assert "does not have" in gone.tests[0].problem and len(writer.prompts) == 1
    assert maker().refit(made, draft("not json")).reason


def broken(source: str, line: str) -> list[str]:
    """Every version of the code, with one mutation each."""
    made = mutations([Cell(kind="markdown", source="# T"), Cell(kind="code", source=source)], line)
    return [_apply(source, one) for one in made]


def _apply(source: str, mutation: Mutation) -> str:
    for edit in sorted(mutation.edits, key=lambda e: -e.start):
        assert edit.cell == 1
        source = source[: edit.start] + edit.new + source[edit.end :]
    return source


@pytest.mark.parametrize(
    ("source", "line", "first"),
    [
        ("if a in b:  # why\n    f()", "if a in b:", "if not (a in b):  # why\n    f()"),
        ("def f(é):\n    é = 1; return clean(é)", "return clean(é)", "def f(é):\n    é = 1; return (é)"),
        ("raise_it = 1\nraise ValueError(\n  'x'\n)", "raise ValueError('x')", "raise_it = 1\npass"),
        ("LIMIT = 5", "LIMIT = 5", "LIMIT = 11"),
        ("x = True", "x = True", None),
        ("%pip install x\nxs = [x for x in y if x > 1]", "xs = [x for x in y if x > 1]",
         "%pip install x\nxs = [x for x in y if not (x > 1)]"),
        ("with lock:\n    n += 1", "with lock:", "with __import__('contextlib').nullcontext():\n    n += 1"),
        ("try:\n    f()\nexcept OSError:\n    pass", "except OSError:",
         "try:\n    f()\nexcept ():\n    pass"),
        ("while left > 0:\n    f()", "while left > 0:", "while False:\n    f()"),
        ("for x in xs:\n    f(x)", "for x in xs:", "for x in ():\n    f(x)"),
        ("def f(a, b):\n    return a + b", "def f(a, b):", "def f(a, b):\n    return a"),
        ("t: int = a - b", "t: int = a - b", "t: int = (a)"),
        ("t = text.strip()", "t = text.strip()", "t = (text)"),
        ("t = [1, 2]", "t = [1, 2]", "t = type([1, 2])()"),
        ("same(1)\nsame(1)", "same(1)", "pass\npass"),
    ],
)  # fmt: skip
def test_the_proof_line_itself_is_broken(source: str, line: str, first: str | None) -> None:
    """FR-13, AC-17: by code, at exactly that line, and it still parses."""
    versions = broken(source, line)
    if first is not None:
        assert versions[0] == first
    for version in versions:
        assert version != source


def test_what_an_assert_checks_is_broken_and_not_the_assert() -> None:
    """FR-13: an assert turned round would always fail, which proves nothing."""
    source = "def rank(d):\n    return sorted(d)\nnew = score(rank)\nold = 1\nassert new > old"
    versions = broken(source, "assert new > old")
    assert versions[0] == source.replace("sorted(d)", "d")
    assert all(version.endswith("assert new > old") for version in versions)
    assert broken("new = 0.9\nold = 0.7\nassert new > old", "assert new > old") == []


@pytest.mark.parametrize("line", ["", "y = 2", "import os", "# x = 1"])
def test_a_line_that_is_missing_or_does_nothing_is_not_broken(line: str) -> None:
    assert broken("import os\nx = 1  # x = 1", line) == []


@given(st.text(max_size=60), st.text(max_size=20))
def test_breaking_code_never_crashes(source: str, line: str) -> None:
    """NFR-2: any cell and any quote."""
    find_lines(source, line)
    for version in broken(source, line):
        ast.parse(re.sub(r"(?m)^(\s*)[!%].*$", r"\1pass", version))


def test_a_stray_character_does_not_crash_the_review() -> None:
    """SPEC-005 NFR-2: Python 3.12's tokenizer raises UnicodeDecodeError here."""
    assert find_lines("\r\x80", "x = 1") == ()


def test_a_docstring_does_not_shift_the_lines() -> None:
    assert find_lines('def f():\n    """a\n    b\n    """\n    return go(1)', "return go(1)") == (
        5,
    )


def report(*results: ClaimTestResult, reason: str = "") -> ExecutionReport:
    found = ClaimTestReport(results=results, reason=reason)
    return PASS.model_copy(update={"claim_tests": found})


async def test_the_section_shows_every_claim_and_defuses_its_text() -> None:
    """FR-14, AC-17: worst first, what did not run is shown, and nothing becomes a link."""
    evil = "@team fixes #12 | <img src=x> [a](https://evil.example) `x`"
    claims = [checked(evil), checked("second"), checked("third"), checked("fourth")]
    made = await plan(Writer(*[TEST] * 4), *claims)
    survived = ClaimTestResult(id=1, outcome=ClaimOutcome.NOT_PROVEN, detail="passed", mutation=0)
    section = claim_section(
        made,
        report(
            ClaimTestResult(id=2, outcome=ClaimOutcome.HELD, mutation=0),
            survived,
            ClaimTestResult(id=0, outcome=ClaimOutcome.BROKEN, detail=evil),
        ),
    )
    rows = [line for line in section.splitlines() if line.startswith("| ")][1:]
    assert [row.split(" | ")[0] for row in rows] == [
        *["| broken", "| not proven", "| not run", "| held"]
    ]
    assert "changed: cleaned ==" in rows[1] and "reported no result" in rows[2]
    assert "advice" in section and "@team" not in section and "#12" not in section
    for row in rows:
        outside = "".join(row.split("`")[::2])
        assert "<img" not in outside and "](" not in outside
        assert len(re.findall(r"(?<!\\)\|", row)) == 5


async def test_the_section_says_why_nothing_ran() -> None:
    """FR-14, AC-18."""
    made = await plan(Writer())
    for found, reason in (
        (None, "pending"),
        (FAIL, "did not pass"),
        (report(reason="the runner may be old"), "may be old"),
    ):
        section = claim_section(made, found)
        assert "| not run |" in section and reason in section
    assert claim_section(None, PASS) == ""


def with_claims(run: Run, *found: ClaimTestResult) -> Run:
    """The workflow with claim tests on, for the lesson that its fake author writes."""
    run.claim_tests = ClaimTests(400_000, deadline=10**9, clock=lambda: 0.0)
    line = "words = re.findall("
    review = reviewed(checked(code=line))
    run.reviews = [review] * 3
    run.llm.answers[WrittenTests] = [
        WrittenTests.model_validate(
            {"tests": [{"number": 1, "attack": "a", "code": "assert tokenise('A b') == ['b']"}]}
        )
    ]
    run.runs = [r if r is FAIL else report(*found) for r in run.runs]
    return run


@pytest.mark.parametrize("outcome", list(ClaimOutcome))
def test_no_result_of_a_claim_test_holds_a_lesson_back(outcome: ClaimOutcome) -> None:
    """AC-19, FR-14: ready, not repaired, and shown."""
    run = with_claims(Run(), ClaimTestResult(id=0, outcome=outcome, detail="a part got in"))
    result = run.go()
    assert result.error is None and result.ready
    assert run.publisher.failed == [] and run.publisher.amended == []
    sent, final = run.publisher.published[0][3], run.publisher.ready[0] or ""
    assert len(unpack(sent)["tests"]) == 1 and "pending" in sent
    assert f"| {outcome} |" in final and "a part got in" in final
    assert "reposentinel:claim-tests" not in final


def test_a_repair_sends_matching_tests_before_its_commit() -> None:
    """FR-13: a run reads the description as it is when the commit arrives."""
    run = with_claims(Run(runs=(FAIL, PASS)), ClaimTestResult(id=0, outcome=ClaimOutcome.HELD))
    assert run.go().ready
    ((body, commits),) = run.publisher.updated
    assert commits == 0 and len(run.publisher.amended) == 1
    assert unpack(body)["sha256"] != unpack(run.publisher.published[0][3])["sha256"]


def test_tests_that_cannot_be_sent_do_not_stop_a_repair() -> None:
    """FR-14."""
    run = with_claims(Run(runs=(FAIL, PASS)))

    def refuse(pr_number: int, body: str) -> None:
        raise LessonStoppedError("GitHub failed")

    run.publisher.update_body = refuse  # type: ignore[method-assign]
    assert run.go().ready


def test_with_the_setting_off_nothing_changes() -> None:
    """FR-13, FR-14: no call, no block, no section and no extra update."""
    run = Run(runs=(FAIL, PASS))
    run.reviews = [reviewed()] * 3
    # A call for claim tests would raise: the fake model has no answer for it.
    assert run.go().ready and "writing claim tests" not in run.steps
    body = run.publisher.published[0][3] + (run.publisher.ready[0] or "")
    assert "claim-tests" not in body and "Hidden tests" not in body
    assert run.publisher.updated == []


def test_the_setting_needs_the_claim_reviewer(monkeypatch: pytest.MonkeyPatch) -> None:
    """FR-13: refused at startup, without printing the other settings."""
    monkeypatch.setenv("CLAIM_TESTS", "on")
    monkeypatch.setenv("GITHUB_PAT", "very-secret-token")
    with pytest.raises(ValidationError, match="LESSON_REVIEWER=claims") as error:
        Settings(_env_file=None)
    assert "very-secret" not in str(error.value)
    monkeypatch.setenv("LESSON_REVIEWER", "claims")
    made = runs(None)
    made._s = Settings(_env_file=None, github_repo_url="https://github.com/o/hub")
    assert made._lesson_workflow("run", MagicMock(), {}, 99.0).claim_tests is not None
    monkeypatch.setenv("CLAIM_TESTS", "off")
    made._s = Settings(_env_file=None, github_repo_url="https://github.com/o/hub")
    assert made._lesson_workflow("run", MagicMock(), {}, 99.0).claim_tests is None


async def test_a_run_that_is_stopped_is_not_held_up() -> None:
    """NFR-1: the run's own time limit still works during the call."""
    with pytest.raises(asyncio.CancelledError):
        await plan(Writer(error=asyncio.CancelledError()))


def _named(progress: LessonProgress) -> dict[str, str]:
    return {signal.name: signal.detail for signal in claim_signals(progress)}


def test_a_description_without_room_says_so_and_shows_in_the_health() -> None:
    """FR-14: the tests were dropped with only a log line, and the runner was blamed."""
    run = with_claims(Run())
    with patch.object(claim_tests, "MAX_BODY", 10):
        result = run.go()
    assert result.ready and "did not fit" in (run.publisher.ready[0] or "")
    assert "did not fit" in _named(result)["claim_tests_not_run"]


def test_claim_tests_that_ran_leave_the_run_healthy() -> None:
    """FR-14: whatever they found, they are advice."""
    held = ClaimTestResult(id=0, outcome=ClaimOutcome.BROKEN)
    assert _named(with_claims(Run(), held).go()) == {}
    silent = with_claims(Run())
    silent.runs = [PASS]
    assert "no result" in _named(silent.go())["claim_tests_not_run"]


def test_a_central_claim_that_nobody_checked_degrades_the_run() -> None:
    """SPEC-005 FR-10: the lesson may pass, but not silently."""
    left = checked(verdict="unchecked", evidence="no tokens left")
    progress = LessonProgress(review=reviewed(left, checked()))
    assert "1 central claims" in _named(progress)["claims_not_checked"]
    assert _named(LessonProgress(review=reviewed(checked()))) == {}

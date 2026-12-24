"""What the reader of a pull request should check first (SPEC-005 FR-15, FR-16, AC-20 to AC-22)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from markdown_it import MarkdownIt

from reposentinel.curriculum.models import LessonFormat, PlacedOrder
from reposentinel.lessons.check_first import MAX_ENTRIES, check_first, keep_claims
from reposentinel.lessons.draft_pr import MAX_BODY_CHARS, build_body
from reposentinel.lessons.models import (
    Cell,
    CheckedClaim,
    Claim,
    ClaimAdvice,
    ExecutionReport,
    LessonDraft,
    OfficialPage,
    ResearchNotes,
    ReviewIssue,
    ReviewReport,
    RunOutcome,
    SourceText,
)
from reposentinel.lessons.notebook_edit import build_notebook
from reposentinel.schemas.core import LLMUsage
from tests.test_lesson_author import EXAMPLE_PATH, notes, placed

SCORES: dict[str, Any] = {"accuracy": 5, "depth": 4, "teaching": 4, "grounding": 5, "passed": True}
URL = notes().sources[0].url
PASSED = ExecutionReport(outcome=RunOutcome.PASSED)


def checked(text: str, **changes: Any) -> CheckedClaim:
    base = {"text": text, "place": "cell 1", "kind": "code", "is_central": True, "verdict": "yes"}
    return CheckedClaim.model_validate(base | changes)


def report(*claims: CheckedClaim) -> ReviewReport:
    return ReviewReport(claims=claims, passed=True)


def issue(problem: str, severity: str = "minor", location: str = "cell 1") -> ReviewIssue:
    return ReviewIssue.model_validate(
        {"location": location, "problem": problem, "fix": "f", "severity": severity}
    )


def notebook(*sources: str) -> str:
    """Code cells start with ``code:``. The Colab badge is cell 0."""
    cells = [
        Cell(kind="code" if s.startswith("code:") else "markdown", source=s.removeprefix("code:"))
        for s in sources
    ]
    return build_notebook(cells, EXAMPLE_PATH)


def lesson(*sources: str, page: str | None = None, untested: tuple[str, ...] = ()) -> LessonDraft:
    kind = LessonFormat.NOTEBOOK if page is None else LessonFormat.MARKDOWN
    content = notebook(*sources) if page is None else page
    return LessonDraft(path=EXAMPLE_PATH, format=kind, content=content, untested_notes=untested)


def show(
    review: ReviewReport | None = None,
    draft: LessonDraft | None = None,
    execution: ExecutionReport | None = PASSED,
    found: ResearchNotes | None = None,
    original: str | None = None,
    advice: ClaimAdvice | None = None,
) -> str:
    return check_first(
        placed(),
        found or notes(),
        review or ReviewReport(**SCORES),
        draft or lesson("Text."),
        execution,
        original,
        advice,
    )


def entries(section: str) -> list[str]:
    return [line for line in section.splitlines() if line[:1].isdigit()]


def test_the_riskiest_claims_come_first_with_cell_and_source() -> None:
    """SPEC-005 FR-15: the documented order, at most five, each with its cell and source."""
    claims = [
        checked("plain central", place="cell 9"),
        checked("Released in 2025", kind="fact", is_central=False),
        checked("it is safe", kind="safety", is_central=False),
        checked("never judged", verdict="unchecked"),
        checked("maybe", verdict="unclear", place="cell 4", kind="fact", source=URL),
        checked("wrong", verdict="no", place="cell 7"),
    ]
    section = show(report(*claims))
    found = entries(section)
    wanted = ["wrong", "maybe", "never judged", "it is safe", "Released in 2025"]
    assert len(found) == MAX_ENTRIES == 5
    for line, text in zip(found, wanted, strict=True):
        assert f"`{text}`" in line
    assert "`cell 7`" in found[0] and "the lesson itself" in found[0]
    assert "`cell 4`" in found[1] and f"<{URL}>" in found[1]
    assert "source: none given" in found[4]
    assert section.startswith("## Check these first\n") and "not complete" in section
    assert "plain central" not in section


@pytest.mark.parametrize(
    ("claim", "is_shown"),
    [
        (checked("x", kind="quote", place="research notes", is_central=False), False),
        (checked("x", kind="quote", is_central=False, verdict="unclear"), False),
        (checked("x", kind="quote", is_central=False, verdict="no"), True),
        (checked("x", kind="objective", place="whole lesson"), False),
        (checked("x", kind="objective", verdict="unclear"), True),
        (checked("x", is_central=False), False),
        (checked("x", is_central=False, verdict="no"), True),
        (checked("x"), True),
    ],
)
def test_claims_that_do_not_matter_are_left_out(claim: CheckedClaim, is_shown: bool) -> None:
    """SPEC-005 FR-15: a research note counts only if its quote does not support it."""
    assert bool(entries(show(report(claim)))) is is_shown


def test_the_score_reviewer_gives_issues_then_sentences_of_the_lesson() -> None:
    """SPEC-005 FR-15: without claims, what exists is used, and it is quoted word for word."""
    draft = lesson(
        "## Speed\nBM25 is faster than a\ndense index. Text without any claim.",
        "The [new release](https://docs.example/v9.9.9) came in 2025.",
        "code:x = 1  # faster than y",
    )
    review = ReviewReport(**SCORES, issues=(issue("small gap"), issue("bad idf", "blocker")))
    section = show(review, draft)
    found = entries(section)
    assert ["bad idf" in found[0], "small gap" in found[1]] == [True, True]
    assert "`BM25 is faster than a dense index.`" in found[2] and "`cell 1`" in found[2]
    assert "`The new release came in 2025.`" in found[3] and "none given" in found[3]
    assert len(found) == 4 and "word search" in section


def test_a_dated_sentence_names_the_research_note_that_has_its_version() -> None:
    """SPEC-005 FR-15: the note's page is the source; a number that no note has comes first."""
    known = notes("Counter changed in version 3.12 of the language.")
    draft = lesson("Counter changed in Python 3.12.", "Python 3.13 changed it again.")
    first, second = entries(show(draft=draft, found=known))
    assert "3.13" in first and "none given" in first
    assert "3.12" in second and f"<{URL}>" in second


@pytest.mark.parametrize(
    "text",
    [
        "We set k1 to 1.5 and b to 0.75.",
        "This is not production-ready.",
        "Is it faster than the other?",
        "## References\n- [A page of 2025](https://docs.example/a)",
        "```python\nx = 'faster than 2025'\n```",
    ],
)
def test_no_claim_is_made_out_of_ordinary_text(text: str) -> None:
    """SPEC-005 FR-15: fewer entries, or none, instead of an invented one."""
    section = show(draft=lesson(text))
    assert entries(section) == [] and "No claim stood out" in section


def test_an_edit_shows_sentences_that_it_added() -> None:
    """SPEC-005 FR-15: the old text of a deepened lesson was reviewed before."""
    old = "The old index is faster than a scan."
    new = "The new index is cheaper than the old one."
    (only,) = entries(show(draft=lesson(old, new), original=notebook(old)))
    assert "cheaper" in only
    page = lesson(page=f"# T\n\n{old}\n\n{new}\n")
    (only,) = entries(show(draft=page, original=f"# T\n\n{old}\n"))
    assert "cheaper" in only and " T`, source" in only


def test_simulated_parts_are_found_by_a_word_search() -> None:
    """SPEC-005 FR-15: one line of each cell, and the text says how it was found."""
    section = show(draft=lesson("We simulate the queue.", "code:x = 1\nclass FakeLLM: ...", "Hi."))
    simulated = section.partition("only simulates")[2].partition("**Not tested")[0]
    assert "word search" in simulated
    assert "`cell 1`: `We simulate the queue.`" in simulated
    assert "`cell 2`: `class FakeLLM: ...`" in simulated and "cell 3" not in simulated


def test_what_was_not_tested_is_said() -> None:
    """SPEC-005 FR-15: skipped cells with their reason, and what the author's code shows."""
    execution = ExecutionReport(
        outcome=RunOutcome.NOT_FULLY_TESTED,
        skipped_cells=(3, 5),
        error="cell 3: no network\ncell 5: package torch is missing",
    )
    section = show(draft=lesson("T", untested=("cell 2: needs X_API_KEY",)), execution=execution)
    untested = section.partition("**Not tested")[2]
    for text in ("3, 5", "no network", "torch is missing", "needs X_API_KEY"):
        assert text in untested


@pytest.mark.parametrize(
    ("draft", "execution", "text"),
    [
        (lesson("T"), None, "has not finished running"),
        (lesson("T"), PASSED, "No cell was skipped"),
        (
            lesson("T"),
            ExecutionReport(outcome=RunOutcome.FAILED, failed_cell=3, error="boom"),
            "failed, at cell 3",
        ),
        (lesson(page="# T\n\nText."), None, "a page without code"),
        (lesson(page="# T\n\n```python\nx = 1\n```\n"), None, "code on this page was never run"),
    ],
)
def test_every_kind_of_run_is_described(
    draft: LessonDraft, execution: ExecutionReport | None, text: str
) -> None:
    """SPEC-005 FR-15: pending, passed, failed, and pages with and without code."""
    assert text in show(draft=draft, execution=execution)


def test_the_closest_lessons_are_listed_and_long_lists_are_cut() -> None:
    """SPEC-005 FR-15: the reader can compare, and the section stays short."""
    untested = tuple(f"cell {n}: mocked" for n in range(40))
    section = show(draft=lesson("T", untested=untested))
    assert f"`{placed().order.closest_lessons[0]}`" in section
    assert "cell 39" not in section and "more" in section


def advise(*claims: CheckedClaim) -> ClaimAdvice:
    return ClaimAdvice(claims=claims)


def doubt(text: str, **changes: Any) -> CheckedClaim:
    return checked(text, **({"verdict": "no", "evidence": f"why {text}"} | changes))


FAST = "BM25 is faster than a scan."
SCORED = ReviewReport(**SCORES, issues=(issue("small gap"), issue("bad idf", "blocker")))
TODAY = """## Check these first

The reviewer listed no claims, so these are the problems it reported and then sentences of the \
lesson found by a word search, riskiest first. This list is not complete: an error can be \
anywhere in the lesson.

1. Blocker that the reviewer reported: `bad idf` (`cell 1`, source: the lesson itself)
2. Minor issue of the reviewer: `small gap` (`cell 1`, source: the lesson itself)
3. Comparison in the text: `BM25 is faster than a scan.` (`cell 1`, source: the lesson itself)

**What the lesson only simulates**: a word search for "simulated", "mock", "fake" and similar \
words found nothing.
"""


def test_without_advice_the_section_is_as_before() -> None:
    """FR-15, FR-16, SPEC-005: the text of a run without a second look does not change."""
    assert show(SCORED, lesson(FAST)).startswith(TODAY)


@pytest.mark.parametrize(
    "advice", [ClaimAdvice(failure="no tokens"), ClaimAdvice(claims=(doubt("other"),))]
)
def test_advice_is_not_used_if_the_reviewer_listed_claims(advice: ClaimAdvice) -> None:
    """FR-16, SPEC-005: the claim reviewer decided, so its own claims are shown as before."""
    review = report(doubt("wrong"), checked("fine"))
    assert show(review, advice=advice) == show(review)
    assert "why wrong" not in show(review)


def test_a_failed_second_look_is_said_near_the_top() -> None:
    """FR-16, AC-22, SPEC-005: one more line with the reason, and the rest is as before."""
    section = show(SCORED, lesson(FAST), advice=ClaimAdvice(failure="no tokens left"))
    head, warning, rest = section.split("\n\n", 2)
    assert f"{head}\n\n{rest}" == show(SCORED, lesson(FAST))
    assert "not checked" in warning and "did not finish: `no tokens left`" in warning
    assert "No doubt" not in section and "found no doubt" not in section


def test_doubts_come_first_with_their_reasons() -> None:
    """FR-16, AC-21, SPEC-005: doubts, then blockers, minor issues and sentences of the lesson."""
    advice = advise(
        doubt("small", is_central=False, place="cell 8"),
        doubt("maybe", verdict="unclear", kind="fact", source=URL, place="cell 4"),
        checked("judged fine", evidence="seen"),
        doubt("wrong", place="cell 7"),
    )
    section = show(SCORED, lesson(FAST), advice=advice)
    found = entries(section)
    wanted = ["wrong", "maybe", "small", "bad idf", "small gap"]
    assert len(found) == MAX_ENTRIES
    for line, text in zip(found, wanted, strict=True):
        assert f"`{text}`" in line
    assert "`cell 7`" in found[0] and "judged wrong" in found[0]
    assert "not confirmed" in found[1] and f"source: <{URL}>" in found[1]
    for line, text in zip(found[:3], wanted, strict=False):
        assert line.endswith(f"Reason: `why {text}`")
    assert "Reason" not in "".join(found[3:])
    assert "judged fine" not in section and "More claims" not in section


def test_sentences_of_the_lesson_fill_the_room_that_is_left() -> None:
    """FR-16, AC-21, SPEC-005: a risk number of one group never beats the group before it."""
    advice = advise(doubt("small", is_central=False, verdict="unclear"))
    found = entries(show(SCORED, lesson(FAST), advice=advice))
    assert ["small" in found[0], "bad idf" in found[1], "small gap" in found[2]] == [True] * 3
    assert FAST in found[3] and len(found) == 4


def test_the_introduction_says_what_the_advice_is_worth() -> None:
    """FR-15, FR-16, AC-21, SPEC-005: advice, fallible, and not complete."""
    intro = show(advice=advise(doubt("wrong"))).split("\n\n")[1]
    for text in (
        "second reviewer judged the claims of this lesson one by one",
        "advice and it stopped nothing",
        "can be wrong",
        "doubted statements that were right",
        "not complete",
    ):
        assert text in intro


def test_one_statement_is_shown_once() -> None:
    """FR-16, AC-21, SPEC-005: marks and case do not make it another; the worst verdict stays."""
    advice = advise(
        doubt("bm25 is **faster** than a `scan`", verdict="unclear", place="cell 3"),
        doubt("BM25 is faster than a scan", place="cell 1"),
    )
    section = show(draft=lesson(FAST), advice=advice)
    (only,) = entries(section)
    assert "judged wrong" in only and "cell 3" not in section


def test_statements_that_differ_in_a_sign_are_both_shown() -> None:
    """FR-16, AC-21, SPEC-005: "x > 1" does not hide "x < 1"."""
    assert len(entries(show(advice=advise(doubt("x > 1"), doubt("x < 1"))))) == 2


@pytest.mark.parametrize(
    ("count", "more", "hidden"), [(5, 0, 0), (6, 1, 0), (15, 10, 0), (18, 10, 3)]
)
def test_doubts_that_do_not_fit_are_listed_below(count: int, more: int, hidden: int) -> None:
    """FR-16, AC-21, SPEC-005: up to ten more with place and text, then the number left out."""
    doubts = [doubt(f"claim {n}", place=f"cell {n}") for n in range(count)]
    section = show(advice=advise(*doubts))
    assert [f"`claim {n}`" in line for n, line in enumerate(entries(section))] == [True] * 5
    below = section.partition("second reviewer doubted**:")[2].partition("**What")[0]
    lines = [line for line in below.splitlines() if line.startswith("- `")]
    assert lines == [f"- `cell {n}`: `claim {n}`" for n in range(5, 5 + more)]
    assert ("More claims" in section) is (more > 0)
    assert (f"not shown here: {hidden}" in below) is (hidden > 0)


def test_unchecked_central_claims_are_counted() -> None:
    """FR-16, AC-22, SPEC-005: a claim that was not judged never looks like a good one."""
    left = [checked(f"c{n}", verdict="unchecked", is_central=n < 3) for n in range(5)]
    section = show(advice=advise(doubt("wrong"), *left))
    wanted = "Not checked by the second reviewer**: 5 of 6 claims and research notes, 3 of them"
    assert wanted in section and len(entries(section)) == 1
    assert ": 2 of 3 claims and research notes, 0 of" in show(
        advice=advise(doubt("wrong"), *left[3:])
    )
    assert "Not checked by" not in show(advice=advise(doubt("wrong")))


def test_text_that_speaks_to_the_reviewer_comes_first() -> None:
    """FR-16, NFR-2, SPEC-005: a lesson that talks to its judge must not look clean."""
    message = ReviewIssue(
        location="cell 2",
        problem="speaks: [ok](https://evil.example) @bob",
        fix="",
        severity="minor",
    )
    advice = ClaimAdvice(claims=(checked("fine"),), messages=(message,))
    section = show(advice=advice)
    assert "`speaks: [ok]" in entries(section)[0]
    assert "https://evil" not in section and "@bob" not in section
    assert "May have influenced" in entries(section)[0] and "found no doubt" not in section


def test_one_problem_in_two_places_is_shown_twice() -> None:
    """FR-16, SPEC-005: advice does not hide what the first reviewer reported."""
    same = [
        ReviewIssue(location=f"cell {n}", problem="not explained", fix="", severity="minor")
        for n in (3, 7)
    ]
    review = ReviewReport(**{**SCORES, "issues": tuple(same)})
    assert len(entries(show(review, advice=advise(checked("fine"))))) == 2


def test_no_doubt_is_not_shown_as_no_error() -> None:
    """FR-16, AC-21, SPEC-005: the other places to look stay, and the limits are said."""
    section = show(SCORED, lesson(FAST), advice=advise(checked("fine")))
    assert "found no doubt" in section and "does not mean that there is no error" in section
    assert entries(section) == entries(show(SCORED, lesson(FAST)))


@pytest.mark.parametrize(
    "claims",
    [
        (),
        (checked("a", verdict="unchecked"),),
        (checked("n", kind="quote", is_central=False, place="research notes"),),
    ],
)
def test_nothing_judged_is_not_shown_as_no_doubt(claims: tuple[CheckedClaim, ...]) -> None:
    """FR-16, AC-22, SPEC-005: an empty or unfinished look says that nothing is known."""
    section = show(advice=advise(*claims))
    assert "judged none" in section and "found no doubt" not in section


def test_unconfirmed_research_notes_are_only_counted() -> None:
    """FR-15, FR-16, SPEC-005: such a note says nothing about the lesson, but it is not hidden."""
    note = doubt("note", kind="quote", verdict="unclear", is_central=False)
    section = show(advice=advise(checked("fine"), note))
    assert entries(section) == [] and "could not confirm, not listed above: 1." in section


def test_a_missing_reason_is_said_and_a_long_one_is_cut() -> None:
    """FR-16, AC-21, SPEC-005: the reader sees that the judge gave no reason."""
    first, second = entries(
        show(advice=advise(doubt("a", evidence=" "), doubt("b", evidence="y" * 5_000)))
    )
    assert "Reason: `no reason was given`" in first
    assert "y" * 200 in second and len(second) < 600


def test_a_page_that_code_did_not_read_is_no_link() -> None:
    """FR-16, AC-20, SPEC-005: the source of a doubt comes from a model."""
    section = show(advice=advise(doubt("a", kind="fact", source="https://evil.example/x")))
    assert "<https" not in section and "source: `https:" in section


@pytest.mark.parametrize("char", ["@", "|", "`", "x", "\n#"])
def test_a_large_advice_fits_into_the_description(char: str) -> None:
    """FR-16, AC-20, SPEC-005: other sections are cut before the doubts are."""
    long = char * 3_000
    claims = [doubt(f"{n} {long}", place=f"{n} {long}", evidence=long) for n in range(300)]
    review = ReviewReport(**SCORES, issues=(issue(long, location=long),) * 200)
    first = show(review, advice=advise(*claims))
    body = build_body(placed(), notes(), review, PASSED, LLMUsage(), first=first)
    assert len(body) <= MAX_BODY_CHARS
    assert body.startswith(f"{first}\n\n## Why") and "not shown here: 285" in first
    assert "## Cost" in body


BEFORE = notebook("intro", "code:x = 1", "code:y = 2", "end")


def test_a_repair_keeps_the_claims_of_cells_it_did_not_change() -> None:
    """SPEC-005 FR-15: a cell that moved keeps its claim under its new number."""
    earlier = (
        checked("about intro", place="cell 1"),
        checked("about x", place="cell 2", verdict="unclear"),
        checked("about y", place="cell 3"),
        checked("about end", place="cell 4"),
        checked("whole", place="whole lesson", kind="objective"),
        checked("somewhere", place="unknown place"),
    )
    after = notebook("intro", "added", "code:x = 1", "code:y = 3", "end")
    new = report(
        checked("about y now", place="cell 4", verdict="no"),
        checked("whole", place="whole lesson", kind="objective", verdict="unclear"),
    )
    merged = keep_claims(earlier, new, BEFORE, after)
    assert [(c.text, c.place, c.verdict) for c in merged.claims] == [
        ("about y now", "cell 4", "no"),
        ("whole", "whole lesson", "unclear"),
        ("about intro", "cell 1", "yes"),
        ("about x", "cell 3", "unclear"),
        ("about end", "cell 5", "yes"),
        ("somewhere", "unknown place", "yes"),
    ]
    assert merged.passed == new.passed and merged.issues == new.issues


def test_nothing_is_merged_after_a_full_review() -> None:
    """SPEC-005 FR-15: a review of the whole lesson replaces the earlier one."""
    new = report(checked("new"))
    assert keep_claims((checked("old"),), new, None, BEFORE) == new


@given(st.lists(st.sampled_from("abcd"), max_size=6), st.lists(st.sampled_from("abcd"), max_size=6))
def test_a_kept_claim_always_points_at_the_same_text(old: list[str], new: list[str]) -> None:
    """SPEC-005 FR-15: whatever the repair did, a claim never moves to another cell's text."""
    earlier = tuple(checked(text, place=f"cell {n}") for n, text in enumerate(old, 1))
    merged = keep_claims(earlier, report(), notebook(*old), notebook(*new))
    for claim in merged.claims:
        assert new[int(claim.place.removeprefix("cell ")) - 1] == claim.text
    if old == new:
        assert merged.claims == earlier


_PARSER = MarkdownIt("commonmark").enable("table")
_ALLOWED = {"text", "code_inline", "softbreak", "strong_open", "strong_close"}
_HOSTILE = st.lists(
    st.sampled_from(
        [
            *("@team", "#12", "GH-7", "o/r#3", "`", "``", "<img src=x>", "](https://evil.example)"),
            *("[a](javascript:x)", "https://evil.example", "www.evil.example", "<!--", "-->"),
            *("\n", "\n\n", "\n# Head\n", "\n---\n", "\n| a | b |\n", "\n```\n", "|", "\\", "**"),
            *("password=x", "?key=x", "bearer aaaaaaaaaaaaaaaa", "a://b:c d@", "\u2028", "$x$"),
            *(" is faster than ", " in 2025 ", " simulated ", "1. ", "## Failed", "<b>", "&lt;"),
        ]
    )
    | st.text(max_size=8),
    max_size=10,
).map("".join)


def _hostile_body(
    evil: str, has_claims: bool, is_page: bool, advice: ClaimAdvice | None = None
) -> str:
    order = placed().order.model_copy(update={"closest_lessons": (evil,), "rationale": evil})
    where: PlacedOrder = placed().model_copy(update={"order": order, "note": evil})
    source = SourceText(url=URL, title=evil, text=evil, kind="docs")
    bad = SourceText(url=f"https://e.example/{evil}@x", title=evil, text=evil, kind="docs")
    page = OfficialPage(technology=evil, url=bad.url, version=evil, checked=date(2026, 1, 2))
    found = ResearchNotes(
        sources=(source, bad),
        claims=(Claim(text=evil, source_url=bad.url, quote=evil),),
        official=(page,),
    )
    claims = (
        checked(evil, place=evil, kind="fact", source=f"https://evil.example/{evil}"),
        checked(evil, place=evil, kind="fact", source="https://evil.example/", verdict="no"),
        checked(evil, place=evil, verdict="unclear"),
    )
    review = ReviewReport(issues=(issue(evil, location=evil),), passed=True)
    review = review.model_copy(update={"claims": claims if has_claims else ()})
    draft = lesson(page=evil, untested=(evil,)) if is_page else lesson(evil, f"code:{evil}")
    execution = ExecutionReport(outcome=RunOutcome.NOT_FULLY_TESTED, error=evil, run_url=evil)
    first = check_first(where, found, review, draft, execution, advice=advice)
    usage = LLMUsage(total_tokens=1, cost_usd=0.5)
    return build_body(where, found, review, execution, usage, (evil,), (evil,), first=first)


def _outside_code(body: str) -> Iterator[str]:
    """Checks the structure and yields the text that GitHub would act on."""
    is_link = False
    for token in _PARSER.parse(body):
        assert token.type not in ("html_block", "fence", "code_block", "hr"), body
        for child in token.children or ():
            if child.type in ("link_open", "link_close"):
                is_link = child.type == "link_open"
                assert not is_link or child.attrs["href"] == URL, body
                continue
            assert child.type in _ALLOWED, body
            if child.type == "text" and not is_link:
                yield child.content


@settings(max_examples=300, deadline=None)
@given(_HOSTILE, st.booleans(), st.booleans())
def test_untrusted_text_has_no_effect(evil: str, has_claims: bool, is_page: bool) -> None:
    """SPEC-005 AC-20: no link, mention, HTML or Markdown structure, whatever the text."""
    body = _hostile_body(evil, has_claims, is_page)
    calm = _hostile_body("calm", has_claims, is_page)
    assert body.startswith("## Check these first\n")
    headings = [[line for line in b.splitlines() if line.startswith("#")] for b in (body, calm)]
    assert headings[0] == headings[1]
    for text in _outside_code(body):
        assert "@" not in text and "://" not in text and "www." not in text, body
        assert "#" not in text and "evil" not in text, body


def _hostile_advice(evil: str, count: int) -> ClaimAdvice:
    """The numbers keep the claims apart, so that the list below the first five is used too."""
    return ClaimAdvice(
        claims=tuple(
            doubt(
                f"{evil}{n}",
                place=evil,
                kind="fact",
                source=f"https://evil.example/{evil}",
                evidence=evil,
            )
            for n in range(count)
        )
    )


@settings(max_examples=300, deadline=None)
@given(_HOSTILE, st.sampled_from([0, 2, 20]))
def test_untrusted_advice_has_no_effect(evil: str, count: int) -> None:
    """FR-16, AC-20, SPEC-005: the same for claims, places, sources, reasons and failures."""
    advice = _hostile_advice(evil, count) if count else ClaimAdvice(failure=evil or "x")
    calm = _hostile_advice("calm", count) if count else ClaimAdvice(failure="calm")
    body = _hostile_body(evil, False, False, advice)
    plain = _hostile_body("calm", False, False, calm)
    headings = [[line for line in b.splitlines() if line.startswith("#")] for b in (body, plain)]
    assert headings[0] == headings[1]
    for text in _outside_code(body):
        assert "@" not in text and "://" not in text and "www." not in text, body
        assert "#" not in text and "evil" not in text, body

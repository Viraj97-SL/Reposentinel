"""The benchmark report: counts only, because six lessons cannot prove a rate (SPEC-005, FR-2)."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial

from reposentinel.evals.label_matching import Matches, match_issues
from reposentinel.evals.lesson_set import ERROR_TYPES, BenchmarkLesson, Label
from reposentinel.lessons.models import ReviewIssue, ReviewReport
from reposentinel.schemas.core import LLMUsage
from reposentinel.utils.redact import redact
from reposentinel.utils.untrusted import clean_text

_MAX_TEXT = 400

_LIMITS = """## Limits
- The research notes of these lessons were not saved. The reviewer got the abstracts of the sources
  named in each pull request instead. A web page without an abstract is left out. So a low grounding
  score, or a fact called unsupported, can come from missing notes and not from the lesson.
- The notes are the same for both versions. Sources that a correction added are not in them.
- The work orders were not saved. Each version is judged by the title and objectives it states.
- An issue counts as an error found if it names a cell of the error, or the whole lesson, and has one
  of its words. This can be wrong in both directions: read the matches and the unmatched issues.
- The labels are the errors that the corrections removed. The lessons can have others.
- The corrected lessons can still have errors: an AI assistant helped to correct them.
- The score reviewer was improved with the lessons of PRs 31 and 33 to 36 (see 2026-12-23-reviewer.md),
  and the claim reviewer was written after all six were corrected. So "held out" protects only against
  later prompt changes.
- Six lessons, reviewed once each, are too few to prove a rate. A second run can differ."""


@dataclass(frozen=True)
class ReviewResult:
    """What came of one review: a report, or the reason why there is none."""

    report: ReviewReport | None = None
    failure: str = ""


@dataclass(frozen=True)
class LessonResult:
    lesson: BenchmarkLesson
    generated: ReviewResult
    corrected: ReviewResult
    usage: LLMUsage

    @property
    def matches(self) -> Matches:
        issues = self.generated.report.issues if self.generated.report else ()
        return match_issues(self.lesson.labels, issues, self.lesson.generated.cells)

    @property
    def reviews(self) -> tuple[ReviewResult, ReviewResult]:
        return self.generated, self.corrected


_Count = Callable[[Sequence[LessonResult]], str]


def render_report(reviewer: str, model: str, results: Sequence[LessonResult]) -> str:
    """Markdown. Text from a model or a lesson is only ever shown as code."""
    today = datetime.now(UTC).date()
    names = ", ".join(result.lesson.id for result in results)
    sections = [
        f"# Lesson benchmark: `{reviewer}` reviewer, {today} (SPEC-005, FR-2)",
        f"- Model: {_code(model)}\n- Lessons: {names}. Each was reviewed as generated and as corrected.",
        _summary(results),
        _by_type(results),
        _by_lesson(results),
        "## Known errors and what the reviewer said",
        *(_errors(result) for result in results),
        "## Issues for a person to judge",
        *(_unmatched(result) for result in results),
        _LIMITS,
    ]
    return "\n\n".join(sections) + "\n"


def _table(title: str, first: str, rows: dict[str, _Count], results: Sequence[LessonResult]) -> str:
    """One column each for the lessons to develop with, the held-out ones and all."""
    held_out = [result for result in results if result.lesson.held_out]
    others = [result for result in results if not result.lesson.held_out]
    lines = [f"## {title}", "", f"| {first} | Development | Held out | All |", "|---|---|---|---|"]
    lines += [
        f"| {name} | {count(others)} | {count(held_out)} | {count(results)} |"
        for name, count in rows.items()
    ]
    return "\n".join(lines)


def _summary(results: Sequence[LessonResult]) -> str:
    rows: dict[str, _Count] = {
        "Errors caught": _caught,
        "Errors caught by a blocker": partial(_caught, blockers_only=True),
        "Generated lessons rejected": lambda group: _rejected([r.generated for r in group]),
        "Corrected lessons wrongly rejected": lambda group: _rejected([r.corrected for r in group]),
        "Reviews not finished": _unfinished,
        "Tokens": lambda group: f"{sum(r.usage.total_tokens for r in group):,}",
        "Cost": lambda group: f"${sum(r.usage.cost_usd for r in group):.2f}",
    }
    return _table("Result", "", rows, results)


def _by_type(results: Sequence[LessonResult]) -> str:
    rows: dict[str, _Count] = {name: partial(_caught, error_type=name) for name in ERROR_TYPES}
    return _table("Errors caught by type", "Type", rows, results)


def _caught(
    results: Sequence[LessonResult], error_type: str | None = None, blockers_only: bool = False
) -> str:
    """Errors found, of those in lessons that were really reviewed."""
    total = found = 0
    for result in results:
        if result.generated.report is None:
            continue
        caught = result.matches.caught
        for label in result.lesson.labels:
            if error_type not in (None, label.type):
                continue
            total += 1
            hits = caught.get(label.id, ())
            found += any(not blockers_only or hit.severity == "blocker" for hit in hits)
    return f"{found} of {total}"


def _rejected(reviews: Sequence[ReviewResult]) -> str:
    reports = [review.report for review in reviews if review.report]
    return f"{sum(not report.passed for report in reports)} of {len(reports)}"


def _unfinished(results: Sequence[LessonResult]) -> str:
    reviews = [review for result in results for review in result.reviews]
    return f"{sum(review.report is None for review in reviews)} of {len(reviews)}"


def _by_lesson(results: Sequence[LessonResult]) -> str:
    lines = [
        "## By lesson",
        "",
        "Scores are accuracy, depth, teaching and grounding.",
        "",
        "| Lesson | Set | As generated | As corrected | Errors caught | Tokens | Cost |",
        "|---|---|---|---|---|---|---|",
    ]
    for result in results:
        cells = (
            result.lesson.id,
            "held out" if result.lesson.held_out else "development",
            _verdict(result.generated),
            _verdict(result.corrected),
            _caught([result]),
            f"{result.usage.total_tokens:,}",
            f"${result.usage.cost_usd:.2f}",
        )
        lines.append(f"| {' | '.join(cells)} |")
    return "\n".join(lines)


def _verdict(review: ReviewResult) -> str:
    report = review.report
    if report is None:
        return "not reviewed"
    blockers = sum(issue.severity == "blocker" for issue in report.issues)
    text = f"{'passed' if report.passed else 'rejected'}, blockers: {blockers}"
    if report.is_scored:
        scores = (report.accuracy, report.depth, report.teaching, report.grounding)
        text += f", scores: {' '.join(str(score) for score in scores)}"
    return text


def _errors(result: LessonResult) -> str:
    lines = [f"### {result.lesson.id}", ""]
    if result.generated.report is None:
        return "\n".join([*lines, f"Not reviewed: {_code(result.generated.failure)}"])
    caught = result.matches.caught
    for label in result.lesson.labels:
        lines += _error(label, caught.get(label.id, ()))
    return "\n".join(lines)


def _error(label: Label, hits: Sequence[ReviewIssue]) -> Iterator[str]:
    state = "caught" if hits else "**missed**"
    yield f"- {state}: {label.id}, {label.type}, {label.place}: {_code(label.error)}"
    yield from (f"  - {_issue(hit)}" for hit in hits)


def _unmatched(result: LessonResult) -> str:
    report = result.corrected.report
    corrected = [_issue(issue) for issue in report.issues] if report else []
    if report is None:
        corrected = [f"not reviewed: {_code(result.corrected.failure)}"]
    parts = {
        "As generated, not a known error": [_issue(i) for i in result.matches.unmatched],
        "As corrected, every issue": corrected,
    }
    lines = [f"### {result.lesson.id}"]
    for title, items in parts.items():
        lines += ["", f"{title}:", "", *(f"- {item}" for item in items or ["none"])]
    return "\n".join(lines)


def _issue(issue: ReviewIssue) -> str:
    return f"{issue.severity}, {_code(issue.location)}: {_code(issue.problem)}"


def _code(text: str) -> str:
    """Untrusted text on one line, where no link, mention, HTML or heading can work."""
    line = " ".join(redact(clean_text(text)).split()).replace("`", "'")
    shown = line if len(line) <= _MAX_TEXT else f"{line[:_MAX_TEXT]}..."
    return f"`{shown or '(empty)'}`"

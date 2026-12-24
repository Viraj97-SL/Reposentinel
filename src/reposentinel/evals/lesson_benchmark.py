"""Measures a lesson reviewer on six real lessons (SPEC-005, FR-2).

    python -m reposentinel.evals.lesson_benchmark --reviewer claims

It asks a paid model, so the owner runs it by hand and never CI.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from reposentinel.config.settings import Settings, get_settings
from reposentinel.curriculum.models import PlacedOrder
from reposentinel.evals.lesson_report import LessonResult, ReviewResult, render_report
from reposentinel.evals.lesson_set import SET_FOLDER, BenchmarkLesson, LessonVersion, load_lessons
from reposentinel.lessons.claim_review import review_claims
from reposentinel.lessons.llm import BudgetedLLM, LessonLLM
from reposentinel.lessons.models import (
    LessonDraft,
    LessonStoppedError,
    ResearchNotes,
    ReviewReport,
)
from reposentinel.lessons.reviewer import review
from reposentinel.schemas.core import LLMUsage
from reposentinel.services.llm_factory import estimate_cost
from reposentinel.utils.logging import get_logger
from reposentinel.utils.redact import register_secrets

log = get_logger(__name__)

# Two reviews: a claim review may use 110,000 tokens, and a call needs room to start.
LESSON_TOKENS = 300_000
LESSON_SECONDS = 45 * 60
_REFUSED = 2


class Reviewer(Protocol):
    """What ``review`` and ``review_claims`` have in common."""

    async def __call__(
        self, llm: LessonLLM, placed: PlacedOrder, draft: LessonDraft, notes: ResearchNotes
    ) -> ReviewReport: ...


class MeteredLLM(LessonLLM, Protocol):
    usage: LLMUsage


REVIEWERS: dict[str, Reviewer] = {"scores": review, "claims": review_claims}


async def run_benchmark(
    lessons: Sequence[BenchmarkLesson], reviewer: Reviewer, make_llm: Callable[[], MeteredLLM]
) -> list[LessonResult]:
    """Review both versions of each lesson. Every lesson gets its own model client."""
    results = []
    for lesson in lessons:
        llm = make_llm()
        generated = await _review(reviewer, llm, lesson, lesson.generated)
        corrected = await _review(reviewer, llm, lesson, lesson.corrected)
        results.append(LessonResult(lesson, generated, corrected, llm.usage))
        log.info("lesson_benchmark.reviewed", lesson=lesson.id, tokens=llm.usage.total_tokens)
    return results


async def _review(
    reviewer: Reviewer, llm: LessonLLM, lesson: BenchmarkLesson, version: LessonVersion
) -> ReviewResult:
    try:
        return ReviewResult(await reviewer(llm, version.placed, version.draft, lesson.notes))
    except LessonStoppedError as exc:
        # Kept apart in the report: a review that stopped has neither passed nor rejected.
        log.warning("lesson_benchmark.review_stopped", lesson=lesson.id, error=str(exc))
        return ReviewResult(failure=str(exc))


def plan_text(reviewer: str, lessons: Sequence[BenchmarkLesson], settings: Settings) -> str:
    """What the command is about to do and the most it may use."""
    count = len(lessons)
    tokens = count * LESSON_TOKENS
    # As if every token were an output token, which costs more than an input token.
    most = estimate_cost(settings.model_name, 0, tokens)
    price = f"less than ${most:.2f}" if most else "unknown for this model"
    return (
        f"Reviewer '{reviewer}' with {settings.model_name}: {count} lesson{'s' * (count != 1)} "
        f"({', '.join(lesson.id for lesson in lessons)}), each as generated and as corrected.\n"
        f"Limit: {tokens:,} tokens, {LESSON_TOKENS:,} for each lesson. Cost: {price}."
    )


def default_output(reviewer: str) -> Path:
    now = datetime.now(UTC)
    return SET_FOLDER.parent / "reports" / f"{now:%Y-%m-%d-%H%M}-lessons-{reviewer}.md"


def main(argv: Sequence[str] | None = None, settings: Settings | None = None) -> int:
    lessons = load_lessons()
    args = _arguments(argv, [lesson.id for lesson in lessons])
    chosen = [lesson for lesson in lessons if not args.lesson or lesson.id in args.lesson]
    settings = settings or get_settings()
    output: Path = args.output or default_output(args.reviewer)
    if problem := _problem(settings, output):
        print(f"Stopped: {problem}", file=sys.stderr)
        return _REFUSED
    register_secrets(settings.secret_values())

    print(plan_text(args.reviewer, chosen, settings), flush=True)
    results = asyncio.run(
        run_benchmark(chosen, REVIEWERS[args.reviewer], lambda: _budgeted(settings))
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    report = render_report(args.reviewer, settings.model_name, results)
    output.write_text(report, encoding="utf-8", newline="\n")
    print(f"Report: {output}")
    is_complete = all(review.report for result in results for review in result.reviews)
    if not is_complete:
        print("Some reviews did not finish. The report names them.", file=sys.stderr)
    return 0 if is_complete else 1


def _arguments(argv: Sequence[str] | None, lesson_ids: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m reposentinel.evals.lesson_benchmark",
        description="Run a lesson reviewer on six lessons with known errors. This costs money.",
    )
    parser.add_argument("--reviewer", required=True, choices=sorted(REVIEWERS))
    parser.add_argument(
        "--lesson",
        action="append",
        choices=lesson_ids,
        help="review only this lesson; repeat it for more (default: all)",
    )
    parser.add_argument("--output", type=Path, help="report file (default: docs/evals/reports/)")
    return parser.parse_args(argv)


def _problem(settings: Settings, output: Path) -> str | None:
    """Why the run cannot start, found out before it costs anything."""
    is_gemini = settings.provider == "gemini"
    if not (settings.gemini_api_key if is_gemini else settings.openai_api_key):
        name = "GEMINI_API_KEY" if is_gemini else "OPENAI_API_KEY"
        return f"{name} is not set, so no model can be asked. No report was written."
    if output.exists():
        return f"{output} already exists. Choose another file with --output."
    return None


def _budgeted(settings: Settings) -> BudgetedLLM:
    return BudgetedLLM(settings, LESSON_TOKENS, time.monotonic() + LESSON_SECONDS)


if __name__ == "__main__":
    sys.exit(main())

"""One lesson from idea to pull request (SPEC-001). Merging stays with a person.

propose > check for duplicates > research > write > review > update index files >
draft PR > run the notebook > ready PR. Any step may raise ``LessonStoppedError``;
the reason is recorded and nothing falls back silently (NFR-3).
"""

from __future__ import annotations

import asyncio
import re
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Protocol, TypeVar

from reposentinel.curriculum.models import (
    Curriculum,
    LessonFormat,
    Operation,
    PlacedOrder,
    PlacementError,
)
from reposentinel.curriculum.outdated import Finding
from reposentinel.curriculum.refusals import RefusedTopic, refusal
from reposentinel.lessons.author import write_lesson
from reposentinel.lessons.check_first import check_first, keep_claims
from reposentinel.lessons.claim_advice import advise, no_advice
from reposentinel.lessons.claim_section import claim_section
from reposentinel.lessons.claim_tests import ClaimTests
from reposentinel.lessons.code_lines import already_reviewed
from reposentinel.lessons.draft_pr import BRANCH_PREFIX, build_body
from reposentinel.lessons.hub import HubSnapshot
from reposentinel.lessons.integrator import REQUIREMENTS, integrate
from reposentinel.lessons.lesson_plan import (
    PlanStore,
    Shelf,
    choose_lesson,
    read_shelf,
    use_plan,
)
from reposentinel.lessons.llm import LessonLLM
from reposentinel.lessons.models import (
    ExecutionReport,
    LessonDraft,
    LessonStoppedError,
    ResearchNotes,
    ReviewReport,
    RunOutcome,
)
from reposentinel.lessons.notebook_edit import read_cells
from reposentinel.lessons.packages import required_packages
from reposentinel.lessons.progress import LessonProgress, Publisher
from reposentinel.lessons.recheck import Recheck
from reposentinel.lessons.repairs import Repairs
from reposentinel.lessons.resume import (
    MAX_RUNS,
    SavedLesson,
    content_hash,
    reason_not_to_continue,
)
from reposentinel.lessons.rules import Rule, broken_check, prompt_block, select_rules
from reposentinel.schemas.core import LLMUsage
from reposentinel.utils.content_safety import slugify
from reposentinel.utils.logging import get_logger

log = get_logger(__name__)

T = TypeVar("T")

MAX_REPAIRS = 2
MAX_REVISIONS = 1
# A repair needs a model call, a review and another notebook run.
MIN_REPAIR_SECONDS = 600
# The second look at the claims, and what it leaves for the last call to GitHub.
ADVICE_SECONDS = 300
ADVICE_RESERVE_SECONDS = 60
# With less time than this, a review could not finish and would only cost tokens.
MIN_ADVICE_SECONDS = 30
_RUNNABLE = {RunOutcome.PASSED, RunOutcome.NOT_FULLY_TESTED}

Research = Callable[[LessonLLM, PlacedOrder], Awaitable[ResearchNotes]]
RunNotebook = Callable[[str, str], Awaitable[ExecutionReport]]


class Review(Protocol):
    """Any reviewer. *rules* is text to add to the end of its system prompt."""

    def __call__(
        self,
        llm: LessonLLM,
        placed: PlacedOrder,
        draft: LessonDraft,
        notes: ResearchNotes,
        original: str | None = None,
        rules: str = "",
    ) -> Awaitable[ReviewReport]: ...


_FALSE_CLAIM = (
    "If an assert failed, the lesson claims something false. Correct the code, or correct every "
    "text that makes the claim. Do not just weaken the assert."
)


@dataclass(frozen=True)
class LessonWorkflow:
    llm: LessonLLM
    usage: Callable[[], LLMUsage]
    curriculum: Curriculum
    snapshot: Callable[[], HubSnapshot]
    trends: Callable[[], Awaitable[str]]
    research: Research
    review: Review
    publisher: Publisher
    run_notebook: RunNotebook
    on_step: Callable[[str], None] = field(default=lambda step: None)
    clock: Callable[[], float] = time.monotonic
    # Stores the finished steps, or removes them when there is nothing to continue.
    save: Callable[[SavedLesson | None], None] = field(default=lambda saved: None)
    saved: SavedLesson | None = None
    # Set when lessons are checked for outdated code.
    repairs: Repairs | None = None
    # Set when merged lessons are looked at again (SPEC-006, FR-9).
    recheck: Recheck | None = None
    # Receives each version that was turned down, and why (SPEC-005, FR-8).
    keep_rejected: Callable[[LessonDraft, str], None] = field(default=lambda draft, reason: None)
    # Rules the owner approved. The ones that fit the lesson are used (SPEC-006, FR-5).
    rules: Sequence[Rule] = ()
    # Set when the claims about the lesson's code are tested (SPEC-005).
    claim_tests: ClaimTests | None = None
    # Set when Wednesday's plan and the owner's answers are used (SPEC-006, FR-12).
    plans: PlanStore | None = None
    # Looks at the claims of a finished lesson once more, as advice (SPEC-005, FR-16).
    claim_advice: Review | None = None

    async def run(self, focus: str, timeout: float) -> LessonProgress:
        """Make one lesson. Never raises for a stopped lesson: read ``error``."""
        progress = LessonProgress()
        deadline = self.clock() + timeout
        try:
            await asyncio.wait_for(self._steps(progress, focus, deadline), timeout)
        except TimeoutError:
            progress.error = f"the run reached its time limit while {progress.step}"
        except (LessonStoppedError, PlacementError) as exc:
            progress.error = f"{progress.step}: {exc}"
        except Exception as exc:
            log.exception("lesson.unexpected_error", step=progress.step)
            progress.error = f"{progress.step}: {type(exc).__name__}: {exc}"
        if progress.error:
            log.error("lesson.stopped", step=progress.step, error=progress.error)
            self._flag_pr(progress)
            self._keep_for_next_run(progress)
        return progress

    def _keep_for_next_run(self, progress: LessonProgress) -> None:
        if progress.pr_number is not None:
            return
        if progress.is_rejected:
            self.save(None)
        elif self.saved is not None and not progress.is_choice_made:
            # It failed before the saved lesson was looked at, so that still waits.
            self.save(self.saved)
        else:
            # Once more, now with everything the failed step cost.
            self._save(progress)

    def _save(self, progress: LessonProgress) -> None:
        if progress.placed is None or progress.runs >= MAX_RUNS:
            return
        self.save(
            SavedLesson(
                placed=progress.placed,
                original_hash=progress.original_hash,
                notes=progress.notes,
                draft=progress.draft,
                review=progress.review,
                runs=progress.runs + 1,
                usage=self.usage() + progress.earlier,
                fixes=progress.fixes,
                reviewed_rules=progress.reviewed_rules,
            )
        )

    async def _restore(self, progress: LessonProgress, hub: HubSnapshot) -> PlacedOrder | None:
        """Continue the saved lesson, unless the repository has moved on."""
        if self.saved is None:
            return None
        open_paths = await asyncio.to_thread(self.publisher.open_paths)
        waiting = await asyncio.to_thread(self.publisher.open_lessons)
        reason = reason_not_to_continue(self.saved, hub, self.curriculum, open_paths, waiting)
        if self.saved.fixes and self.repairs is None:
            reason = "it fixes outdated code, and that check is now off"
        if self.saved.placed.is_recheck and not (self.recheck and self.recheck.is_fixing):
            reason = "it checks a merged lesson again, and that is now off"
        if not self.saved.fixes and not self.saved.placed.is_recheck:
            reason = reason or refusal(self.saved.placed, self._refused(progress))
        progress.is_choice_made = True
        if reason:
            log.warning("lesson.saved_lesson_dropped", reason=reason)
            return None
        saved = self.saved
        log.info("lesson.continued", path=saved.placed.path)
        progress.placed, progress.notes = saved.placed, saved.notes
        progress.draft, progress.review = saved.draft, saved.review
        progress.runs, progress.earlier = saved.runs, saved.usage
        progress.fixes, progress.reviewed_rules = saved.fixes, saved.reviewed_rules
        return saved.placed

    def _flag_pr(self, progress: LessonProgress) -> None:
        if progress.pr_number is None or progress.error is None:
            return
        progress.ready = False
        try:
            body = self._body(progress) if progress.review else None
            self.publisher.mark_failed(progress.pr_number, progress.error, body)
        except LessonStoppedError as exc:
            progress.error += f"; the PR could not be marked as failed: {exc}"

    def _enter(self, progress: LessonProgress, step: str) -> None:
        progress.step = step
        log.info("lesson.step", step=step)
        self.on_step(step)

    async def _steps(self, progress: LessonProgress, focus: str, deadline: float) -> None:
        """Writes to GitHub are never put in a thread: a timeout would leave them running."""
        self._enter(progress, "reading the repository")
        hub = await asyncio.to_thread(self.snapshot)
        found: tuple[Finding, ...] = ()
        if self.repairs is not None:
            found = await asyncio.to_thread(self.repairs.inspect, hub)
            progress.outdated = self.repairs.report(found)
        if self.recheck is not None:
            progress.rechecks = await self.recheck.inspect(hub)
            progress.outdated += progress.rechecks.lines
        placed = await self._restore(progress, hub) or await self._choose(
            progress, hub, focus, found
        )
        progress.rules = select_rules(self.rules, placed.path)
        original = None
        if placed.order.operation is Operation.DEEPEN:
            original = hub.files.get(placed.path)
            if original is None:
                raise LessonStoppedError(f"{placed.path} could not be read")

        progress.original = original
        progress.original_hash = content_hash(hub.files.get(placed.path))
        self._save(progress)
        if progress.notes is None:
            self._enter(progress, "researching")
            progress.notes = await self.research(self.llm, placed)
            self._save(progress)
        notes = progress.notes
        if progress.draft is None:
            self._enter(progress, "writing")
            progress.draft = await self._write(progress, notes, original)
            self._save(progress)
        is_reviewed = progress.review is not None and progress.review.passed
        # A saved lesson may have passed before a rule was approved.
        has_new_rule = not {r.id for r in progress.rules} <= set(progress.reviewed_rules)
        if not is_reviewed or has_new_rule or self._broken_rule(progress, progress.draft, original):
            await self._review(progress, placed, notes, original, MAX_REVISIONS)
            progress.reviewed_rules = tuple(rule.id for rule in progress.rules)
            self._save(progress)

        if self.claim_tests is not None:
            self._enter(progress, "writing claim tests")
            draft, review = _need(progress.draft), _need(progress.review)
            progress.claim_plan = await self.claim_tests.plan(self.llm, draft, review, self.usage())
        self._enter(progress, "opening the pull request")
        number = progress.pr_number = self.publisher.publish(
            self._files(progress, placed, hub),
            hub.sha,
            _pr_title(placed),
            self._body_to_run(progress),
            _branch(placed),
        )
        # From here the pull request holds the work.
        self.save(None)
        if placed.format is LessonFormat.NOTEBOOK:
            await self._run_and_repair(progress, placed, notes, original, hub, deadline)
        else:
            self._note_head(progress, number)
        await self._advise(progress, placed, notes, original, deadline)
        self._enter(progress, "asking for review")
        self.publisher.mark_ready(number, self._body(progress))
        progress.ready = True

    async def _advise(
        self,
        progress: LessonProgress,
        placed: PlacedOrder,
        notes: ResearchNotes,
        original: str | None,
        deadline: float,
    ) -> None:
        """Doubts for the reader. Nothing here stops or changes the lesson (FR-16)."""
        # A saved lesson may bring claims that were already judged, and those are shown.
        if self.claim_advice is None or _need(progress.review).claims:
            return
        self._enter(progress, "checking the claims for the reader")
        seconds = min(ADVICE_SECONDS, deadline - self.clock() - ADVICE_RESERVE_SECONDS)
        if seconds < MIN_ADVICE_SECONDS:
            progress.advice = no_advice("too little time was left in the run")
            return
        draft = _need(progress.draft)
        progress.advice = await advise(
            self.claim_advice, self.llm, placed, draft, notes, original, seconds
        )

    def _note_head(self, progress: LessonProgress, number: int) -> None:
        """Needed only to learn from corrections, so a failure does not stop the lesson."""
        try:
            progress.head_sha = self.publisher.head_sha(number)
        except LessonStoppedError as exc:
            log.warning("lesson.head_not_read", pr_number=number, error=str(exc))

    async def _write(
        self,
        progress: LessonProgress,
        notes: ResearchNotes,
        existing: str | None,
        feedback: str = "",
    ) -> LessonDraft:
        placed, rules = _need(progress.placed), prompt_block(progress.rules)
        return await write_lesson(self.llm, placed, notes, existing, feedback, rules)

    async def _ask_reviewer(
        self,
        progress: LessonProgress,
        draft: LessonDraft,
        notes: ResearchNotes,
        original: str | None,
    ) -> ReviewReport:
        placed, rules = _need(progress.placed), prompt_block(progress.rules)
        if not rules:
            return await self.review(self.llm, placed, draft, notes, original)
        return await self.review(self.llm, placed, draft, notes, original, rules=rules)

    async def _choose(
        self, progress: LessonProgress, hub: HubSnapshot, focus: str, found: tuple[Finding, ...]
    ) -> PlacedOrder:
        self._enter(progress, "choosing a lesson")
        shelf = await asyncio.to_thread(read_shelf, hub, self.curriculum, self.publisher)
        repo_map, open_paths = shelf.repo_map, shelf.open_paths
        if self.repairs is not None:
            fix = self.repairs.choose(found, repo_map, self.curriculum, open_paths)
            if fix is not None:
                progress.placed, progress.fixes = fix
                return progress.placed
        if self.recheck is not None:
            again = self.recheck.choose(progress.rechecks, repo_map, self.curriculum, open_paths)
            if again is not None:
                progress.placed = again
                return again
        planned = await self._planned(progress, shelf)
        if planned is None:
            trends = await self.trends()
            # Read now: the owner may have answered since the run started.
            refused = self._refused(progress)
            planned = await choose_lesson(self.llm, shelf, focus, trends, refused)
        # Only once it is checked: a saved lesson skips this step in the next run.
        progress.placed = planned
        return planned

    async def _planned(self, progress: LessonProgress, shelf: Shelf) -> PlacedOrder | None:
        """Wednesday's plan, if there is one that still fits."""
        if self.plans is None:
            return None
        used = await use_plan(self.plans, self.llm, shelf)
        progress.plan_note, progress.plan_failure = used.note, used.failure
        return used.placed

    def _refused(self, progress: LessonProgress) -> tuple[RefusedTopic, ...]:
        """What the owner turned down. Not knowing it is visible, but stops no lesson (NFR-3)."""
        if self.plans is None:
            return ()
        try:
            return self.plans.refused()
        except Exception as exc:
            log.exception("lesson.refused_topics_not_read")
            progress.plan_failure = f"refused topics: {type(exc).__name__}: {exc}"[:500]
            return ()

    async def _review(
        self,
        progress: LessonProgress,
        placed: PlacedOrder,
        notes: ResearchNotes,
        original: str | None,
        revisions: int,
        reviewed: str | None = None,
    ) -> None:
        """Review the current draft, letting the author revise it *revisions* times.

        *reviewed* is a version that already passed: only what changed since is new.
        """
        rescans = revisions
        earlier = progress.review.claims if progress.review else ()
        # An earlier run may have stopped before it could revise what was rejected.
        rejected = progress.review if progress.review and not progress.review.passed else None
        while True:
            self._enter(progress, "reviewing")
            draft = _need(progress.draft)
            problem = self._outdated_left(progress, draft, original)
            problem = problem or self._broken_rule(progress, draft, original)
            if problem is None:
                report = rejected or await self._ask_reviewer(
                    progress, draft, notes, reviewed or original
                )
                rejected = None
                progress.review = keep_claims(earlier, report, reviewed, draft.content)
                if report.passed:
                    return
                problem = f"the reviewer rejected the lesson: {_issues(report)}"
                left, revisions = revisions, revisions - 1
            else:
                # An earlier review says nothing about this draft.
                progress.review = rejected = None
                left, rescans = rescans, rescans - 1
            self.keep_rejected(draft, problem)
            if left == 0:
                progress.is_rejected = True
                raise LessonStoppedError(problem)
            self._enter(progress, "revising")
            progress.draft = await self._write(progress, notes, draft.content, problem)
            progress.review = None

    def _outdated_left(
        self, progress: LessonProgress, draft: LessonDraft, original: str | None
    ) -> str | None:
        """Checked before each review, so a draft that misses a fix costs no review."""
        if self.repairs is None:
            return None
        return self.repairs.problem(draft.content, draft.path, progress.fixes, original)

    def _broken_rule(
        self, progress: LessonProgress, draft: LessonDraft, original: str | None
    ) -> str | None:
        """Text checks are for code, not for the reviewer's judgement (SPEC-006, FR-6)."""
        return broken_check(progress.rules, draft.content, draft.path, original)

    async def _run_and_repair(
        self,
        progress: LessonProgress,
        placed: PlacedOrder,
        notes: ResearchNotes,
        original: str | None,
        hub: HubSnapshot,
        deadline: float,
    ) -> None:
        number = _need(progress.pr_number)
        head = progress.head_sha = self.publisher.head_sha(number)
        for repairs in range(MAX_REPAIRS + 1):
            self._enter(progress, "running the notebook")
            report = progress.execution = await self.run_notebook(head, placed.path)
            if report.outcome in _RUNNABLE:
                self._check_enough_ran(_need(progress.draft), report)
                return
            if report.outcome is RunOutcome.FAILED:
                self.keep_rejected(_need(progress.draft), f"the notebook failed: {report.error}")
            repairable = report.outcome is RunOutcome.FAILED and report.failed_cell is not None
            if not repairable or repairs == MAX_REPAIRS:
                raise LessonStoppedError(f"the notebook {report.outcome.value}: {report.error}")
            if deadline - self.clock() < MIN_REPAIR_SECONDS:
                raise LessonStoppedError(
                    f"no time left to repair cell {report.failed_cell}: {report.error}"
                )
            self._enter(progress, "repairing")
            feedback = f"Cell {report.failed_cell} failed when run: {report.error}\n{_FALSE_CLAIM}"
            draft = _need(progress.draft)
            progress.draft = await self._write(progress, notes, draft.content, feedback)
            # A repair changes reviewed text, so the change is reviewed, with no revision.
            reviewed = already_reviewed(draft.content, progress.draft.content)
            await self._review(progress, placed, notes, original, 0, reviewed)
            self._resend_claim_tests(progress, number)
            files = self._files(progress, placed, hub)
            head = progress.head_sha = self.publisher.amend(number, files, head, hub.sha)

    def _check_enough_ran(self, draft: LessonDraft, report: ExecutionReport) -> None:
        """A lesson whose code was mostly skipped has not been tested in any useful sense."""
        code = sum(cell.kind == "code" for cell in read_cells(draft.content))
        if len(report.skipped_cells) * 2 > code:
            problem = f"only {code - len(report.skipped_cells)} of {code} code cells ran in full"
            self.keep_rejected(draft, problem)
            raise LessonStoppedError(problem)

    def _files(
        self, progress: LessonProgress, placed: PlacedOrder, hub: HubSnapshot
    ) -> dict[str, str]:
        """Everything to commit. An index file that no longer changes is put back."""
        draft, texts = _need(progress.draft), hub.texts()
        original = texts.get(placed.path)
        if original is not None and placed.format is LessonFormat.NOTEBOOK:
            # Only what the edit added: the old lesson's imports are not ours to list.
            known = required_packages(original)
            new = tuple(name for name in draft.packages if name not in known)
            draft = draft.model_copy(update={"packages": new})
        changed = {**integrate(placed, draft, texts), placed.path: draft.content}
        restored = {path: texts[path] for path in progress.published - changed.keys()}
        progress.published |= changed.keys()
        before = set(texts.get(REQUIREMENTS, "").splitlines())
        lines = changed.get(REQUIREMENTS, "").splitlines()
        progress.new_packages = tuple(
            line for line in lines if line and line not in before and not line.startswith("#")
        )
        return {**restored, **changed}

    def _resend_claim_tests(self, progress: LessonProgress, number: int) -> None:
        """Before the commit: its run reads the description as it is at that moment."""
        if self.claim_tests is None or progress.claim_plan is None:
            return
        progress.claim_plan = self.claim_tests.refit(progress.claim_plan, _need(progress.draft))
        try:
            self.publisher.update_body(number, self._body_to_run(progress))
        except LessonStoppedError as exc:
            # The runner refuses the old tests, as they belong to another version (FR-14).
            log.warning("claim_tests.not_sent", error=str(exc))

    def _body_to_run(self, progress: LessonProgress) -> str:
        """The description while the notebook runs. The final one no longer holds the tests."""
        body = self._body(progress)
        if self.claim_tests is None or progress.claim_plan is None:
            return body
        sent = self.claim_tests.attach(body, progress.claim_plan, _need(progress.draft))
        if sent == body and progress.claim_plan.is_usable:
            reason = "the tests did not fit into the description"
            progress.claim_plan = progress.claim_plan.model_copy(update={"reason": reason})
        return sent

    def _body(self, progress: LessonProgress) -> str:
        placed, notes = _need(progress.placed), _need(progress.notes)
        review, draft = _need(progress.review), _need(progress.draft)
        return build_body(
            placed,
            notes,
            review,
            progress.execution,
            self.usage() + progress.earlier,
            draft.untested_notes,
            progress.new_packages,
            progress.fixes,
            check_first(
                placed,
                notes,
                review,
                draft,
                progress.execution,
                original=progress.original,
                advice=progress.advice,
            ),
            claim_section(progress.claim_plan, progress.execution),
        )


def _need(value: T | None) -> T:
    if value is None:
        raise LessonStoppedError("a step ran before the one it depends on")
    return value


def _issues(report: ReviewReport) -> str:
    scores = (
        f"accuracy {report.accuracy}, depth {report.depth}, "
        f"teaching {report.teaching}, grounding {report.grounding}"
    )
    problems = [f"[{i.severity}] {i.location}: {i.problem} Fix: {i.fix}" for i in report.issues]
    return "\n".join([scores, *problems] if report.is_scored else problems)


def _pr_title(placed: PlacedOrder) -> str:
    verb = "add" if placed.order.operation is Operation.CREATE else "deepen"
    return f"lesson: {verb} {placed.order.title}"


def _branch(placed: PlacedOrder) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", slugify(placed.order.title).lower())[:50].strip("-")
    return f"{BRANCH_PREFIX}{slug or 'lesson'}-{uuid.uuid4().hex[:8]}"

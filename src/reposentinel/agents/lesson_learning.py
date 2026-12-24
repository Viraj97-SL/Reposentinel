"""Learn from what a person changed before merging a lesson (SPEC-006, FR-1 to FR-8).

Runs right after ``sync_memory``, which records which pull requests were merged. Nothing
here stops a lesson: every problem becomes a signal in the run's health (NFR-3).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Sequence
from typing import Protocol

from github.Repository import Repository

from reposentinel.lessons.corrections import Correction, CorrectionStatus, read_correction
from reposentinel.lessons.llm import LessonLLM
from reposentinel.lessons.rules import (
    MAX_IN_PROMPT,
    DraftedRule,
    Rule,
    draft_rules,
    find_repeats,
    repeated_checks,
    select_rules,
)
from reposentinel.schemas.core import LLMUsage
from reposentinel.services.lesson_memory import (
    APPROVE,
    REJECT,
    RULE_KIND,
    LessonMemory,
    MergedLesson,
    StoredCorrection,
)
from reposentinel.services.run_health import HealthSignal
from reposentinel.utils.logging import get_logger

log = get_logger(__name__)

# The lesson needs the run's time more than its memory does.
LEARN_TIMEOUT_SECONDS = 240.0
MAX_LESSONS_PER_RUN = 5
# Two weekly runs.
RULE_LINK_DAYS = 14


class RuleLLM(LessonLLM, Protocol):
    @property
    def usage(self) -> LLMUsage: ...


class RuleMailer(Protocol):
    def send_new_rules(self, rules: Sequence[tuple[Rule, dict[str, str]]]) -> bool: ...


def _signal(name: str, detail: str, exc: Exception | None = None) -> HealthSignal:
    if exc is not None:
        detail = f"{detail}: {type(exc).__name__}: {exc}"
    log.error(f"lesson_learning.{name}", detail=detail[:300])
    return HealthSignal(name=name, detail=detail[:1000])


class Learner:
    """One pass over the merged lessons of one repository."""

    def __init__(
        self,
        memory: LessonMemory,
        mailer: RuleMailer,
        repo: Callable[[], Repository],
        model: Callable[[int], RuleLLM],
        repo_url: str,
    ) -> None:
        self._memory = memory
        self._mailer = mailer
        self._repo = repo
        # Given the tokens a lesson has already used for its rules.
        self._model = model
        self._url = repo_url

    async def run(self, timeout: float) -> list[HealthSignal]:
        """Store corrections, draft rules and send the new ones. Never raises."""
        end = time.monotonic() + timeout
        signals: list[HealthSignal] = []
        try:
            for lesson in self._memory.merged_lessons(self._url, MAX_LESSONS_PER_RUN):
                signals += await self._store_correction(lesson, end - time.monotonic())
            for correction in self._memory.undrafted(self._url, MAX_LESSONS_PER_RUN):
                signals += await self._learn_rules(correction, end - time.monotonic())
            signals += self._send_rules()
        except Exception as exc:
            signals.append(_signal("lesson_memory_failed", "corrections and rules", exc))
        return signals

    async def _store_correction(self, lesson: MergedLesson, left: float) -> list[HealthSignal]:
        number = lesson.pr_number
        try:
            found = await asyncio.wait_for(
                asyncio.to_thread(self._read, lesson), timeout=max(left, 0)
            )
            self._memory.save_correction(self._url, lesson, found)
        except Exception as exc:
            signal = _signal("correction_not_stored", f"PR #{number}", exc)
            try:
                self._memory.note_failed_read(self._url, number)
            except Exception as failed:
                log.warning("lesson_learning.mark_failed", error=str(failed)[:300])
            return [signal]
        log.info("lesson_learning.compared", pr_number=number, status=found.status.value)
        if found.status is CorrectionStatus.SKIPPED:
            return [_signal("correction_not_stored", f"PR #{number}: {found.reason}")]
        return []

    def _read(self, lesson: MergedLesson) -> Correction:
        return read_correction(self._repo(), lesson.pr_number, lesson.path, lesson.bot_commit)

    async def _learn_rules(self, correction: StoredCorrection, left: float) -> list[HealthSignal]:
        number = correction.pr_number
        if left <= 0:
            return [_signal("rules_not_drafted", f"PR #{number}: no time left")]
        llm = self._model(correction.total_tokens)
        try:
            self._memory.start_drafting(correction.correction_id)
            async with asyncio.timeout(left):
                drafted, repeated, signals = await self._ask(llm, correction)
            self._memory.finish_drafting(self._url, correction, drafted, repeated)
        except Exception as exc:
            signals = [_signal("rules_not_drafted", f"PR #{number}", exc)]
        self._memory.add_tokens(correction.correction_id, llm.usage.total_tokens)
        return signals

    async def _ask(
        self, llm: LessonLLM, correction: StoredCorrection
    ) -> tuple[tuple[DraftedRule, ...], frozenset[int], list[HealthSignal]]:
        """The new rules, the ids of approved rules that were repeated, and problems."""
        changes, path = correction.changes, correction.lesson_path
        drafted, kinds = await draft_rules(llm, changes, path)
        active = self._memory.active_rules(self._url)
        repeated = repeated_checks(select_rules(active, path), changes)
        same_kind = (r for r in active if r.error_type in kinds)
        approved = select_rules(same_kind, path)[:MAX_IN_PROMPT]
        if not approved:
            return drafted, repeated, []
        try:
            more, drafted = await find_repeats(llm, changes, approved, drafted)
        except Exception as exc:
            detail = f"PR #{correction.pr_number}"
            return drafted, repeated, [_signal("repeats_not_counted", detail, exc)]
        return drafted, repeated | more, []

    def _send_rules(self) -> list[HealthSignal]:
        """One email with every rule that waits for an answer and has no working link."""
        rules = self._memory.unanswered_rules(self._url)
        if not rules:
            return []
        subjects = [str(rule.id) for rule in rules]
        linked = [
            (
                rule,
                self._memory.issue_tokens(
                    RULE_KIND, str(rule.id), (APPROVE, REJECT), RULE_LINK_DAYS
                ),
            )
            for rule in rules
        ]
        if not self._mailer.send_new_rules(linked):
            self._memory.withdraw_tokens(RULE_KIND, subjects)
            return [_signal("rules_email_not_sent", f"{len(rules)} new rules wait")]
        self._memory.mark_sent([rule.id for rule in rules])
        return []

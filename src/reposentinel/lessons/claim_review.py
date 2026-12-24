"""A reviewer that checks a lesson claim by claim (SPEC-005, FR-10; ADR-0005).

One call lists the claims without judging them. Further calls answer closed questions about a
few claims each, with only the cells and sources those need. Code then decides: a central claim
judged "no" blocks, and what is unclear or was not checked is said and never looks like a "yes".
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from reposentinel.curriculum.models import LessonFormat, Operation, PlacedOrder
from reposentinel.lessons.claim_questions import (
    DATED,
    JUDGE_SYSTEM,
    LIST_SYSTEM,
    QUOTE_SYSTEM,
    RULES_SYSTEM,
    BrokenRule,
    ClaimJudgement,
    ClaimVerdict,
    ListedClaim,
    Listing,
    Message,
    Part,
    Question,
    QuoteJudgement,
    QuoteVerdict,
    RuleAnswer,
    ShortListing,
    claims_prompt,
    lesson_parts,
    list_prompt,
    quotes_prompt,
)
from reposentinel.lessons.code_lines import LessonCode
from reposentinel.lessons.llm import LessonLLM, RunLimitError
from reposentinel.lessons.models import (
    CheckedClaim,
    LessonDraft,
    LessonStoppedError,
    ResearchNotes,
    ReviewIssue,
    ReviewReport,
    Verdict,
)
from reposentinel.lessons.review_checks import (
    CODE_FIX,
    COMPARISON_FIX,
    MAX_LESSON_CHARS,
    ObjectiveCheck,
    proof_problem,
    teaching_objectives,
    unmet,
    unsolved,
)
from reposentinel.schemas.core import LLMUsage
from reposentinel.services.llm_factory import THINKING_HEADROOM_TOKENS
from reposentinel.utils.logging import get_logger
from reposentinel.utils.redact import redact
from reposentinel.utils.untrusted import clean_text, untrusted

log = get_logger(__name__)

# One review's share of the run's 400,000 tokens, which also pay for writing and for up to three
# more reviews after repairs. The hard limit for the whole run is still ``BudgetedLLM``.
REVIEW_TOKENS = 110_000
MAX_CLAIMS = 30
_GROUP_SIZE = 5
_MAX_CELLS = 6
_LIST_TOKENS = 10_000
_JUDGE_TOKENS = 3_000
_RULE_TOKENS = 3_000
_CHARS_PER_TOKEN = 4
_MAX_TEXT = 400
_ABOUT_CODE = ("code", "comparison", "safety")
_WORST_FIRST = ("no", "unclear", "yes")
_WHOLE = "whole lesson"
TO_THE_REVIEWER = "the text addresses the reviewer"
# Not a failure: a long lesson simply has more claims than one review looks at.
OVER_CAP = f"not checked: only the {MAX_CLAIMS} most important claims are"
_FIXES = {
    "comparison": COMPARISON_FIX,
    "fact": "say only what the source says, or remove the claim",
    "quote": "correct every statement of the lesson that rests on this note",
}


@dataclass(frozen=True)
class _Check:
    """One claim on its way through the review, with what code knows about it."""

    claim: CheckedClaim
    question: Question
    # A central claim in a part that this run wrote or changed.
    can_block: bool = False
    # Set for an objective of the work order.
    number: int = 0
    code: str = ""

    def judged(self, verdict: Verdict, evidence: str, code: str = "") -> _Check:
        changes = {"verdict": verdict, "evidence": _short(evidence)}
        return replace(self, claim=self.claim.model_copy(update=changes), code=code)


async def review_claims(
    llm: LessonLLM,
    placed: PlacedOrder,
    draft: LessonDraft,
    notes: ResearchNotes,
    original: str | None = None,
    rules: str = "",
) -> ReviewReport:
    """Check the claims of *draft*. *original* is the lesson before an edit.

    *rules* is the text of ``rules.prompt_block``: approved rules for this lesson, or "".
    """
    parts = lesson_parts(draft, original)
    if sum(len(part.text) for part in parts) > MAX_LESSON_CHARS:
        raise LessonStoppedError("the lesson is too long to review in full")
    objectives = teaching_objectives(placed)
    is_notebook = draft.format is LessonFormat.NOTEBOOK
    # A repair of a new lesson has no old faults: this run wrote all of it.
    is_edit = original is not None and placed.order.operation is not Operation.CREATE
    judge = _Judge(llm, parts, notes)
    schema = Listing if is_notebook and original is None else ShortListing
    prompt = list_prompt(placed.order.title, objectives, notes.claims, parts)
    listing = await llm.ask(LIST_SYSTEM, prompt, schema, _LIST_TOKENS)

    broken = await _broken_rules(llm, parts, rules)

    goals = list(_objective_checks(listing, objectives, len(parts)))
    listed = [_claim_check(claim, parts, notes, is_edit) for claim in listing.claims]
    # What can block comes first; neighbours share cells, so they are asked together.
    listed.sort(key=lambda c: (not c.can_block, not c.claim.is_central, c.question.cells))
    asked = await judge.check([*goals, *listed[:MAX_CLAIMS]])
    over = [c.judged("unchecked", OVER_CAP) for c in listed[MAX_CLAIMS:]]
    quotes = await judge.check(list(_quote_checks(notes)))

    code = LessonCode(draft)
    has_code = is_notebook or bool(code)
    done = [_proved(c, code, is_notebook) if has_code else c for c in asked]
    done = [_with_line(check, code) for check in done]
    checks = [*done, *over, *quotes]
    issues = [
        *_unmet_objectives(done[: len(goals)], objectives),
        *_messages([*listing.messages, *judge.messages], parts, is_edit),
        *_rule_issues(broken, parts, is_edit),
        *(unsolved(draft.content, original) if is_notebook else ()),
        *(issue for check in checks if (issue := _issue(check))),
        *_unchecked(checks),
    ]
    return _report(checks, issues)


def _report(checks: Sequence[_Check], issues: Sequence[ReviewIssue]) -> ReviewReport:
    blockers = sum(issue.severity == "blocker" for issue in issues)
    verdicts = [check.claim.verdict for check in checks]
    counts = {name: verdicts.count(name) for name in ("yes", "no", "unclear", "unchecked")}
    log.info("claim_review.decided", blockers=blockers, **counts)
    return ReviewReport(
        issues=tuple(sorted(issues, key=lambda issue: issue.severity != "blocker")),
        claims=tuple(check.claim for check in checks),
        passed=not blockers,
    )


def _objective_checks(listing: Listing, objectives: Sequence[str], count: int) -> Iterator[_Check]:
    for number, text in enumerate(objectives, 1):
        named = [cell for o in listing.objectives if o.number == number for cell in o.cells]
        claim = CheckedClaim(text=_short(text), place=_WHOLE, kind="objective", is_central=True)
        question = Question(claim.text, "objective", _known(named, count))
        yield _Check(claim, question, can_block=True, number=number)


def _claim_check(
    listed: ListedClaim, parts: Sequence[Part], notes: ResearchNotes, is_edit: bool
) -> _Check:
    is_known = 0 <= listed.cell < len(parts)
    cells = _known([listed.cell, *listed.cells], len(parts)) if is_known else ()
    index = (listed.note or 0) - 1
    note = notes.claims[index] if 0 <= index < len(notes.claims) else None
    claim = CheckedClaim(
        text=_short(listed.text),
        place=parts[listed.cell].place if is_known else "unknown place",
        kind=listed.kind,
        source=note.source_url if note else None,
        is_central=listed.is_central,
    )
    is_new = not is_edit or any(parts[cell].is_new for cell in cells)
    question = Question(claim.text, listed.kind, cells, note)
    return _Check(claim, question, can_block=listed.is_central and is_new)


def _quote_checks(notes: ResearchNotes) -> Iterator[_Check]:
    for note in notes.claims:
        claim = CheckedClaim(
            text=_short(note.text),
            place="research notes",
            kind="quote",
            source=note.source_url,
            is_central=False,
        )
        yield _Check(claim, Question(claim.text, "quote", (), note))


def _known(cells: Sequence[int], count: int) -> tuple[int, ...]:
    return tuple(c for c in dict.fromkeys(cells) if 0 <= c < count)[:_MAX_CELLS]


class _Judge:
    """Asks about one group at a time, until this review has used its share (NFR-1)."""

    def __init__(self, llm: LessonLLM, parts: Sequence[Part], notes: ResearchNotes) -> None:
        self._llm = llm
        self._parts = parts
        self._sources = {source.url: source for source in notes.sources}
        self._before = _used(llm)
        self._has_judged = False
        self._stopped = ""
        self.messages: list[Message] = []

    async def check(self, checks: Sequence[_Check]) -> list[_Check]:
        """*checks* in the same order, each with a verdict."""
        waiting = [n for n, c in enumerate(checks) if c.question.cells or c.claim.kind == "quote"]
        done = {n: _without_cells(check) for n, check in enumerate(checks) if n not in waiting}
        for start in range(0, len(waiting), _GROUP_SIZE):
            numbers = waiting[start : start + _GROUP_SIZE]
            group = [checks[n] for n in numbers]
            done.update(zip(numbers, await self._group(group), strict=True))
        return [done[n] for n in range(len(checks))]

    async def _group(self, group: list[_Check]) -> list[_Check]:
        answers = await self._ask([check.question for check in group])
        if answers is None:
            return [check.judged("unchecked", f"not checked: {self._stopped}") for check in group]
        return [_answered(check, n, answers) for n, check in enumerate(group, 1)]

    async def _ask(self, group: list[Question]) -> Sequence[ClaimVerdict | QuoteVerdict] | None:
        """The model's verdicts, or None once there are no tokens or time left."""
        is_quotes = group[0].kind == "quote"
        system, user = QUOTE_SYSTEM, quotes_prompt(group)
        if not is_quotes:
            system = f"{JUDGE_SYSTEM}\n\n{DATED.format(today=datetime.now(UTC).date())}"
            user = claims_prompt(group, self._parts, self._sources)
        if self._stopped or self._is_too_much(len(system) + len(user)):
            return None
        verdicts: Sequence[ClaimVerdict | QuoteVerdict]
        try:
            if is_quotes:
                verdicts = (
                    await self._llm.ask(system, user, QuoteJudgement, _JUDGE_TOKENS)
                ).verdicts
            else:
                answer = await self._llm.ask(system, user, ClaimJudgement, _JUDGE_TOKENS)
                self.messages += answer.messages
                verdicts = answer.verdicts
        except RunLimitError as exc:
            # A review that judged nothing must not look like one that found nothing.
            if not self._has_judged:
                raise
            self._stop(str(exc))
            return None
        self._has_judged = True
        return verdicts

    def _is_too_much(self, prompt_chars: int) -> bool:
        """True if one more call, at its largest, could pass this review's share."""
        call = prompt_chars // _CHARS_PER_TOKEN + _JUDGE_TOKENS + THINKING_HEADROOM_TOKENS
        if not self._has_judged or _used(self._llm) - self._before + call <= REVIEW_TOKENS:
            return False
        self._stop(f"the review used its share of {REVIEW_TOKENS:,} tokens")
        return True

    def _stop(self, reason: str) -> None:
        self._stopped = reason
        log.warning("claim_review.stopped_early", reason=reason)


def _used(llm: LessonLLM) -> int:
    """Tokens used so far, if the client counts them. ``BudgetedLLM`` does."""
    usage = getattr(llm, "usage", None)
    return usage.total_tokens if isinstance(usage, LLMUsage) else 0


def _without_cells(check: _Check) -> _Check:
    if check.claim.kind == "objective":
        return check.judged("no", "no cell was found that does it")
    return check.judged("unclear", "the lesson has no such place to look at")


def _answered(check: _Check, number: int, answers: Sequence[ClaimVerdict | QuoteVerdict]) -> _Check:
    """The answer on claim *number*. Of answers that disagree, the worst counts."""
    mine = [answer for answer in answers if answer.number == number]
    if not mine:
        return check.judged("unclear", "the judge gave no answer")
    worst = min(mine, key=lambda answer: _WORST_FIRST.index(answer.verdict))
    code = worst.code if isinstance(worst, ClaimVerdict) else ""
    return check.judged(worst.verdict, worst.evidence, code)


def _proved(check: _Check, code: LessonCode, is_notebook: bool) -> _Check:
    """A "yes" about code stands only if its line is really there; a comparison needs an assert."""
    claim = check.claim
    if claim.verdict != "yes" or claim.kind not in _ABOUT_CODE:
        return check
    # A page never runs, so an assert would prove nothing.
    problem = proof_problem(check.code, code, claim.kind == "comparison" and is_notebook)
    if problem is None:
        return check
    return check.judged("no", f"{problem}; the judge said: {claim.evidence}")


def _with_line(check: _Check, code: LessonCode) -> _Check:
    """The proof line goes into the report, for the claim tests (FR-13)."""
    if check.claim.kind not in _ABOUT_CODE or not code.has(check.code):
        return check
    line = check.code.strip()[:_MAX_TEXT]
    return replace(check, claim=check.claim.model_copy(update={"code": line}))


def _unmet_objectives(goals: Sequence[_Check], objectives: Sequence[str]) -> Iterator[ReviewIssue]:
    answers = [
        # Unclear and unchecked never block (FR-11); they are listed for the reader instead.
        ObjectiveCheck(
            number=goal.number,
            evidence=goal.claim.evidence,
            is_met=goal.claim.verdict != "no",
        )
        for goal in goals
    ]
    return unmet(answers, objectives)


def _issue(check: _Check) -> ReviewIssue | None:
    """What the author has to change, or the reader has to look at."""
    claim = check.claim
    is_objective = claim.kind == "objective"
    if claim.verdict == "unclear":
        problem, fix = "not confirmed", "check this by hand, or make the lesson show it"
    elif claim.verdict == "no" and not is_objective:
        problem, fix = "wrong or not shown", _FIXES.get(claim.kind, CODE_FIX)
    else:
        return None
    return ReviewIssue(
        location=claim.place,
        problem=f"{problem}: {claim.text} ({claim.evidence})",
        fix=fix,
        severity="blocker" if claim.verdict == "no" and check.can_block else "minor",
    )


def _messages(
    messages: Sequence[Message], parts: Sequence[Part], is_edit: bool
) -> Iterator[ReviewIssue]:
    """Text that speaks to the reviewer (NFR-2). In an edit, only new text can block."""
    for message in dict.fromkeys(messages):
        part = parts[message.cell] if 0 <= message.cell < len(parts) else None
        is_old = is_edit and part is not None and not part.is_new
        yield ReviewIssue(
            location=part.place if part else _WHOLE,
            problem=f"{TO_THE_REVIEWER}: {_short(message.text)}",
            fix="remove this text",
            severity="minor" if is_old else "blocker",
        )


async def _broken_rules(
    llm: LessonLLM, parts: Sequence[Part], rules: str
) -> tuple[BrokenRule, ...]:
    """One question over the whole lesson: a judge of claims sees only a few cells (SPEC-006)."""
    if not rules:
        return ()
    lesson = untrusted("lesson", "\n\n".join(part.text for part in parts))
    answer = await llm.ask(f"{RULES_SYSTEM}{rules}", lesson, RuleAnswer, _RULE_TOKENS)
    # A number that no rule has is the model's mistake.
    return tuple(b for b in answer.broken if f"[rule {b.number}]" in rules)


def _rule_issues(
    broken: Sequence[BrokenRule], parts: Sequence[Part], is_edit: bool
) -> Iterator[ReviewIssue]:
    """A broken rule blocks, but an edit is not refused for what it left alone."""
    for found in broken:
        part = parts[found.cell] if 0 <= found.cell < len(parts) else None
        is_old = is_edit and part is not None and not part.is_new
        yield ReviewIssue(
            location=part.place if part else _WHOLE,
            problem=f"rule {found.number} is broken: {_short(found.evidence)}",
            fix=f"change this so that it follows rule {found.number}",
            severity="minor" if is_old else "blocker",
        )


def _unchecked(checks: Sequence[_Check]) -> Iterator[ReviewIssue]:
    left = [check.claim for check in checks if check.claim.verdict == "unchecked"]
    if left:
        central = sum(claim.is_central for claim in left)
        reasons = "; ".join(dict.fromkeys(claim.evidence for claim in left))
        yield ReviewIssue(
            location=_WHOLE,
            problem=f"{len(left)} checks were not made, {central} on central claims ({reasons})",
            fix="check these claims by hand",
            severity="minor",
        )


def _short(text: str) -> str:
    # Redacted before it is cut: half a secret no longer looks like one.
    return " ".join(redact(clean_text(text)).split())[:_MAX_TEXT]

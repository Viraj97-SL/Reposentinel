"""What the claim tests found, for the reader of a pull request (SPEC-005, FR-14)."""

from __future__ import annotations

from reposentinel.lessons.claim_tests import ClaimPlan, ClaimTest
from reposentinel.lessons.draft_pr import _code
from reposentinel.lessons.models import ClaimOutcome, ClaimTestReport, ExecutionReport, RunOutcome

_INTRO = (
    "Hidden tests tried to break the central claims about this lesson's code. They are advice: "
    "they did not decide whether the lesson is ready, and a claim that held is not proven for "
    "every input."
)
_WORST_FIRST = (
    ClaimOutcome.BROKEN,
    ClaimOutcome.NOT_PROVEN,
    ClaimOutcome.INVALID,
    ClaimOutcome.NOT_RUN,
    ClaimOutcome.HELD,
)
_MEANING = {
    ClaimOutcome.HELD: "the test passed, and failed once the line behind the claim was broken",
    ClaimOutcome.BROKEN: "the test found a case in which the claim is false",
    ClaimOutcome.NOT_PROVEN: "nothing noticed when the line behind the claim was broken",
    ClaimOutcome.INVALID: "the test itself was at fault, so it says nothing about the claim",
    ClaimOutcome.NOT_RUN: "the claim was not tested",
}
_Row = tuple[ClaimOutcome, str, ClaimTest]


def claim_section(plan: ClaimPlan | None, report: ExecutionReport | None) -> str:
    """The results as Markdown. Empty if claim tests are off."""
    if plan is None:
        return ""
    lines = ["## Hidden tests of the claims", "", _INTRO, ""]
    if not plan.tests:
        return "\n".join([*lines, f"Not run: {_code(plan.reason)}"])
    rows = sorted(_rows(plan, report), key=lambda row: _WORST_FIRST.index(row[0]))
    lines += ["| Result | Claim | Where | Detail |", "|---|---|---|---|"]
    for outcome, detail, test in rows:
        claim = test.claim
        shown = _code(detail, 500) if detail else ""
        lines.append(f"| {outcome} | {_code(claim.text, 400)} | {_code(claim.place)} | {shown} |")
    seen = {outcome for outcome, _, _ in rows}
    return "\n".join([*lines, "", *(f"- {o}: {_MEANING[o]}." for o in _WORST_FIRST if o in seen)])


def _rows(plan: ClaimPlan, report: ExecutionReport | None) -> list[_Row]:
    found = report.claim_tests if report else None
    reason = plan.reason or _why_not(report, found)
    results = {result.id: result for result in found.results} if found else {}
    rows: list[_Row] = []
    for number, test in enumerate(plan.tests):
        result = results.get(number)
        if plan.reason:
            rows.append((ClaimOutcome.NOT_RUN, reason, test))
        elif test.problem:
            rows.append((ClaimOutcome.INVALID, test.problem, test))
        elif result is None:
            rows.append((ClaimOutcome.NOT_RUN, reason, test))
        else:
            detail = result.detail
            if result.mutation is not None and result.mutation < len(test.mutations):
                tried = test.mutations[result.mutation]
                detail += f" (changed: {tried.before} to: {tried.after})"
            rows.append((result.outcome, detail, test))
    return rows


def _why_not(report: ExecutionReport | None, found: ClaimTestReport | None) -> str:
    if report is None:
        return "pending: the notebook has not finished running"
    if report.outcome not in (RunOutcome.PASSED, RunOutcome.NOT_FULLY_TESTED):
        return "the notebook did not pass"
    return found.reason if found and found.reason else "the runner reported no result"

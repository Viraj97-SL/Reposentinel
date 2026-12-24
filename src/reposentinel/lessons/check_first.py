"""What the reader of a pull request should check first (SPEC-005 FR-15, FR-16).

One person reviews every lesson by hand, so the description opens with the places where an
error is most likely. Code decides the order and no model is asked. The order is:

1. central claims judged "no", then "unclear"
2. central claims that were never checked
3. comparisons and safety guarantees
4. facts with a version or a date and no source
5. smaller claims judged "no" or "unclear", and research notes that their quote does not support
6. other central claims

The score reviewer lists no claims. Then the order is: its blockers, its minor issues, sentences
of the lesson that compare or promise something, and sentences with a version or a date, first
those that no research note has. If the claims got a second look as advice (FR-16), the claims it
doubted come before all of these, in the order above and with the judge's reason. Every entry is
copied from a review or the lesson.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from difflib import SequenceMatcher

from reposentinel.curriculum.models import LessonFormat, PlacedOrder
from reposentinel.lessons.claim_questions import lesson_parts
from reposentinel.lessons.draft_pr import _code, _link
from reposentinel.lessons.models import (
    CheckedClaim,
    ClaimAdvice,
    ExecutionReport,
    LessonDraft,
    ResearchNotes,
    ReviewIssue,
    ReviewReport,
    RunOutcome,
)
from reposentinel.lessons.notebook_edit import read_cells
from reposentinel.lessons.reader_safety import code_fences

MAX_ENTRIES = 5
_MAX_LINES = 5
_MAX_MORE = 10
_MAX_MORE_CHARS = 150
_MAX_REASON_CHARS = 400
_VERDICTS = {
    "no": "judged wrong or not shown",
    "unclear": "not confirmed",
    "unchecked": "not checked",
    "yes": "judged correct",
}
_WORST_FIRST = tuple(_VERDICTS)
_DOUBTED = ("no", "unclear")
_NO_SOURCE = "none given"
_THE_LESSON = "the lesson itself"
_NOT_COMPLETE = "This list is not complete: an error can be anywhere in the lesson."

_SIMULATED = re.compile(
    r"(?i)simulat|imitat|mock|fake|stub(?!born)|dummy|placeholder|pretend|hard-?coded"
)
_COMPARES = re.compile(
    r"(?i)\b(?:faster|slower|cheaper|outperforms?|beats|(?:better|worse) than"
    r"|(?:more|fewer|less)\b[^.]{1,40}\bthan|\d+(?:\.\d+)?x)\b"
)
_PROMISES = re.compile(
    r"(?i)(?<!not )(?<!n't )\b(?:guarantee[sd]?|ensures?|prevents?|secure|safely|saniti[sz]e[sd]?"
    r"|atomic(?:ally)?|thread-safe|production-ready|no data loss)\b"
)
# A year, "v2", "version 2", "==2.1", "1.2.3" or a name with a number, such as "Python 3.12".
# A plain "0.75" is a setting or a result far more often than a version.
_DATED = re.compile(
    r"\b(?:19[89]\d|20(?:0[1-9]|[1-3]\d))\b|\bv\d+(?:\.\d+)*|(?i:\bversions?) \d+(?:\.\d+)*"
    r"|[=>]= ?\d+(?:\.\d+)*|\b\d+(?:\.\d+){2,}|\b[A-Z][\w-]+ [1-9]\d*(?:\.\d+)+"
)
_NUMBER = re.compile(r"\d+(?:\.\d+)*$")

_REFERENCES = re.compile(r"(?i)\s*#+ .*\b(?:references|further reading|sources)\b")
_FENCE = re.compile(r"(?ms)^ {0,3}(`{3,}|~{3,}).*?(?:^ {0,3}\1[`~]*[ \t]*$|\Z)")
_NOT_PROSE = re.compile(r"(?m)^\s*[#<|].*$")
_WRAPPED = re.compile(r"\n(?!\s*(?:[-*+>]|\d+\.)\s|\s*\n)")
_LIST_MARK = re.compile(r"^\s*(?:(?:[-*+>]|\d+\.)\s+)+")
_LINK = re.compile(r"\[([^\[\]]*)\]\([^()\s]*\)")
_URL = re.compile(r"https?://\S+")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


@dataclass(frozen=True)
class _Entry:
    """One line of the list. A lower *risk* comes first."""

    risk: int
    why: str
    text: str
    place: str
    source: str
    # What the judge of the second look said. Untrusted.
    reason: str = ""


def check_first(
    placed: PlacedOrder,
    notes: ResearchNotes,
    review: ReviewReport,
    draft: LessonDraft,
    report: ExecutionReport | None,
    original: str | None = None,
    advice: ClaimAdvice | None = None,
) -> str:
    """The section that opens the description. *original* is the lesson before an edit.

    *advice* is the second look at the claims. It is not used if *review* has claims itself.
    """
    if review.claims:
        found = [entry for claim in review.claims if (entry := _from_claim(claim))]
        origin = "Claims that the reviewer listed, riskiest first."
    else:
        found = [*map(_from_issue, review.issues), *_from_text(draft, original, notes)]
        origin = (
            "The reviewer listed no claims, so these are the problems it reported and then "
            "sentences of the lesson found by a word search, riskiest first."
        )
    known = {source.url for source in notes.sources}
    opening = [f"{origin} {_NOT_COMPLETE}", _numbered(_ranked(found), known)]
    if advice is not None and not review.claims:
        if advice.failure:
            opening.insert(0, _not_checked(advice.failure))
        else:
            opening = _advised(advice, _ranked(found), known)
    return "\n\n".join(
        [
            "## Check these first",
            *opening,
            _simulated(draft),
            _untested(draft, report),
            "**Closest lessons**, to check for repetition:",
            _bullets([_code(path) for path in placed.order.closest_lessons]),
        ]
    )


def _ranked(found: Iterable[_Entry]) -> list[_Entry]:
    return sorted(dict.fromkeys(found), key=lambda entry: entry.risk)


def _numbered(ranked: Sequence[_Entry], known: set[str]) -> str:
    lines = [f"{n}. {_shown(entry, known)}" for n, entry in enumerate(ranked[:MAX_ENTRIES], 1)]
    return "\n".join(lines) or "No claim stood out. That does not mean that there is no error."


def _not_checked(failure: str) -> str:
    return (
        "**The claims of this lesson were not checked one by one.** The second look at them did "
        f"not finish: {_code(failure)}. So this section does not say whether they are right."
    )


def _advised(advice: ClaimAdvice, others: Sequence[_Entry], known: set[str]) -> list[str]:
    """The opening with the doubts of the second look before the *others* (FR-16)."""
    # The risks of the two groups are on different scales, so each group is ranked by itself.
    doubts = _once(_ranked(_doubts(advice)))
    seen = {_plain(entry) for entry in doubts}
    listed = [*doubts, *(entry for entry in others if _plain(entry) not in seen)]
    return [
        f"{_about(advice, has_doubts=bool(doubts))} {_NOT_COMPLETE}",
        _numbered(listed, known),
        *_more_doubts(doubts[MAX_ENTRIES:]),
        *_gaps(advice),
    ]


def _doubts(advice: ClaimAdvice) -> Iterator[_Entry]:
    for issue in advice.messages:
        why = "May have influenced the second reviewer"
        yield _Entry(0, why, issue.problem, issue.location, _THE_LESSON)
    for claim in advice.claims:
        if claim.verdict in _DOUBTED and (entry := _from_claim(claim)):
            yield replace(entry, reason=claim.evidence.strip() or "no reason was given")


def _once(entries: Iterable[_Entry]) -> list[_Entry]:
    """*entries* without a statement that an earlier one has, apart from marks and case."""
    first: dict[str, _Entry] = {}
    for entry in entries:
        first.setdefault(_plain(entry), entry)
    return list(first.values())


def _plain(entry: _Entry) -> str:
    text = entry.text.replace("`", "").replace("**", "")
    return " ".join(text.split()).rstrip(" .!").casefold()


def _about(advice: ClaimAdvice, *, has_doubts: bool) -> str:
    is_judged = any(c.verdict != "unchecked" and c.kind != "quote" for c in advice.claims)
    rest = (
        "the problems that the first reviewer reported and then sentences of the lesson found "
        "by a word search."
    )
    if not is_judged and not has_doubts:
        return (
            "A second reviewer should have judged the claims of this lesson one by one, but it "
            f"judged none, so nothing is known about them. The list has {rest}"
        )
    about = (
        "A second reviewer judged the claims of this lesson one by one. This is advice and it "
        "stopped nothing. It can be wrong: in tests it also doubted statements that were right."
    )
    if has_doubts:
        return f"{about} Its doubts come first, riskiest first. If there is room, then come {rest}"
    return (
        f"{about} It found no doubt in the claims that it judged, which does not mean that "
        f"there is no error. The list has {rest}"
    )


def _more_doubts(left: Sequence[_Entry]) -> Iterator[str]:
    """The doubts that did not fit into the numbered list, without their reasons."""
    if not left:
        return
    lines = [f"- {_code(e.place)}: {_code(e.text, _MAX_MORE_CHARS)}" for e in left[:_MAX_MORE]]
    if (hidden := len(left) - _MAX_MORE) > 0:
        lines.append(f"- Doubted claims that are not shown here: {hidden}")
    yield "**More claims that the second reviewer doubted**:"
    yield "\n".join(lines)


def _gaps(advice: ClaimAdvice) -> Iterator[str]:
    """What the second look leaves open, so that its silence is not read as approval."""
    if left := [claim for claim in advice.claims if claim.verdict == "unchecked"]:
        central = sum(claim.is_central for claim in left)
        yield (
            f"**Not checked by the second reviewer**: {len(left)} of {len(advice.claims)} claims "
            f"and research notes, {central} of them central."
        )
    if notes := sum(c.kind == "quote" and c.verdict == "unclear" for c in advice.claims):
        yield f"Research notes that it could not confirm, not listed above: {notes}."


def _shown(entry: _Entry, known: set[str]) -> str:
    is_own = entry.source in (_NO_SOURCE, _THE_LESSON)
    # Only a page that code has read becomes a link.
    link = _link(entry.source) if entry.source in known else _code(entry.source)
    source = entry.source if is_own else link
    reason = f". Reason: {_code(entry.reason, _MAX_REASON_CHARS)}" if entry.reason else ""
    return f"{entry.why}: {_code(entry.text)} ({_code(entry.place)}, source: {source}){reason}"


def _from_claim(claim: CheckedClaim) -> _Entry | None:
    ranked = _risk(claim)
    if ranked is None:
        return None
    risk, why = ranked
    source = claim.source or (_NO_SOURCE if claim.kind in ("fact", "quote") else _THE_LESSON)
    return _Entry(
        # Within one group, the worst verdict comes first.
        risk=risk * len(_WORST_FIRST) + _WORST_FIRST.index(claim.verdict),
        why=f"{why}, {_VERDICTS[claim.verdict]}",
        text=claim.text,
        place=claim.place,
        source=source,
    )


def _risk(claim: CheckedClaim) -> tuple[int, str] | None:
    """The group of a claim in the order above, or None for one that is left out."""
    is_doubted = claim.verdict in _DOUBTED
    if claim.kind == "quote":
        # The lesson may rest on this note. Any other note says nothing about the lesson.
        return (5, "Research note") if claim.verdict == "no" else None
    central = "Objective" if claim.kind == "objective" else "Central claim"
    if claim.is_central and is_doubted:
        return 1, central
    if claim.is_central and claim.verdict == "unchecked":
        return 2, central
    if claim.kind in ("comparison", "safety"):
        return 3, "Comparison" if claim.kind == "comparison" else "Safety guarantee"
    if claim.kind == "fact" and not claim.source and _DATED.search(claim.text):
        return 4, "Version or date without a source"
    if is_doubted:
        return 5, "Smaller claim"
    if claim.is_central and claim.kind != "objective":
        return 6, central
    return None


def _from_issue(issue: ReviewIssue) -> _Entry:
    is_blocker = issue.severity == "blocker"
    why = "Blocker that the reviewer reported" if is_blocker else "Minor issue of the reviewer"
    return _Entry(1 if is_blocker else 2, why, issue.problem, issue.location, _THE_LESSON)


def _from_text(draft: LessonDraft, original: str | None, notes: ResearchNotes) -> Iterator[_Entry]:
    for place, sentence in _sentences(draft, original):
        if _COMPARES.search(sentence):
            yield _Entry(3, "Comparison in the text", sentence, place, _THE_LESSON)
        elif _PROMISES.search(sentence):
            yield _Entry(3, "Guarantee in the text", sentence, place, _THE_LESSON)
        elif dated := _DATED.findall(sentence):
            if source := _source_of(dated, notes):
                yield _Entry(5, "Version or date in a research note", sentence, place, source)
            else:
                yield _Entry(4, "Version or date in no research note", sentence, place, _NO_SOURCE)


def _source_of(dated: Sequence[str], notes: ResearchNotes) -> str | None:
    """The page of the first research note that has all the numbers in *dated*."""
    numbers = [match.group() for text in dated if (match := _NUMBER.search(text))]
    patterns = [re.compile(rf"(?<![\d.]){re.escape(n)}(?!\d|\.\d)") for n in numbers]
    for claim in notes.claims:
        if all(pattern.search(f"{claim.text} {claim.quote}") for pattern in patterns):
            return claim.source_url
    return None


def _sentences(draft: LessonDraft, original: str | None) -> Iterator[tuple[str, str]]:
    """``(place, sentence)`` for the prose of the lesson. For an edit, only what it added."""
    for part in lesson_parts(draft, original):
        head, _, source = part.text.partition("\n")
        if "(code)" in head or _REFERENCES.match(source.removeprefix("[NEW]\n")):
            continue
        if original is not None and not part.is_new:
            continue
        if original is not None and draft.format is LessonFormat.MARKDOWN:
            source = "\n\n".join(b for b in source.split("\n\n") if b.startswith("[NEW]\n"))
        prose = _NOT_PROSE.sub("", _FENCE.sub("", source.replace("[NEW]\n", "")))
        for line in _WRAPPED.sub(" ", prose).splitlines():
            text = _URL.sub("", _LINK.sub(r"\1", _LIST_MARK.sub("", line)))
            for sentence in _SENTENCE_END.split(" ".join(text.split())):
                if sentence and not sentence.endswith("?"):
                    yield part.place, sentence


def _simulated(draft: LessonDraft) -> str:
    """The first line of each cell with a word for something that is not the real thing."""
    found = []
    for part in lesson_parts(draft, None):
        lines = part.text.split("\n")[1:]
        if line := next((line.strip() for line in lines if _SIMULATED.search(line)), None):
            found.append(f"{_code(part.place)}: {_code(line)}")
    how = 'a word search for "simulated", "mock", "fake" and similar words'
    if not found:
        return f"**What the lesson only simulates**: {how} found nothing."
    return (
        f"**What the lesson only simulates**, found by {how}, so it can miss some:"
        f"\n\n{_bullets(found)}"
    )


def _untested(draft: LessonDraft, report: ExecutionReport | None) -> str:
    details: list[str] = []
    if draft.format is LessonFormat.MARKDOWN:
        has_code = bool(code_fences(draft.content))
        details.append(
            "The code on this page was never run."
            if has_code
            else "This is a page without code, so nothing could be run."
        )
    elif report is None:
        details.append("The notebook has not finished running, so no code is tested yet.")
    elif report.outcome in (RunOutcome.PASSED, RunOutcome.NOT_FULLY_TESTED):
        details += _skipped(report)
    else:
        where = "" if report.failed_cell is None else f", at cell {report.failed_cell}"
        details.append(f"The last run {report.outcome.value}{where}, so do not rely on any cell.")
    notes = [_code(note) for note in draft.untested_notes]
    return f"**Not tested**:\n\n{_bullets([*details, *notes])}"


def _skipped(report: ExecutionReport) -> Iterator[str]:
    if cells := report.skipped_cells:
        more = f" and {len(cells) - 10} more" if len(cells) > 10 else ""
        yield f"Cells that were skipped or only partly run: {', '.join(map(str, cells[:10]))}{more}"
    else:
        yield "No cell was skipped. A run proves only what an assert checks."
    if report.outcome is RunOutcome.NOT_FULLY_TESTED:
        # The runner's reasons, one on each line: no network, a missing package or key.
        yield from (_code(line) for line in (report.error or "").splitlines() if line.strip())


def _bullets(items: Sequence[str]) -> str:
    shown = list(dict.fromkeys(items))
    more = [f"{len(shown) - _MAX_LINES} more"] if len(shown) > _MAX_LINES else []
    return "\n".join(f"- {item}" for item in [*shown[:_MAX_LINES], *more])


def keep_claims(
    earlier: Sequence[CheckedClaim], review: ReviewReport, before: str | None, after: str
) -> ReviewReport:
    """*review* of a repair, with the *earlier* claims about cells that the repair left alone.

    *before* is the notebook that was repaired, or None if *review* covers the whole lesson. A
    cell that moved keeps its claims under its new number. A claim judged again counts once.
    """
    if before is None or not earlier:
        return review
    old = [cell.source for cell in read_cells(before)]
    new = [cell.source for cell in read_cells(after)]
    same = SequenceMatcher(None, old, new, autojunk=False).get_matching_blocks()
    places = {f"cell {a + n}": f"cell {b + n}" for a, b, size in same for n in range(size)}
    changed = {f"cell {n}" for n in range(len(old))} - places.keys()
    judged = {(claim.kind, claim.text, claim.place) for claim in review.claims}
    kept = [
        claim.model_copy(update={"place": places.get(claim.place, claim.place)})
        for claim in earlier
        if claim.place not in changed
    ]
    kept = [claim for claim in kept if (claim.kind, claim.text, claim.place) not in judged]
    return review.model_copy(update={"claims": (*review.claims, *kept)})

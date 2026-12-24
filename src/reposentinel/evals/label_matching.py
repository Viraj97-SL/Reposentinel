"""Decides in code whether a reviewer's issue is one of the known errors (SPEC-005, FR-2).

The rule: the issue names a cell of the label, or the whole lesson, and its problem has one of
the label's words. It can be wrong in both directions, so the report shows every match and
every issue that matched nothing.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from reposentinel.evals.lesson_set import Label
from reposentinel.lessons.models import Cell, ReviewIssue

_WHOLE = "whole lesson"
# "cell 7", "cells 3, 5 and 8", "cells 3-5", "cell 3 and cell 9"
_JOIN = r"\s*(?:,\s*and|,|and|&|-|–|to)\s*"
_CELLS_RE = re.compile(rf"\bcells?\s+\d+(?:{_JOIN}(?:cells?\s+)?\d+)*", re.IGNORECASE)
_RANGE_RE = re.compile(r"(\d+)\s*(?:-|–|to)\s*(\d+)")
_HEADING_RE = re.compile(r"^#{1,6} +(.+?)\s*$", re.MULTILINE)


@dataclass(frozen=True)
class Matches:
    # Label ID to the issues that name it. Only labels that were caught.
    caught: dict[str, tuple[ReviewIssue, ...]]
    unmatched: tuple[ReviewIssue, ...]


def match_issues(
    labels: Sequence[Label], issues: Sequence[ReviewIssue], cells: Sequence[Cell]
) -> Matches:
    found = {
        label.id: tuple(issue for issue in issues if matches(issue, label, cells))
        for label in labels
    }
    used = [issue for hits in found.values() for issue in hits]
    return Matches(
        caught={label_id: hits for label_id, hits in found.items() if hits},
        unmatched=tuple(issue for issue in issues if issue not in used),
    )


def matches(issue: ReviewIssue, label: Label, cells: Sequence[Cell]) -> bool:
    named = cells_named(issue.location, cells)
    is_there = named is None or bool(named & label.cells)
    return is_there and any(_has_word(issue.problem, word) for word in label.words)


def cells_named(location: str, cells: Sequence[Cell]) -> set[int] | None:
    """The cells that *location* names, or None for the whole lesson."""
    if _WHOLE in location.lower():
        return None
    numbers: set[int] = set()
    for text in _CELLS_RE.findall(location):
        numbers |= {int(number) for number in re.findall(r"\d+", text)}
        for first, last in _RANGE_RE.findall(text):
            # Cut to the lesson first: a model can write any number.
            numbers |= set(range(int(first), min(int(last) + 1, len(cells))))
    if numbers:
        return {number for number in numbers if number < len(cells)}
    return {n for n, cell in enumerate(cells) if _names_heading(location, cell)}


def _names_heading(location: str, cell: Cell) -> bool:
    if cell.kind != "markdown":
        return False
    return any(heading.lower() in location.lower() for heading in _HEADING_RE.findall(cell.source))


def _has_word(text: str, word: str) -> bool:
    """*word* from its start, so "ip" is not found in "description" but "IPs" counts."""
    return re.search(rf"(?<!\w){re.escape(word)}", text, re.IGNORECASE) is not None

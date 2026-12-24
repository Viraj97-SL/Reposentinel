"""Topics that the owner turned down, recognised in plain code (SPEC-006, FR-12).

A proposal is the same topic as a refused one when:

* it is the same lesson file, whatever its number, or
* the titles are equal, or at least 80% of the subject words of the shorter title are in the
  other one, or
* the refused title has three or more subject words, and all of them are in the title and
  objectives of the proposal.

Subject words are those of the duplicate check in ``placement``. The same subject in entirely
other words is not recognised: the prompt asks for that, code cannot.
"""

from __future__ import annotations

from collections.abc import Iterable

from reposentinel.curriculum.models import Frozen, PlacedOrder
from reposentinel.curriculum.placement import (
    SPREAD_MIN_WORDS,
    TITLE_COVERAGE,
    is_same_file,
    subject_words,
)


class RefusedTopic(Frozen):
    """The title and the lesson file of a plan that the owner rejected."""

    title: str
    path: str


def refusal(placed: PlacedOrder, refused: Iterable[RefusedTopic]) -> str | None:
    """Why *placed* may not be written now, or None."""
    for topic in refused:
        if _is_same_topic(placed, topic):
            return f"the owner turned down the topic {topic.title!r}"
    return None


def _is_same_topic(placed: PlacedOrder, topic: RefusedTopic) -> bool:
    title = placed.order.title
    if is_same_file(placed.path, topic.path) or title.casefold() == topic.title.casefold():
        return True
    new, old = subject_words(title), subject_words(topic.title)
    shorter = min(len(new), len(old))
    if shorter and len(new & old) / shorter >= TITLE_COVERAGE:
        return True
    everything = subject_words(" ".join((title, *placed.order.objectives)))
    return len(old) >= SPREAD_MIN_WORDS and old <= everything

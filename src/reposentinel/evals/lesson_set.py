"""Six real lessons, each as the bot wrote it and as people corrected it (SPEC-005, FR-1).

The files are in ``docs/evals/lessons``. Lesson text is data to review: it is never run here.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, get_args

import yaml
from pydantic import Field

from reposentinel.curriculum.models import (
    Frozen,
    Home,
    LessonFormat,
    Level,
    Operation,
    PlacedOrder,
    WorkOrder,
)
from reposentinel.lessons.models import Cell, Claim, LessonDraft, ResearchNotes, SourceText
from reposentinel.lessons.notebook_edit import read_cells

SET_FOLDER = Path(__file__).resolve().parents[3] / "docs" / "evals" / "lessons"

ErrorType = Literal[
    "oversold", "outdated", "wrong_fact", "wrong_behaviour", "invalid_benchmark", "security"
]
ERROR_TYPES: tuple[str, ...] = get_args(ErrorType)

_PLACE = r"^cell \d+$"
_OBJECTIVES_HEADING = "## What you'll learn"
# A reviewer does not read these fields, and the pull requests do not give them.
_NOT_SAVED = "not saved"


class BenchmarkSetError(ValueError):
    """The files of the set do not fit together."""


class Label(Frozen):
    """One known error of a generated lesson. ``labels.yaml`` explains the fields."""

    id: str
    type: ErrorType
    place: str = Field(pattern=_PLACE)
    also: tuple[str, ...] = ()
    error: str = Field(min_length=1)
    quote: str = Field(min_length=1)
    words: tuple[str, ...] = Field(min_length=1)
    fixed_in: str

    @property
    def cell(self) -> int:
        return _cell_number(self.place)

    @property
    def cells(self) -> frozenset[int]:
        """Every cell that shows the error."""
        return frozenset(_cell_number(place) for place in (self.place, *self.also))


class _File(Frozen):
    commit: str
    path: str
    blob: str


class _Entry(Frozen):
    id: str
    pull_request: int
    held_out: bool
    generated: _File
    corrected: _File
    labels: tuple[Label, ...] = Field(min_length=1)


class _Labels(Frozen):
    lessons: tuple[_Entry, ...]


class _Source(Frozen):
    url: str
    title: str
    claims_then: int
    published: str | None = None
    version: str | None = None
    abstract: str | None = None


class _Sources(Frozen):
    sources: dict[str, tuple[_Source, ...]]


@dataclass(frozen=True)
class LessonVersion:
    """One version of a lesson, ready for a reviewer."""

    commit: str
    blob: str
    content: str
    cells: tuple[Cell, ...]
    placed: PlacedOrder
    draft: LessonDraft


@dataclass(frozen=True)
class BenchmarkLesson:
    id: str
    pull_request: int
    # Reported apart, so that prompts are not fitted to it.
    held_out: bool
    generated: LessonVersion
    corrected: LessonVersion
    labels: tuple[Label, ...]
    notes: ResearchNotes


def load_lessons(folder: Path = SET_FOLDER) -> tuple[BenchmarkLesson, ...]:
    """Read and check the whole set."""
    labels = _Labels.model_validate(_read_yaml(folder / "labels.yaml"))
    sources = _Sources.model_validate(_read_yaml(folder / "sources.yaml")).sources
    return tuple(_lesson(folder, entry, sources.get(entry.id, ())) for entry in labels.lessons)


def _lesson(folder: Path, entry: _Entry, sources: Sequence[_Source]) -> BenchmarkLesson:
    generated = _version(folder / entry.id / "generated.ipynb", entry.generated)
    for label in entry.labels:
        if max(label.cells) >= len(generated.cells):
            raise BenchmarkSetError(f"{label.id} names a cell that the lesson does not have")
    return BenchmarkLesson(
        id=entry.id,
        pull_request=entry.pull_request,
        held_out=entry.held_out,
        generated=generated,
        corrected=_version(folder / entry.id / "corrected.ipynb", entry.corrected),
        labels=entry.labels,
        notes=_notes(sources),
    )


def _version(file: Path, info: _File) -> LessonVersion:
    content = file.read_text(encoding="utf-8")
    cells = read_cells(content)
    return LessonVersion(
        commit=info.commit,
        blob=info.blob,
        content=content,
        cells=cells,
        placed=_placed(info.path, cells),
        draft=LessonDraft(path=info.path, format=LessonFormat.NOTEBOOK, content=content),
    )


def _placed(path: str, cells: Sequence[Cell]) -> PlacedOrder:
    """The work order was not saved. Its title and objectives are read from the lesson itself.

    The corrections also changed objectives that a lesson could not keep, so each version is
    judged by the objectives that it states.
    """
    text = next((c.source for c in cells if _OBJECTIVES_HEADING in c.source), "")
    title = re.search(r"^# (.+)$", text, re.MULTILINE)
    if title is None:
        raise BenchmarkSetError(f"{path} has no title or objectives")
    objectives = re.findall(r"^- (.+)$", text.split(_OBJECTIVES_HEADING)[1], re.MULTILINE)
    folder = path.rpartition("/")[0]
    order = WorkOrder(
        operation=Operation.CREATE,
        home=folder,
        title=title.group(1),
        objectives=tuple(objectives),
        closest_lessons=(_NOT_SAVED,),
        rationale=_NOT_SAVED,
        search_queries=(_NOT_SAVED,),
    )
    home = Home(
        path=folder,
        purpose=_NOT_SAVED,
        level=Level.ALL,
        format=LessonFormat.NOTEBOOK,
        index_files=(),
        progress_section=(),
    )
    return PlacedOrder(order=order, path=path, format=LessonFormat.NOTEBOOK, home=home)


def _notes(sources: Sequence[_Source]) -> ResearchNotes:
    """Stand-ins for the lost notes: each abstract, word for word. Nothing is made up."""
    known = [(source, source.abstract) for source in sources if source.abstract]
    return ResearchNotes(
        sources=tuple(
            SourceText(url=s.url, title=s.title, text=abstract, kind="paper", published=s.published)
            for s, abstract in known
        ),
        claims=tuple(Claim(text=text, source_url=s.url, quote=text) for s, text in known),
    )


def _read_yaml(file: Path) -> object:
    return yaml.safe_load(file.read_text(encoding="utf-8"))


def _cell_number(place: str) -> int:
    return int(place.removeprefix("cell "))

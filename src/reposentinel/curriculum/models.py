"""Shared types for the curriculum-aware workflow (SPEC-001, section 8)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator

from reposentinel.utils.untrusted import clean_text


class Frozen(BaseModel):
    """Immutable base: steps pass new objects on instead of editing old ones."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class Level(StrEnum):
    BEGINNER = "beginner"
    INTERMEDIATE = "intermediate"
    ADVANCED = "advanced"
    ALL = "all"


class LessonFormat(StrEnum):
    NOTEBOOK = "notebook"
    MARKDOWN = "markdown"


class Operation(StrEnum):
    CREATE = "create"
    DEEPEN = "deepen"


class Home(Frozen):
    """A folder where lessons may be placed."""

    path: str
    purpose: str
    level: Level
    format: LessonFormat
    # True: files start with a two-digit number, e.g. ``09_topic.ipynb``.
    numbered: bool = True
    # README files that list this folder's lessons.
    index_files: tuple[str, ...]
    # Headings in PROGRESS.md, outermost first.
    progress_section: tuple[str, ...]


class Curriculum(Frozen):
    homes: tuple[Home, ...]

    def home_for(self, path: str) -> Home | None:
        """The home whose folder directly contains *path*."""
        folder = path.rpartition("/")[0]
        return next((home for home in self.homes if home.path == folder), None)


class LessonRecord(Frozen):
    """One existing notebook or Markdown page."""

    path: str
    title: str
    headings: tuple[str, ...] = ()
    level: Level = Level.ALL
    number: int | None = None
    format: LessonFormat
    linked_from: tuple[str, ...] = ()


class RepoMap(Frozen):
    commit_sha: str
    lessons: tuple[LessonRecord, ...]
    # Every tracked file, so placement can see non-lesson files too.
    files: frozenset[str]

    def get(self, path: str) -> LessonRecord | None:
        return next((lesson for lesson in self.lessons if lesson.path == path), None)


class WorkOrder(Frozen):
    """The architect's proposal for one lesson. A model writes it; code checks it."""

    operation: Operation
    # deepen: an existing lesson. create: ignored, code decides the path.
    target_path: str | None = None
    # create: an approved home folder.
    home: str | None = None
    title: str = Field(min_length=4, max_length=120)
    objectives: tuple[str, ...] = Field(min_length=2, max_length=8)
    prerequisites: tuple[str, ...] = ()
    closest_lessons: tuple[str, ...] = Field(min_length=1, max_length=5)
    rationale: str
    search_queries: tuple[str, ...] = Field(min_length=1, max_length=6)
    # Names from official_docs.yaml. Code adds those the title names (SPEC-005, FR-3).
    technologies: tuple[str, ...] = ()

    @field_validator("rationale")
    @classmethod
    def _without_hidden_text(cls, value: str) -> str:
        """What a person reads must be all there is (SPEC-006, NFR-1).

        Not for the title and the paths: placement refuses a bad one instead of repairing it.
        """
        return clean_text(value)

    @field_validator("objectives", "prerequisites", "search_queries")
    @classmethod
    def _items_without_hidden_text(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(clean_text(value) for value in values)


class PlacedOrder(Frozen):
    """A work order that passed every placement rule."""

    order: WorkOrder
    path: str
    format: LessonFormat
    home: Home
    # Set when code turned a duplicate ``create`` into ``deepen``.
    note: str | None = None
    # Pages that code, never a model, says to read before searching.
    read_first: tuple[str, ...] = ()
    # Code ordered a second look at a merged lesson (SPEC-006, FR-10).
    is_recheck: bool = False


class PlacementError(ValueError):
    """The work order breaks a placement rule."""

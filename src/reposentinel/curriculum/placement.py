"""Decide, in plain code, where a proposed lesson goes (SPEC-001 FR-3 to FR-5).

The model proposes a ``WorkOrder``. Nothing it says about file paths is trusted:
a new file's path is built here, and an edited file must already exist in an
approved home.

Duplicate check (FR-4). Titles, file names and headings become sets of words:
lower case, abbreviations and their long forms written the same way, plurals
trimmed, generic words dropped. A lesson covers a proposed topic when:

* most topic words are in its title or file name (strongest), or
* one of its headings holds every topic word, or
* a topic of several words is wholly found across its title and headings.
"""

from __future__ import annotations

import re
from typing import NamedTuple

from reposentinel.curriculum.models import (
    Curriculum,
    Home,
    LessonFormat,
    LessonRecord,
    Operation,
    PlacedOrder,
    PlacementError,
    RepoMap,
    WorkOrder,
)
from reposentinel.curriculum.official_docs import with_official_docs
from reposentinel.utils.content_safety import slugify

# Share of the topic's words that a title or file name must hold.
TITLE_COVERAGE = 0.8
# A heading alone only counts for topics at least this long.
HEADING_MIN_WORDS = 2
# Words spread over title and headings only count for topics at least this long.
SPREAD_MIN_WORDS = 3
MAX_SLUG_LENGTH = 60
MAX_PATH_LENGTH = 200
MAX_LESSON_NUMBER = 99

_TITLE_MATCH, _HEADING_MATCH, _SPREAD_MATCH = 3, 2, 1

# Long forms and variants are rewritten so that both spellings compare equal.
_PHRASES = (
    (r"graph ?rag", "graph rag"),
    (r"retrieval[ -]augmented generation", "rag"),
    (r"large language models?", "llm"),
    (r"natural language processing", "nlp"),
    (r"computer vision", "cv"),
    (r"model context protocol", "mcp"),
    (r"machine learning", "ml"),
    (r"artificial intelligence", "ai"),
    (r"principal component analysis", "pca"),
    # Verb forms and British or American spellings of the same subject.
    (r"evals?|evaluat\w*", "evaluation"),
    (r"quanti[sz]\w*", "quantization"),
    (r"optimi[sz]\w*", "optimization"),
    (r"deploy\w*", "deploy"),
)
# "... for Data Scientists" names the audience, not the subject.
_AUDIENCE = re.compile(r"\bfor (?:(?:data|ml|ai) )?(?:scientists?|engineers?)\b")
# Words that say how, how hard or what kind of page, never what about.
_GENERIC = frozenset(
    """a an and the of to in on for with from your how what using use vs
    advanced intermediate beginner basic basics introduction intro fundamentals
    guide deep dive overview technique practical complete mastery
    build building notebook lesson tutorial exercise part summary challenge
    paper digest scratch based ai ml learning system
    explained understanding mastering handling""".split()
)
_LEVEL_WORDS = frozenset(
    {"beginner", "basic", "introduction", "intro", "fundamentals", "intermediate", "advanced"}
)
# Pages that list lessons; they do not teach the topics they name.
_INDEX_NAMES = frozenset({"readme.md", "progress.md", "changelog.md", "contributing.md"})
_SUFFIX = {LessonFormat.NOTEBOOK: ".ipynb", LessonFormat.MARKDOWN: ".md"}
# An allow-list: no spaces, separators, control or invisible characters.
_FILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-]*")
_NUMBER_PREFIX = re.compile(r"(\d{2})_")


class _Match(NamedTuple):
    """How well one lesson covers a topic. Compared field by field, best first."""

    strength: int
    editable: bool
    precision: float
    same_level: bool
    same_home: bool


def is_approved_path(path: str, curriculum: Curriculum) -> bool:
    """True only for a lesson file directly inside an approved home (FR-5)."""
    if len(path) > MAX_PATH_LENGTH or "\\" in path:
        return False
    home = curriculum.home_for(path)
    if home is None:
        return False
    segments = path.split("/")
    if segments[0] == "docs" or any(part.startswith(".") or not part for part in segments):
        return False
    name = segments[-1]
    if not _FILE_NAME.fullmatch(name) or name.lower() in _INDEX_NAMES:
        return False
    return name.endswith(_SUFFIX[home.format])


def place(
    order: WorkOrder,
    repo_map: RepoMap,
    curriculum: Curriculum,
    open_pr_paths: frozenset[str] = frozenset(),
) -> PlacedOrder:
    """Check a work order and fix its path. Raises ``PlacementError``."""
    _check_text(order, repo_map)
    if order.operation is Operation.DEEPEN:
        placed = _deepen(order, order.target_path, repo_map, curriculum, note=None)
    else:
        placed = _create_or_redirect(order, repo_map, curriculum)
    if _in_open_pr(placed.path, open_pr_paths):
        raise PlacementError(f"an open pull request already changes {placed.path}")
    if not is_approved_path(placed.path, curriculum):
        raise PlacementError(f"{placed.path!r} is not an approved lesson path")
    return with_official_docs(placed)


def _check_text(order: WorkOrder, repo_map: RepoMap) -> None:
    if not order.title.isprintable():
        raise PlacementError("the title has control or invisible characters")
    for path in order.closest_lessons:
        if repo_map.get(path) is None:
            raise PlacementError(f"closest lesson {path!r} does not exist")


def _deepen(
    order: WorkOrder,
    target: str | None,
    repo_map: RepoMap,
    curriculum: Curriculum,
    note: str | None,
) -> PlacedOrder:
    if target is None or repo_map.get(target) is None:
        raise PlacementError(f"deepen target {target!r} does not exist")
    home = curriculum.home_for(target)
    if home is None or not is_approved_path(target, curriculum):
        raise PlacementError(f"deepen target {target!r} is outside the approved homes")
    update = {"operation": Operation.DEEPEN, "target_path": target, "home": home.path}
    return PlacedOrder(
        order=order.model_copy(update=update),
        path=target,
        format=home.format,
        home=home,
        note=note,
    )


def _create_or_redirect(order: WorkOrder, repo_map: RepoMap, curriculum: Curriculum) -> PlacedOrder:
    home = next((item for item in curriculum.homes if item.path == order.home), None)
    if home is None:
        raise PlacementError(f"{order.home!r} is not an approved home")
    topic = subject_words(order.title)
    slug = slugify(order.title)[:MAX_SLUG_LENGTH].rstrip("_")
    if not topic or not slug:
        raise PlacementError(f"the title {order.title!r} names no specific subject")
    duplicate = _closest_duplicate(order.title, home, repo_map, curriculum)
    if duplicate is None:
        return _create(order, slug, home, repo_map)
    if not is_approved_path(duplicate.path, curriculum):
        raise PlacementError(
            f"{order.title!r} is already covered by {duplicate.path}, outside the approved homes"
        )
    note = f"{order.title!r} is already covered by {duplicate.path}, so it is deepened instead"
    return _deepen(order, duplicate.path, repo_map, curriculum, note)


def _create(order: WorkOrder, slug: str, home: Home, repo_map: RepoMap) -> PlacedOrder:
    name = slug + _SUFFIX[home.format]
    if home.numbered:
        name = f"{_next_number(home, repo_map):02d}_{name}"
    path = f"{home.path}/{name}"
    if path.lower() in {existing.lower() for existing in repo_map.files}:
        raise PlacementError(f"{path} already exists")
    update = {"target_path": None}
    return PlacedOrder(
        order=order.model_copy(update=update), path=path, format=home.format, home=home
    )


def _next_number(home: Home, repo_map: RepoMap) -> int:
    used = [0]
    for path in repo_map.files:
        folder, _, name = path.rpartition("/")
        match = _NUMBER_PREFIX.match(name)
        if folder == home.path and match:
            used.append(int(match[1]))
    number = max(used) + 1
    if number > MAX_LESSON_NUMBER:
        raise PlacementError(f"{home.path} has no two-digit number left")
    return number


def _in_open_pr(path: str, open_pr_paths: frozenset[str]) -> bool:
    return any(is_same_file(path, other) for other in open_pr_paths)


def is_same_file(path: str, other: str) -> bool:
    """Same file, or the same new lesson under another number."""

    def key(value: str) -> tuple[str, str]:
        folder, _, name = value.rpartition("/")
        return folder, _NUMBER_PREFIX.sub("", name, count=1).lower()

    return key(path) == key(other)


def subject_words(text: str) -> frozenset[str]:
    """The subject words of a title or heading."""
    lowered = text.lower().replace("_", " ")
    for pattern, short in _PHRASES:
        lowered = re.sub(rf"\b(?:{pattern})\b", short, lowered)
    lowered = _AUDIENCE.sub(" ", lowered)
    found = (_singular(word) for word in re.findall(r"[a-z0-9]+", lowered))
    return frozenset(word for word in found if len(word) > 1 and word not in _GENERIC)


def _singular(word: str) -> str:
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def _closest_duplicate(
    title: str, home: Home, repo_map: RepoMap, curriculum: Curriculum
) -> LessonRecord | None:
    """The lesson that best covers *title*, or None when it is new."""
    best: tuple[_Match, LessonRecord] | None = None
    for lesson in sorted(repo_map.lessons, key=lambda item: item.path):
        if lesson.path.rpartition("/")[2].lower() in _INDEX_NAMES:
            continue
        match = _compare(title, lesson, home, curriculum)
        if match and (best is None or match > best[0]):
            best = (match, lesson)
    return best[1] if best else None


def _compare(title: str, lesson: LessonRecord, home: Home, curriculum: Curriculum) -> _Match | None:
    topic = subject_words(title)
    stem = _NUMBER_PREFIX.sub("", lesson.path.rpartition("/")[2].rpartition(".")[0], count=1)
    names = (subject_words(lesson.title), subject_words(stem))
    headings = [subject_words(heading) for heading in lesson.headings]
    strength = _strength(topic, names, headings)
    if not strength:
        return None
    levels = _LEVEL_WORDS & set(re.findall(r"[a-z]+", title.lower()))
    own_levels = set(re.findall(r"[a-z]+", f"{lesson.title} {stem}".lower().replace("_", " ")))
    return _Match(
        strength=strength,
        editable=is_approved_path(lesson.path, curriculum),
        precision=max(len(topic & name) / len(name) if name else 0.0 for name in names),
        same_level=bool(levels & own_levels),
        same_home=curriculum.home_for(lesson.path) == home,
    )


def _strength(
    topic: frozenset[str],
    names: tuple[frozenset[str], ...],
    headings: list[frozenset[str]],
) -> int:
    if any(len(topic & name) / len(topic) >= TITLE_COVERAGE for name in names):
        return _TITLE_MATCH
    if len(topic) >= HEADING_MIN_WORDS and any(topic <= heading for heading in headings):
        return _HEADING_MATCH
    named = frozenset().union(*names)
    everything = named.union(*headings)
    if len(topic) >= SPREAD_MIN_WORDS and topic <= everything and topic & named:
        return _SPREAD_MATCH
    return 0

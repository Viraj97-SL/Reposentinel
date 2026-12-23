"""What the target repository teaches: every lesson, its outline and who links to it."""

from __future__ import annotations

import json
import posixpath
import re
from collections.abc import Iterator, Mapping
from itertools import groupby
from urllib.parse import unquote

from markdown_it import MarkdownIt
from markdown_it.token import Token

from reposentinel.curriculum.models import Curriculum, LessonFormat, LessonRecord, Level, RepoMap

_PARSER = MarkdownIt("commonmark").enable("table")
_LESSON_FOLDER_RE = re.compile(r"(?:0\d|1[01])_[^/]*")
_NUMBER_RE = re.compile(r"(\d{2})_")
_SCHEME_RE = re.compile(r"(?i)^(?:[a-z][a-z0-9+.-]*:|//)")
_HTML_LINK_RE = re.compile(r"""(?i)<a\s[^>]*?href\s*=\s*["']([^"']+)["']""")
_NAV_PATH_RE = re.compile(r"""(?:^\s*-\s+|:\s+)["']?([^\s"':]+\.(?:md|ipynb))["']?\s*$""")

_MAX_HEADINGS = 25
_MAX_TEXT = 120
# Headings per lesson to try, most first, until the rendered map fits.
_HEADING_BUDGETS = (_MAX_HEADINGS, 12, 6, 3, 0)


def build_repo_map(
    files: Mapping[str, str | None], commit_sha: str, curriculum: Curriculum
) -> RepoMap:
    """Map every lesson in *files* (all tracked paths; ``None`` means not loaded)."""
    links = _inbound_links(files)
    lessons = tuple(
        _record(path, files[path], curriculum, links.get(path, ()))
        for path in sorted(files)
        if _is_lesson(path)
    )
    return RepoMap(commit_sha=commit_sha, lessons=lessons, files=frozenset(files))


def _is_lesson(path: str) -> bool:
    parts = path.split("/")
    return (
        len(parts) > 1
        and _LESSON_FOLDER_RE.fullmatch(parts[0]) is not None
        and not any(part.startswith(".") for part in parts)
        and parts[-1] != "README.md"
        and parts[-1].endswith((".ipynb", ".md"))
    )


def _record(
    path: str, text: str | None, curriculum: Curriculum, linked_from: tuple[str, ...]
) -> LessonRecord:
    name = path.rpartition("/")[2]
    notebook = name.endswith(".ipynb")
    sources = _notebook_markdown(text) if notebook else [text or ""]
    found = [heading for source in sources for heading in _headings(source)]
    title = next((value for level, value in found if level == 1), "")
    number = _NUMBER_RE.match(name)
    return LessonRecord(
        path=path,
        title=title or _filename_title(name),
        headings=tuple(value for level, value in found if level in (2, 3))[:_MAX_HEADINGS],
        level=_level(path, curriculum),
        number=int(number.group(1)) if number else None,
        format=LessonFormat.NOTEBOOK if notebook else LessonFormat.MARKDOWN,
        linked_from=linked_from,
    )


def _level(path: str, curriculum: Curriculum) -> Level:
    home = curriculum.home_for(path)
    if home:
        return home.level
    folders = path.split("/")[:-1]
    return next((level for level in Level if level.value in folders), Level.ALL)


def _filename_title(name: str) -> str:
    stem = name.rpartition(".")[0]
    words = " ".join(re.sub(r"^\d+_", "", stem).replace("_", " ").split())
    title = words or " ".join(stem.split()) or name
    return (title[:1].upper() + title[1:])[:_MAX_TEXT]


def _notebook_markdown(text: str | None) -> list[str]:
    """Markdown cell sources; empty for a notebook that is missing or broken."""
    try:
        cells = json.loads(text or "")["cells"]
        return ["".join(cell["source"]) for cell in cells if cell.get("cell_type") == "markdown"]
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return []


def _headings(markdown: str) -> Iterator[tuple[int, str]]:
    """(level, plain text) of each rendered heading; code blocks are never headings."""
    tokens = _PARSER.parse(markdown)
    for token, inline in zip(tokens, tokens[1:], strict=False):
        if token.type != "heading_open":
            continue
        plain = "".join(
            child.content
            for child in inline.children or []
            if child.type in ("text", "text_special", "code_inline")
        )
        value = " ".join(plain.split())[:_MAX_TEXT].strip()
        if value:
            yield int(token.tag[1:]), value


def linked_paths(index_path: str, text: str) -> set[str]:
    """Repository paths that the Markdown page or ``mkdocs.yml`` at *index_path* links to."""
    if index_path.endswith((".yml", ".yaml")):
        return set(_nav_paths(text))
    folder = posixpath.dirname(index_path)
    resolved = (_resolve(folder, href) for href in _hrefs(_PARSER.parse(text)))
    return {path for path in resolved if path}


def _hrefs(tokens: list[Token]) -> Iterator[str]:
    for token in tokens:
        if token.type == "link_open":
            yield str(token.attrGet("href") or "")
        elif token.type in ("html_block", "html_inline"):
            yield from _HTML_LINK_RE.findall(token.content)
        yield from _hrefs(token.children or [])


def _resolve(folder: str, href: str) -> str | None:
    """The repository path *href* points at, or ``None`` if it leaves the repository."""
    if _SCHEME_RE.match(href):
        return None
    target = unquote(href.split("#")[0].split("?")[0])
    if not target:
        return None
    joined = target.lstrip("/") if target.startswith("/") else posixpath.join(folder, target)
    path = posixpath.normpath(joined)
    return None if path == ".." or path.startswith("../") else path


def _nav_paths(text: str) -> Iterator[str]:
    """Pages in the ``nav:`` block. The file has custom YAML tags, so read it as text."""
    in_nav = False
    for line in text.splitlines():
        if line and not line[0].isspace() and not line.startswith(("-", "#")):
            in_nav = line.startswith("nav:")
        elif in_nav and (match := _NAV_PATH_RE.search(line)):
            yield match.group(1)


def _inbound_links(files: Mapping[str, str | None]) -> dict[str, tuple[str, ...]]:
    inbound: dict[str, list[str]] = {}
    for index in sorted(files):
        text = files[index]
        name = index.rpartition("/")[2]
        if text is None or name not in ("README.md", "PROGRESS.md", "mkdocs.yml"):
            continue
        for target in linked_paths(index, text):
            inbound.setdefault(target, []).append(index)
    return {target: tuple(indexes) for target, indexes in inbound.items()}


def render_repo_map(repo_map: RepoMap, max_chars: int) -> str:
    """Compact text for a model prompt, grouped by folder, at most *max_chars* long.

    Headings are cut before lessons, and any lesson left out is counted in the text.
    Titles stay untrusted: the caller puts the result inside ``<untrusted>`` tags.
    """
    for budget in _HEADING_BUDGETS:
        text = "\n".join(_lines(repo_map.lessons, budget))
        if len(text) <= max_chars:
            return text
    return _truncate(repo_map.lessons, max_chars)


def _lines(lessons: tuple[LessonRecord, ...], heading_budget: int) -> Iterator[str]:
    for folder, group in groupby(lessons, key=lambda item: posixpath.dirname(item.path)):
        yield f"## {folder}"
        for lesson in group:
            yield f"- {posixpath.basename(lesson.path)}: {_plain(lesson.title)}"
            if heading_budget and lesson.headings:
                yield "  " + "; ".join(map(_plain, lesson.headings[:heading_budget]))


def _plain(text: str) -> str:
    """Stop repository text from opening or closing prompt tags."""
    return text.replace("<", "‹").replace(">", "›")


def _truncate(lessons: tuple[LessonRecord, ...], max_chars: int) -> str:
    lines = list(_lines(lessons, 0))
    while lines:
        lines.pop()
        shown = sum(line.startswith("- ") for line in lines)
        note = f"({len(lessons) - shown} lessons not shown: size limit)"
        text = "\n".join([*lines, note])
        if len(text) <= max_chars:
            return text
    raise ValueError(f"max_chars={max_chars} is too small to describe the repository")

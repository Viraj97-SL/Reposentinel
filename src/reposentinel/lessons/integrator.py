"""Link a new lesson from the index files (FR-12). Plain code, no model.

Files are edited by inserting whole lines, so every existing line stays as it was.
The only lines ever rewritten are headings that carry a lesson count.
"""

from __future__ import annotations

import json
import posixpath
import re
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import quote

from markdown_it import MarkdownIt

from reposentinel.curriculum.models import LessonFormat, Operation, PlacedOrder
from reposentinel.curriculum.repo_map import linked_paths
from reposentinel.lessons.models import LessonDraft, LessonStoppedError

_PARSER = MarkdownIt("commonmark").enable("table")
_LINE_RE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+\Z")
_CELL_SPLIT_RE = re.compile(r"(?<!\\)\|")
_LINK_LABEL_RE = re.compile(r"\[((?:\\.|[^\\\]])*)\]\(")
_COUNT_RE = re.compile(r"\((\d+)\)(?=\s*$)")
_README_COUNT_RE = re.compile(r"^(#+\s+)(\d+)(?=\s+Must-Know\b)")
_PACKAGE_RE = re.compile(
    r"(?P<name>[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)"
    r"(?P<extras>\[[A-Za-z0-9,._-]+\])?"
    r"(?P<spec>(?:(?:==|>=|<=|~=|!=|<|>)[0-9][A-Za-z0-9.*+!-]*,?)*)(?<!,)"
)
_REQUIREMENTS = "requirements.txt"
_REQUIREMENTS_HEADER = "# Added for lessons"
_MKDOCS = ".mkdocs/mkdocs.yml"
_PROGRESS = "PROGRESS.md"
_CHANGELOG = "CHANGELOG.md"


@dataclass
class _Doc:
    """A file as lines that keep their own endings."""

    lines: list[str]
    eol: str

    @classmethod
    def parse(cls, text: str) -> _Doc:
        return cls(_LINE_RE.findall(text), "\r\n" if "\r\n" in text else "\n")

    def text(self) -> str:
        return "".join(self.lines)

    def bare(self, index: int) -> str:
        return self.lines[index].rstrip("\r\n")

    def insert(self, index: int, new: list[str]) -> None:
        """Insert lines, keeping a missing final newline missing."""
        added = [line + self.eol for line in new]
        last = self.lines[-1] if self.lines else ""
        if index >= len(self.lines) and last and not last.endswith(("\r", "\n")):
            self.lines[-1] = last + self.eol
            added[-1] = new[-1]
        self.lines[index:index] = added

    def headings(self) -> list[tuple[int, int, str]]:
        """(line, level, text) for real headings, never ones inside code."""
        tokens = _PARSER.parse(self.text())
        return [
            (token.map[0], int(token.tag[1:]), inline.content)
            for token, inline in zip(tokens, tokens[1:], strict=False)
            if token.type == "heading_open" and token.map
        ]

    def tables(self) -> list[tuple[int, int]]:
        tokens = _PARSER.parse(self.text())
        return [(t.map[0], t.map[1]) for t in tokens if t.type == "table_open" and t.map]

    def section_end(self, start: int) -> int:
        """Line after the section that the heading on line *start* opens."""
        headings = self.headings()
        level = next(lvl for line, lvl, _ in headings if line == start)
        ends = (line for line, lvl, _ in headings if line > start and lvl <= level)
        return next(ends, len(self.lines))

    def after_last(self, start: int, end: int, prefix: str, having: str = "") -> int | None:
        found = [
            i
            for i in range(start, end)
            if self.bare(i).lstrip().startswith(prefix) and having in self.bare(i)
        ]
        return found[-1] + 1 if found else None

    def content_end(self, start: int, end: int) -> int:
        """End of a section, before trailing blank lines and rules."""
        while end > start + 1 and self.bare(end - 1).strip() in ("", "---"):
            end -= 1
        return end


def integrate(placed: PlacedOrder, draft: LessonDraft, files: Mapping[str, str]) -> dict[str, str]:
    """New full text of each index file that must change for this lesson."""
    _check_path(placed, draft)
    changes: dict[str, str] = {}

    def apply(path: str, new: str) -> None:
        if new != files[path]:
            changes[path] = new

    if placed.order.operation is Operation.CREATE:
        for index in placed.home.index_files:
            apply(index, _add_to_readme(index, _require(files, index), placed))
        apply(_PROGRESS, _add_to_progress(_require(files, _PROGRESS), placed))
        if placed.format is LessonFormat.MARKDOWN and _MKDOCS in files:
            apply(_MKDOCS, _add_to_nav(files[_MKDOCS], placed))
    apply(_CHANGELOG, _add_to_changelog(_require(files, _CHANGELOG), placed))
    if draft.packages:
        apply(_REQUIREMENTS, _add_packages(_require(files, _REQUIREMENTS), draft.packages))
    return changes


def _check_path(placed: PlacedOrder, draft: LessonDraft) -> None:
    folder, _, name = placed.path.rpartition("/")
    safe = folder == placed.home.path and name.isprintable() and "`" not in name
    if draft.path != placed.path or not safe:
        raise LessonStoppedError(f"the draft path {draft.path!r} is not the placed lesson path")


def _require(files: Mapping[str, str], path: str) -> str:
    if path not in files:
        raise LessonStoppedError(f"index file {path} was not found")
    return files[path]


def _title(placed: PlacedOrder) -> str:
    """The model's title as inert inline text: one line, no links, HTML or table cells."""
    text = " ".join("".join(c if c.isprintable() else " " for c in placed.order.title).split())
    text = re.sub(r"&(?=#?\w+;)", "&amp;", text).replace("<", "&lt;").replace(">", "&gt;")
    text = re.sub(r"([\\`\[\]|])", r"\\\1", text)
    # Break the bare addresses that GitHub would turn into links.
    text = text.replace("://", "&#58;//")
    return re.sub(r"(?i)\bwww\.", lambda m: m.group()[:-1] + "&#46;", text) or "Untitled"


def _href(index: str, path: str) -> str:
    return quote(posixpath.relpath(path, posixpath.dirname(index) or "."), safe="/._-&")


def _add_to_readme(index: str, text: str, placed: PlacedOrder) -> str:
    if placed.path in linked_paths(index, text):
        return text
    doc = _Doc.parse(text)
    table = _lesson_table(doc, index, placed)
    if table:
        doc.insert(table[1], [_table_row(doc, index, table, placed)])
        _bump_readme_count(doc)
    else:
        _add_to_list(doc, f"- [{_title(placed)}]({_href(index, placed.path)})")
    return doc.text()


def _lesson_table(doc: _Doc, index: str, placed: PlacedOrder) -> tuple[int, int] | None:
    """The table that already lists this folder's lessons.

    With several, a home for all levels takes the "Intermediate" one, else the last.
    """
    found = [
        (start, end)
        for start, end in doc.tables()
        if any(_link_column(index, doc.bare(i), placed) is not None for i in range(start + 2, end))
    ]
    if not found:
        return None
    headings = doc.headings()
    for level in (placed.home.level.value, "intermediate"):
        for start, end in found:
            above = [title for line, _, title in headings if line < start]
            if above and level in above[-1].lower():
                return start, end
    return found[-1]


def _cells(row: str) -> list[str]:
    inner = row.strip().removeprefix("|").removesuffix("|")
    return [cell.strip() for cell in _CELL_SPLIT_RE.split(inner)]


def _link_column(index: str, row: str, placed: PlacedOrder) -> int | None:
    """Which cell of *row* links to a lesson in the home folder."""
    for column, cell in enumerate(_cells(row)):
        for target in linked_paths(index, cell):
            if posixpath.dirname(target) == placed.home.path and target.endswith((".md", ".ipynb")):
                if not target.endswith("README.md"):
                    return column
    return None


def _table_row(doc: _Doc, index: str, table: tuple[int, int], placed: PlacedOrder) -> str:
    """A row shaped like the table's existing lesson rows."""
    start, end = table
    header = _cells(doc.bare(start))
    rows = [doc.bare(i) for i in range(start + 2, end)]
    columns = [c for row in rows if (c := _link_column(index, row, placed)) is not None]
    # Ties go to the leftmost column.
    link_at = max(sorted(set(columns)), key=columns.count)
    sample = next(row for row in reversed(rows) if _link_column(index, row, placed) == link_at)
    title = _title(placed)
    cells = ["—"] * len(header)
    title_at = next(
        (i for i, name in enumerate(header) if i != link_at and name.lower() != "week"), None
    )
    if title_at is not None:
        bold = _cells(sample)[title_at].startswith("**")
        cells[title_at] = f"**{title}**" if bold else title
    label = _link_label(_cells(sample)[link_at], placed.path, title)
    cells[link_at] = f"[{label}]({_href(index, placed.path)})"
    return "| " + " | ".join(cells) + " |"


def _link_label(sample_cell: str, path: str, title: str) -> str:
    match = _LINK_LABEL_RE.search(sample_cell)
    label = match.group(1) if match else ""
    if label.endswith((".ipynb", ".md")):
        return re.sub(r"([\\`\[\]|<>])", r"\\\1", posixpath.basename(path))
    return label if label.startswith("→") else title


def _bump_readme_count(doc: _Doc) -> None:
    for line, _, _ in doc.headings():
        doc.lines[line] = _README_COUNT_RE.sub(
            lambda m: f"{m.group(1)}{int(m.group(2)) + 1}", doc.lines[line]
        )


def _add_to_list(doc: _Doc, bullet: str) -> None:
    """Add to the "Lessons" list, creating it above the closing navigation."""
    start = next((line for line, _, title in doc.headings() if title == "Lessons"), None)
    if start is not None:
        end = doc.section_end(start)
        at = doc.after_last(start, end, "- [")
        doc.insert(at if at is not None else doc.content_end(start, end), [bullet])
        return
    at = _navigation_start(doc)
    block = ["## Lessons", "", bullet, ""]
    if at > 0 and doc.bare(at - 1).strip():
        block.insert(0, "")
    if at >= len(doc.lines):
        block.pop()
    doc.insert(at, block)


def _navigation_start(doc: _Doc) -> int:
    nav = [line for line, _, title in doc.headings() if title == "Navigation"]
    nav += [i for i in range(len(doc.lines)) if doc.bare(i).startswith("*Back to")]
    # A "Back to" inside a code block is followed by the closing fence, not the end.
    nav = [i for i in nav if not any("```" in line for line in doc.lines[i:])]
    if not nav:
        return len(doc.lines)
    at = nav[-1]
    above = at - 1
    while above >= 0 and not doc.bare(above).strip():
        above -= 1
    return above if above >= 0 and doc.bare(above).strip() == "---" else at


def _find_section(doc: _Doc, titles: tuple[str, ...]) -> tuple[int, int]:
    start, end = 0, len(doc.lines)
    for wanted in titles:
        found = next(
            (
                line
                for line, _, title in doc.headings()
                if start <= line < end and _COUNT_RE.sub("", title).strip() == wanted
            ),
            None,
        )
        if found is None:
            raise LessonStoppedError(f"{_PROGRESS} has no section {' > '.join(titles)!r}")
        start, end = found, doc.section_end(found)
    return start, end


def _add_to_progress(text: str, placed: PlacedOrder) -> str:
    if placed.path in linked_paths(_PROGRESS, text):
        return text
    doc = _Doc.parse(text)
    start, end = _find_section(doc, placed.home.progress_section)
    # After the last lesson link, so closing checklist items stay last.
    at = doc.after_last(start, end, "- [", "](") or doc.after_last(start, end, "- [")
    bullet = f"- [ ] [{_title(placed)}]({_href(_PROGRESS, placed.path)})"
    doc.insert(at if at is not None else doc.content_end(start, end), [bullet])
    doc.lines[start] = _COUNT_RE.sub(lambda m: f"({int(m.group(1)) + 1})", doc.lines[start])
    return doc.text()


def _add_to_nav(text: str, placed: PlacedOrder) -> str:
    """Add after the last menu entry from the same folder, if there is one."""
    if placed.path in linked_paths(_MKDOCS, text):
        return text
    doc = _Doc.parse(text)
    siblings = [
        i
        for i in range(len(doc.lines))
        if (match := re.match(r"(\s*)- [^#]*?:\s+[\"']?([^\s\"']+)", doc.bare(i)))
        and posixpath.dirname(match.group(2)) == placed.home.path
    ]
    if not siblings:
        return text
    last = siblings[-1]
    indent = doc.bare(last)[: len(doc.bare(last)) - len(doc.bare(last).lstrip())]
    # The theme does not escape menu titles, and Markdown escapes would show.
    title = " ".join(placed.order.title.split()).replace("<", "&lt;").replace(">", "&gt;")
    title = title.replace("://", "&#58;//")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 .,()/&+_-]*", title):
        title = json.dumps("".join(c for c in title if c.isprintable()), ensure_ascii=False)
    doc.insert(last + 1, [f"{indent}- {title}: {placed.path}"])
    return doc.text()


def _add_to_changelog(text: str, placed: PlacedOrder) -> str:
    if placed.order.operation is Operation.CREATE:
        group, entry = "Added", f"- `{placed.path}` — {_title(placed)}"
    else:
        group, entry = "Changed", f"- `{placed.path}` — deepened: {_title(placed)}"
    doc = _Doc.parse(text)
    start = _unreleased(doc)
    end = doc.section_end(start)
    if any(doc.bare(i) == entry for i in range(start, end)):
        return text
    sub = next(
        (line for line, _, title in doc.headings() if start < line < end and title == group), None
    )
    if sub is None:
        at = doc.content_end(start, end)
        doc.insert(at, ["", f"### {group}", entry])
    else:
        sub_end = doc.section_end(sub)
        last = doc.after_last(sub, sub_end, "- ")
        doc.insert(last if last is not None else sub + 1, [entry])
    return doc.text()


def _unreleased(doc: _Doc) -> int:
    """Line of the Unreleased heading, creating the section above the newest version."""
    versions = [(line, title) for line, level, title in doc.headings() if level == 2]
    for line, title in versions:
        if title.strip("[] ").lower() == "unreleased":
            return line
    if not versions:
        raise LessonStoppedError(f"{_CHANGELOG} has no version section")
    at = versions[0][0]
    doc.insert(at, ["## [Unreleased]", "", "---", ""])
    return at


def _normalised(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _add_packages(text: str, packages: tuple[str, ...]) -> str:
    doc = _Doc.parse(text)
    present = {
        _normalised(match.group())
        for line in doc.lines
        if (match := re.match(r"[A-Za-z0-9._-]+", line.strip()))
    }
    new: list[str] = []
    for package in packages:
        match = _PACKAGE_RE.fullmatch(package)
        if not match:
            raise LessonStoppedError(f"not a plain PyPI requirement: {package[:80]!r}")
        if _normalised(match["name"]) not in present:
            present.add(_normalised(match["name"]))
            # The file states floors, not exact pins.
            spec = re.sub(r"^==([^,*]+)$", r">=\1", match["spec"])
            new.append(f"{match['name']}{match['extras'] or ''}{spec}")
    if not new:
        return text
    if _REQUIREMENTS_HEADER not in (doc.bare(i) for i in range(len(doc.lines))):
        new = ["", _REQUIREMENTS_HEADER, *new]
    doc.insert(len(doc.lines), new)
    return doc.text()

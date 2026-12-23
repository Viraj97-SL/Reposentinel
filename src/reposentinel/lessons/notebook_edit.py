"""Build notebooks and edit lessons without touching anything that was not named (FR-7, FR-8).

A notebook is never re-serialised: the new cells are spliced into the original text, so
indentation, key order, escapes, line endings and the final newline all survive.
"""

from __future__ import annotations

import ast
import io
import json
import re
import tokenize
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from reposentinel.lessons.models import Cell, CellEdit, LessonStoppedError, SectionEdit

# The learning repository, as it is written in every existing Colab badge.
_BADGE_REPO = "viraj97-sl/ai-ml-ds-learning-hub"
_BADGE_IMAGE = "https://colab.research.google.com/assets/colab-badge.svg"
_BADGE_MARK = "colab-badge"
_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]|$)")
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_MAGIC_RE = re.compile(r"^\s*(?:[\w, ]+=\s*)?[!%]")
_METADATA = {
    "kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
    "language_info": {"name": "python", "version": "3.11.0"},
}


def badge_urls(path: str) -> tuple[str, str]:
    """The two links of the Colab badge for the notebook at *path*."""
    base = f"https://colab.research.google.com/github/{_BADGE_REPO}/blob/master"
    return f"{base}/{quote(path)}", _BADGE_IMAGE


def _badge(path: str) -> Cell:
    target, image = badge_urls(path)
    html = f'<a href="{target}" target="_parent"><img src="{image}" alt="Open In Colab"/></a>'
    return Cell(kind="markdown", source=html)


def _cell_dict(cell: Cell, cell_id: str | None, metadata: dict[str, Any]) -> dict[str, Any]:
    data: dict[str, Any] = {"cell_type": cell.kind}
    if cell.kind == "code":
        data["execution_count"] = None
    if cell_id is not None:
        data["id"] = cell_id
    data["metadata"] = metadata
    if cell.kind == "code":
        data["outputs"] = []
    data["source"] = cell.source.splitlines(keepends=True)
    return data


def build_notebook(cells: Sequence[Cell], path: str) -> str:
    """A new nbformat 4.5 notebook in the house style, with the Colab badge first."""
    body = [c for c in cells if not (c.kind == "markdown" and _BADGE_MARK in c.source)]
    dicts = [_cell_dict(c, f"cell-{i:02d}", {}) for i, c in enumerate([_badge(path), *body])]
    notebook = {"cells": dicts, "metadata": _METADATA, "nbformat": 4, "nbformat_minor": 5}
    return json.dumps(notebook, indent=1, ensure_ascii=False)


def _load(content: str) -> list[dict[str, Any]]:
    try:
        data = json.loads(content.removeprefix("\ufeff"))
    except (ValueError, RecursionError) as exc:
        raise LessonStoppedError(f"the notebook is not valid JSON: {exc}") from exc
    cells = data.get("cells") if isinstance(data, dict) else None
    if not isinstance(cells, list) or not all(_is_cell(c) for c in cells):
        raise LessonStoppedError("the notebook has no readable list of cells")
    return cells


def _is_cell(cell: object) -> bool:
    if not isinstance(cell, dict) or not isinstance(cell.get("cell_type"), str):
        return False
    source = cell.get("source")
    if isinstance(source, str):
        return True
    return isinstance(source, list) and all(isinstance(line, str) for line in source)


def read_cells(content: str) -> tuple[Cell, ...]:
    """The notebook's cells in order. Raw cells are read as Markdown."""
    return tuple(
        Cell(
            kind="code" if c["cell_type"] == "code" else "markdown",
            source="".join(c["source"]),
        )
        for c in _load(content)
    )


def _complete(python: list[str]) -> bool:
    """True if the next line starts a new statement (no open string or bracket)."""
    text = "\n".join(python) + "\n"
    if text.rstrip("\n").endswith("\\"):
        return False
    try:
        list(tokenize.generate_tokens(io.StringIO(text).readline))
    except tokenize.TokenError:
        return False
    except SyntaxError:
        return True
    return True


def split_magics(source: str) -> tuple[str, list[str]]:
    """The cell as Python (magic lines become ``pass``) and the magic lines."""
    if source.lstrip().startswith("%%"):
        return "", [source.strip().split("\n")[0]]
    try:
        ast.parse(source)
        return source, []
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        pass
    python: list[str] = []
    magics: list[str] = []
    for line in source.split("\n"):
        if _MAGIC_RE.match(line) and _complete(python):
            magics.append(line.strip())
            python.append(line[: len(line) - len(line.lstrip())] + "pass")
        else:
            python.append(line)
    return "\n".join(python), magics


def import_aliases(trees: Sequence[ast.Module]) -> dict[str, str]:
    """Local name to the dotted name it was imported as, across all cells."""
    names: dict[str, str] = {}
    for node in (n for tree in trees for n in ast.walk(tree)):
        if isinstance(node, ast.Import):
            for item in node.names:
                top = item.name.split(".")[0]
                names[item.asname or top] = item.name if item.asname else top
        elif isinstance(node, ast.ImportFrom) and node.module:
            for item in node.names:
                names[item.asname or item.name] = f"{node.module}.{item.name}"
    return names


def dotted_name(node: ast.AST, names: dict[str, str]) -> str:
    """``a.b.c`` with imports resolved. Calls inside the chain are skipped over."""
    parts: list[str] = []
    while isinstance(node, (ast.Attribute, ast.Call)):
        if isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        else:
            node = node.func
    if isinstance(node, ast.Name):
        parts.append(names.get(node.id, node.id))
    elif parts:
        # An attribute of something unnamed, such as ``models[0].eval``, is not a builtin.
        parts.append("?")
    return ".".join(reversed(parts))


def string_value(node: ast.AST | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _skip(text: str, index: int) -> int:
    while index < len(text) and text[index] in " \t\r\n,:":
        index += 1
    return index


def _cell_spans(text: str) -> list[tuple[int, int]]:
    """Start and end of every cell in *text*, which is already known to be valid."""
    decoder = json.JSONDecoder()
    spans: list[tuple[int, int]] = []
    index = _skip(text, text.index("{") + 1)
    while text[index] != "}":
        key, index = decoder.raw_decode(text, index)
        index = _skip(text, index)
        if key != "cells":
            index = _skip(text, decoder.raw_decode(text, index)[1])
            continue
        spans, index = [], _skip(text, index + 1)
        while text[index] != "]":
            end = decoder.raw_decode(text, index)[1]
            spans.append((index, end))
            index = _skip(text, end)
        index = _skip(text, index + 1)
    return spans


@dataclass(frozen=True)
class _Style:
    """How the original file lays out a cell."""

    unit: str | None
    base: str
    newline: str
    ensure_ascii: bool
    comma: str
    colon: str

    def render(self, cell: dict[str, Any]) -> str:
        separators = (",", self.colon) if self.unit else (self.comma, self.colon)
        text = json.dumps(
            cell, indent=self.unit, ensure_ascii=self.ensure_ascii, separators=separators
        )
        return text.replace("\n", self.newline + self.base)

    @property
    def between(self) -> str:
        return f",{self.newline}{self.base}" if self.unit else self.comma


def _style(text: str, first_cell: int) -> _Style:
    line_start = text.rfind("\n", 0, first_cell) + 1
    prefix = text[line_start:first_cell]
    indent = re.search(r"\{\r?\n([ \t]+)", text)
    multiline = indent is not None and line_start > 0 and not prefix.strip()
    return _Style(
        unit=indent.group(1) if indent and multiline else None,
        base=prefix if multiline else "",
        newline="\r\n" if "\r\n" in text else "\n",
        ensure_ascii=text.isascii() and "\\u" in text,
        comma=", " if '", "' in text or "}, {" in text else ",",
        colon=": " if re.search(r'"cells"\s*: ', text) else ":",
    )


def _protected(cells: Sequence[dict[str, Any]]) -> set[int]:
    """The badge cell and the title cell."""
    found: set[int] = set()
    if cells and _BADGE_MARK in "".join(cells[0]["source"]):
        found.add(0)
    for index, cell in enumerate(cells):
        lines = "".join(cell["source"]).split("\n")
        if cell["cell_type"] == "markdown" and any(level == 1 for _, level in _headings(lines)):
            found.add(index)
            break
    return found


def _check_cell_targets(cells: Sequence[dict[str, Any]], edits: Sequence[CellEdit]) -> None:
    protected = _protected(cells)
    seen: set[int] = set()
    for edit in edits:
        if edit.index >= len(cells):
            raise LessonStoppedError(f"cell {edit.index} does not exist")
        if edit.index in seen:
            raise LessonStoppedError(f"cell {edit.index} is targeted more than once")
        if edit.action == "replace" and edit.index in protected:
            _check_title_kept(cells[edit.index], edit)
        seen.add(edit.index)


def _check_title_kept(old: dict[str, Any], edit: CellEdit) -> None:
    """The text under the title may be corrected. The badge and the title stay."""
    lines = "".join(old["source"]).split("\n")
    title = next((lines[index].strip() for index, level in _headings(lines) if level == 1), None)
    new = edit.cells[0]
    is_kept = new.kind == "markdown" and new.source.lstrip().split("\n")[0].strip() == title
    if title is None or not is_kept or _BADGE_MARK in "".join(lines):
        raise LessonStoppedError(f"cell {edit.index} holds the badge or title")


def _new_ids(cells: Sequence[dict[str, Any]]) -> Any:
    used = {c.get("id") for c in cells}
    number = len(cells)
    while True:
        if f"cell-{number:02d}" not in used:
            yield f"cell-{number:02d}"
        number += 1


def _rendered(edit: CellEdit, old: dict[str, Any], ids: Any, style: _Style) -> list[str]:
    has_ids = "id" in old
    out: list[str] = []
    for position, cell in enumerate(edit.cells):
        keep = edit.action == "replace" and position == 0
        cell_id = (old["id"] if keep else next(ids)) if has_ids else None
        metadata = old.get("metadata", {}) if keep and old["cell_type"] == cell.kind else {}
        data = _cell_dict(cell, cell_id, metadata)
        if data.keys() == old.keys():
            data = {key: data[key] for key in old}
        out.append(style.render(data))
    return out


def apply_cell_edits(original: str, edits: Sequence[CellEdit]) -> str:
    """Apply *edits*, addressed by original cell index. Other bytes are unchanged."""
    if not edits:
        return original
    cells = _load(original)
    _check_cell_targets(cells, edits)
    spans = _cell_spans(original)
    style = _style(original, spans[0][0])
    ids = _new_ids(cells)
    text = original
    # Last first, so earlier offsets stay true.
    for edit in sorted(edits, key=lambda e: e.index, reverse=True):
        start, end = spans[edit.index]
        new = _rendered(edit, cells[edit.index], ids, style)
        if edit.action == "replace":
            text = text[:start] + style.between.join(new) + text[end:]
        else:
            text = text[:end] + "".join(style.between + n for n in new) + text[end:]
    return text


def _scan_markdown(lines: Sequence[str]) -> tuple[list[tuple[int, int]], bool]:
    """``(line index, level)`` of every heading, and whether a code fence is left open."""
    found: list[tuple[int, int]] = []
    fence = ""
    start = 0
    if lines and lines[0].rstrip() == "---":
        start = next((i + 1 for i in range(1, len(lines)) if lines[i].rstrip() == "---"), 0)
    for index in range(start, len(lines)):
        line = lines[index].rstrip("\r\n")
        match = _FENCE_RE.match(line)
        if fence:
            closes = match and match.group(1).startswith(fence) and not match.group(2).strip()
            fence = "" if closes else fence
        elif match and not (match.group(1)[0] == "`" and "`" in match.group(2)):
            fence = match.group(1)
        elif heading := _HEADING_RE.match(line):
            found.append((index, len(heading.group(1))))
    return found, bool(fence)


def _headings(lines: Sequence[str]) -> list[tuple[int, int]]:
    return _scan_markdown(lines)[0]


def markdown_headings(content: str) -> tuple[tuple[int, str], ...]:
    """``(level, heading line)`` for every heading outside code fences."""
    lines = content.split("\n")
    return tuple((level, lines[i].rstrip()) for i, level in _headings(lines))


def has_open_fence(content: str) -> bool:
    return _scan_markdown(content.split("\n"))[1]


def _section(
    lines: Sequence[str], headings: Sequence[tuple[int, int]], wanted: str
) -> tuple[int, int, int]:
    """``(start, end, level)`` of the one section whose heading line is *wanted*."""
    matches = [(i, level) for i, level in headings if lines[i].rstrip() == wanted.rstrip()]
    if not matches:
        raise LessonStoppedError(f"no section is headed {wanted!r}")
    if len(matches) > 1:
        raise LessonStoppedError(f"the heading {wanted!r} appears more than once")
    start, level = matches[0]
    end = next((i for i, other in headings if i > start and other <= level), len(lines))
    return start, end, level


def _section_targets(
    lines: Sequence[str], edits: Sequence[SectionEdit]
) -> list[tuple[int, int, SectionEdit]]:
    headings = _headings(lines)
    title = next((i for i, level in headings if level == 1), None)
    targets: list[tuple[int, int, SectionEdit]] = []
    for edit in edits:
        start, end, _ = _section(lines, headings, edit.heading)
        protected = start == title or _BADGE_MARK in "".join(lines[start:end])
        if edit.action == "replace" and protected:
            raise LessonStoppedError("the title and badge cannot be replaced")
        if has_open_fence(edit.markdown) or not edit.markdown.strip():
            raise LessonStoppedError(f"the new text for {edit.heading!r} is empty or unclosed")
        targets.append((start, end, edit))
    targets.sort(key=lambda t: t[0])
    if any(later[0] < earlier[1] for earlier, later in zip(targets, targets[1:])):
        raise LessonStoppedError("section edits overlap or repeat")
    return targets


def _edited_section(old: list[str], edit: SectionEdit, newline: str, at_end: bool) -> str:
    keep = len(old)
    while keep > 1 and not old[keep - 1].strip():
        keep -= 1
    body, tail = "".join(old[:keep]), "".join(old[keep:])
    new = newline.join(edit.markdown.strip("\r\n").splitlines())
    ended = body.endswith("\n")
    if edit.action == "replace":
        return new + (newline if ended else "") + tail
    if not ended:
        return body + newline + newline + new
    gap = newline if not tail and not at_end else ""
    return body + newline + new + newline + gap + tail


def apply_section_edits(original: str, edits: Sequence[SectionEdit]) -> str:
    """Apply *edits* to Markdown sections, addressed by exact heading line."""
    if not edits:
        return original
    # Split on "\n" only, so no other character is treated as a line end.
    lines = re.findall(r"[^\n]*\n|[^\n]+\Z", original)
    newline = "\r\n" if "\r\n" in original else "\n"
    for start, end, edit in reversed(_section_targets(lines, edits)):
        new = _edited_section(lines[start:end], edit, newline, end == len(lines))
        lines[start:end] = [new]
    return "".join(lines)

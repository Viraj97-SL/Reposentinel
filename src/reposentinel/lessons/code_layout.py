"""Put back line breaks that an edit removed from code it did not change (SPEC-005, FR-9).

The model answers with whole cells, and sometimes writes a list of many lines as one line.
"""

from __future__ import annotations

import ast
import io
import tokenize
from collections.abc import Iterator
from dataclasses import dataclass

from reposentinel.lessons.notebook_edit import split_magics


@dataclass(frozen=True)
class _Statement:
    """A statement that has its lines to itself."""

    start: int
    end: int
    # Equal for two statements that differ only in layout.
    meaning: tuple[int, str, tuple[str, ...]]


def keep_layout(old: str, new: str) -> str:
    """*new*, but a statement also found in *old* does not take fewer lines than there."""
    lines, old_lines = new.split("\n"), old.split("\n")
    known: dict[tuple[int, str, tuple[str, ...]], _Statement] = {}
    for statement in _statements(old):
        # Written twice, the shorter form counts: the model may have copied that one.
        same = known.get(statement.meaning, statement)
        known[statement.meaning] = min(same, statement, key=lambda s: s.end - s.start)
    done = len(lines)
    # Last first, so earlier line numbers stay true.
    for statement in sorted(_statements(new), key=lambda s: (-s.end, s.start)):
        before = known.get(statement.meaning)
        if before is None or statement.end > done:
            continue
        if before.end - before.start > statement.end - statement.start:
            lines[statement.start : statement.end] = old_lines[before.start : before.end]
            done = statement.start
    result = "\n".join(lines)
    return result if _meaning(result) == _meaning(new) else new


def _meaning(source: str) -> str | None:
    try:
        return ast.dump(ast.parse(split_magics(source)[0]))
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None


def _statements(source: str) -> list[_Statement]:
    """Nothing if the code cannot be read: it is then left as it is."""
    # Python also ends a line at "\r", which would shift the numbers.
    if "\r" in source:
        return []
    try:
        return list(_found(source, split_magics(source)[0]))
    except (SyntaxError, ValueError, RecursionError, MemoryError, tokenize.TokenError):
        return []


def _found(source: str, python: str) -> Iterator[_Statement]:
    tree, comments = ast.parse(python), _comments(python)
    raw, lines = source.split("\n"), python.split("\n")
    for node in ast.walk(tree):
        if not isinstance(node, ast.stmt) or node.end_lineno is None:
            continue
        decorators = getattr(node, "decorator_list", [])
        start = min([node.lineno, *(d.lineno for d in decorators)]) - 1
        end = node.end_lineno
        rest = lines[end - 1].encode()[node.end_col_offset :].strip()
        shares_a_line = lines[start][: node.col_offset].strip() or rest and rest[:1] != b"#"
        # An "elif" is the same node as an "if", but cannot take its place.
        is_elif = lines[start].lstrip().startswith("elif") and isinstance(node, ast.If)
        # A magic line was replaced before parsing, so its meaning is not known.
        if shares_a_line or is_elif or raw[start:end] != lines[start:end]:
            continue
        said = tuple(text for line, text in comments if start < line <= end)
        yield _Statement(start, end, (node.col_offset, ast.dump(node), said))


def _comments(python: str) -> list[tuple[int, str]]:
    tokens = tokenize.generate_tokens(io.StringIO(python).readline)
    return [(token.start[0], token.string) for token in tokens if token.type == tokenize.COMMENT]

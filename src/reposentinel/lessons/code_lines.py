"""Find a quoted line in the code of a lesson, ignoring comments and docstrings (AC-20)."""

from __future__ import annotations

import io
import re
import tokenize
from collections.abc import Iterator

from reposentinel.curriculum.models import LessonFormat
from reposentinel.lessons.models import Cell, LessonDraft
from reposentinel.lessons.notebook_edit import read_cells
from reposentinel.lessons.reader_safety import code_fences
from reposentinel.utils.untrusted import clean_text

# A shorter quote, such as "x", is somewhere in every lesson. It must be a whole line.
_MIN_PART = 8
_EXERCISES_RE = re.compile(r"(?mi)^#+ .*\bexercises?\b")
_ASKS_RE = re.compile(r"(?i)\b(implement|write|build|create|define|extend|add|complete)\b")
# `snake_case`, `CamelCase` or `either(args)` in backticks. Plain words may be anything.
_NAME_RE = re.compile(r"`([a-z]\w*_\w+|[A-Z][a-z]+[A-Z]\w*)(?:\([^`\n]*\))?`")
_LAYOUT = (tokenize.NEWLINE, tokenize.NL, tokenize.INDENT, tokenize.DEDENT, tokenize.COMMENT)


class LessonCode:
    """The code that a lesson runs or shows, as the reviewer sees it."""

    def __init__(self, draft: LessonDraft) -> None:
        if draft.format is LessonFormat.NOTEBOOK:
            blocks = [cell.source for cell in read_cells(draft.content) if cell.kind == "code"]
        else:
            blocks = [code for _, code in code_fences(draft.content)]
        lines = [line for block in blocks for line in _code_only(clean_text(block)).splitlines()]
        squeezed = [_squeeze(line) for line in lines]
        self._lines = {line for line in squeezed if line}
        self._text = "".join(squeezed)

    def __bool__(self) -> bool:
        return bool(self._lines)

    def has(self, quote: str) -> bool:
        """True if *quote* is code of the lesson. Spacing and comments may differ."""
        wanted = _squeeze(_code_only(clean_text(quote)))
        return wanted in self._lines or (len(wanted) >= _MIN_PART and wanted in self._text)


def find_lines(source: str, quote: str) -> tuple[int, ...]:
    """The lines of *source*, from 1, at which *quote* starts, by the rules of ``LessonCode``."""
    wanted = _squeeze(_code_only(clean_text(quote)))
    lines = [_squeeze(clean_text(line)) for line in _code_only(source).split("\n")]
    if not wanted:
        return ()
    if wanted in lines:
        return tuple(number for number, line in enumerate(lines, 1) if line == wanted)
    text = "".join(lines)
    if len(wanted) < _MIN_PART or wanted not in text:
        return ()
    left = text.index(wanted)
    for number, line in enumerate(lines, 1):
        if left < len(line):
            return (number,)
        left -= len(line)
    return ()


def _squeeze(code: str) -> str:
    return "".join(code.split())


def _code_only(code: str) -> str:
    """*code* without comments, docstrings and other strings that stand alone."""
    lines = code.splitlines(keepends=True)
    for (top, left), (bottom, right) in reversed(list(_words(code))):
        rest = lines[bottom - 1][right:]
        # Empty lines take the place of a docstring, so that line numbers stay right.
        lines[top - 1 : bottom] = [lines[top - 1][:left], *["\n"] * (bottom - top), rest]
    return "".join(lines)


def _words(code: str) -> Iterator[tuple[tuple[int, int], tuple[int, int]]]:
    """Start and end of everything in *code* that does nothing when it runs."""
    is_line_start = True
    waiting: tokenize.TokenInfo | None = None
    try:
        for token in tokenize.generate_tokens(io.StringIO(code).readline):
            if token.type in (tokenize.NEWLINE, tokenize.ENDMARKER) and waiting:
                yield waiting.start, waiting.end
            if token.type == tokenize.COMMENT:
                yield token.start, token.end
                continue
            waiting = token if is_line_start and token.type == tokenize.STRING else None
            is_line_start = token.type in _LAYOUT
    except (tokenize.TokenError, SyntaxError, UnicodeDecodeError):
        # Part of a statement, or a shell example: what was found so far still counts. The last
        # error comes from Python 3.12 itself, for a stray character after a carriage return.
        return


def already_reviewed(before: str, after: str) -> str | None:
    """*before*, the version that passed, or None if the repair needs a full review.

    A repair may drop the assert that failed and keep the claim, which would not look new.
    """
    return before if _asserts(before) <= _asserts(after) else None


def _asserts(content: str) -> set[str]:
    code = (_code_only(cell.source) for cell in read_cells(content) if cell.kind == "code")
    lines = (_squeeze(line) for block in code for line in block.splitlines())
    return {line for line in lines if line.startswith("assert")}


def missing_exercise_names(content: str, original: str | None = None) -> tuple[str, ...]:
    """Names that a notebook's exercises ask for and that its code does not have.

    Exercises without any code are left to the reader. What *original* already lacked is old.
    """
    known = missing_exercise_names(original) if original else ()
    cells = read_cells(content)
    start = next((n for n, cell in enumerate(cells) if _is_exercises(cell)), len(cells))
    if not any(cell.kind == "code" for cell in cells[start:]):
        return ()
    lines = [ln for c in cells[start:] if c.kind == "markdown" for ln in c.source.splitlines()]
    asked = [line for line in lines if _ASKS_RE.search(line)]
    names = dict.fromkeys(name for line in asked for name in _NAME_RE.findall(line))
    blocks = [cell.source for cell in cells if cell.kind == "code"]
    blocks += [b for c in cells if c.kind == "markdown" for _, b in code_fences(c.source)]
    code = "\n".join(map(_code_only, blocks))
    missing = (name for name in names if not re.search(rf"\b{name}\b", code))
    return tuple(name for name in missing if name not in known)


def _is_exercises(cell: Cell) -> bool:
    return cell.kind == "markdown" and _EXERCISES_RE.search(cell.source) is not None

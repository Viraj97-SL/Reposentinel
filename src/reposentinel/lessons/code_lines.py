"""Find a quoted line in the code of a lesson, ignoring comments and docstrings (AC-20)."""

from __future__ import annotations

import io
import tokenize
from collections.abc import Iterator

from reposentinel.curriculum.models import LessonFormat
from reposentinel.lessons.models import LessonDraft
from reposentinel.lessons.notebook_edit import read_cells
from reposentinel.lessons.reader_safety import code_fences
from reposentinel.utils.untrusted import clean_text

# A shorter quote, such as "x", is somewhere in every lesson. It must be a whole line.
_MIN_PART = 8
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


def _squeeze(code: str) -> str:
    return "".join(code.split())


def _code_only(code: str) -> str:
    """*code* without comments, docstrings and other strings that stand alone."""
    lines = code.splitlines(keepends=True)
    for (top, left), (bottom, right) in reversed(list(_words(code))):
        rest = lines[bottom - 1][right:]
        lines[top - 1 : bottom] = [lines[top - 1][:left] + rest]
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
    except (tokenize.TokenError, SyntaxError):
        # Part of a statement, or a shell example: what was found so far still counts.
        return

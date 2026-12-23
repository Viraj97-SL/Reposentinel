"""Rules for code that readers will run on their own machines.

Not a sandbox: determined code can get past them, so a person still reads the diff.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator, Sequence

from markdown_it import MarkdownIt

from reposentinel.lessons.models import Cell
from reposentinel.lessons.notebook_edit import dotted_name, string_value
from reposentinel.utils.untrusted import clean_text

_RISKY = re.compile(
    r"shutil\.rmtree|(?:pathlib\.)?Path\.home|.*\.expanduser|(?:socket|ctypes|runpy)(?:\..*)?"
)
_RISKY_MODULES = {"socket", "ctypes", "runpy"}
_GUARDED_MODULES = {"os", "sys", "builtins", "__builtins__", "importlib", "subprocess", "shutil"}
_PRIVATE_PATH = re.compile(r"(?i)~/|\.ssh\b|\.aws\b|\.netrc|\.kube\b|/etc/(?:passwd|shadow)")
_RISKY_TEXT = re.compile(
    r"\bos\.(?:system|popen|exec\w*)|\bsubprocess\b|\beval\s*\(|\bexec\s*\(|__import__"
    r"|\brmtree\b|\bctypes\b|\bsocket\b"
)
_RISKY_SHELL = re.compile(
    r"\|\s*(?:sudo\s+)?(?:ba|z|da)?sh\b|\|\s*(?:sudo\s+)?python\d?\b"
    r"|\brm\s+-\w*[rf]|\bbase64\s+(?:-d|--decode)|(?:ba)?sh\s+-c\b|(?:ba)?sh\s+<\("
)
_PARSER = MarkdownIt("commonmark")
# Asks for emoji style, and is common in ordinary text.
_EMOJI_STYLE = "\ufe0f"


def risky_uses(tree: ast.Module, names: dict[str, str]) -> Iterator[tuple[str, str]]:
    """File deletion, private files, raw sockets, native calls and hidden attribute names."""
    for node in ast.walk(tree):
        used = ""
        if isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Load):
            used = dotted_name(node, names)
        elif isinstance(node, ast.Import):
            tops = {item.name.split(".")[0] for item in node.names}
            used = next(iter(sorted(tops & _RISKY_MODULES)), "")
        elif isinstance(node, ast.ImportFrom) and node.module in _RISKY_MODULES:
            used = node.module or ""
        elif isinstance(node, ast.Call) and dotted_name(node.func, names) == "getattr":
            hidden = len(node.args) > 1 and string_value(node.args[1]) is None
            if hidden and dotted_name(node.args[0], names).split(".")[0] in _GUARDED_MODULES:
                yield "dangerous-call", "getattr with a computed name on a system module"
        if used and _RISKY.fullmatch(used):
            yield "dangerous-call", f"{used} is not allowed"
        if _PRIVATE_PATH.search(string_value(node) or ""):
            yield "private-file", "code may not name files in a reader's home folder"


def code_fences(content: str) -> list[tuple[str, str]]:
    """``(language, code)`` of every code block, as a Markdown renderer finds them.

    A pattern would miss blocks in quotes and lists, longer fences and odd spellings.
    """
    return [
        ((token.info.strip().lower().split() or [""])[0].strip("{}."), token.content)
        for token in _PARSER.parse(content)
        if token.type in ("fence", "code_block")
    ]


def python_blocks(content: str) -> list[Cell]:
    """Code blocks marked as Python, or not marked at all."""
    return [
        Cell(kind="code", source=code)
        for language, code in code_fences(content)
        if not language or _is_python(language)
    ]


def risky_fences(content: str) -> Iterator[tuple[str, str]]:
    """Dangerous shell commands, and risky Python that does not parse, on a Markdown page."""
    for language, code in code_fences(content):
        if _is_python(language) and not _parses(code) and (found := _RISKY_TEXT.search(code)):
            yield "dangerous-call", f"{found.group()!r} in code that does not parse"
        if not _is_python(language) and (found := _RISKY_SHELL.search(code)):
            yield "shell", f"the command {found.group()!r} is not allowed"


def hidden_text(cells: Sequence[Cell]) -> Iterator[tuple[int, str, str]]:
    """Characters that make code or text look different from what it is."""
    for index, cell in enumerate(cells):
        text = cell.source.replace(_EMOJI_STYLE, "").replace("\r", "")
        if clean_text(text) != text:
            yield index, "hidden-text", "remove invisible or direction-changing characters"


def _is_python(language: str) -> bool:
    return language.startswith(("py", "ipy"))


def _parses(code: str) -> bool:
    try:
        ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    return True

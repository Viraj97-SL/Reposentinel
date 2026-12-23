"""Rules for code that readers will run on their own machines.

Not a sandbox: determined code can get past them, so a person still reads the diff.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator

from reposentinel.lessons.notebook_edit import dotted_name, string_value

_RISKY = re.compile(
    r"shutil\.rmtree|(?:pathlib\.)?Path\.home|.*\.expanduser|(?:socket|ctypes|runpy)(?:\..*)?"
)
_RISKY_MODULES = {"socket", "ctypes", "runpy"}
_GUARDED_MODULES = {"os", "sys", "builtins", "importlib", "subprocess", "shutil"}
_PRIVATE_PATH = re.compile(r"(?i)~/|\.ssh\b|\.aws\b|\.netrc|\.kube\b|/etc/(?:passwd|shadow)")
_RISKY_TEXT = re.compile(
    r"\bos\.(?:system|popen|exec\w*)|\bsubprocess\b|\beval\s*\(|\bexec\s*\(|__import__"
    r"|\brmtree\b|\bctypes\b|\bsocket\b"
)
_RISKY_SHELL = re.compile(
    r"\|\s*(?:sudo\s+)?(?:ba|z|da)?sh\b|\|\s*(?:sudo\s+)?python\d?\b"
    r"|\brm\s+-\w*[rf]|\bbase64\s+(?:-d|--decode)|(?:ba)?sh\s+-c\b|(?:ba)?sh\s+<\("
)
_FENCE_RE = re.compile(r"(?ms)^ {0,3}(```+|~~~+)([^\n]*)\n(.*?)^ {0,3}\1")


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


def risky_fences(content: str) -> Iterator[tuple[str, str]]:
    """Dangerous shell commands, and risky Python that does not parse, on a Markdown page."""
    for _, info, code in _FENCE_RE.findall(content):
        language = info.strip().lower()
        if language.startswith(("python", "py")):
            try:
                ast.parse(code)
            except (SyntaxError, ValueError, RecursionError, MemoryError):
                if found := _RISKY_TEXT.search(code):
                    yield "dangerous-call", f"{found.group()!r} in code that does not parse"
        elif found := _RISKY_SHELL.search(code):
            yield "shell", f"the command {found.group()!r} is not allowed"

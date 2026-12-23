"""Plain-code checks on a finished lesson (SPEC-001 section 8; FR-7, FR-10, NFR-2).

These rules catch mistakes and obvious abuse. They are not a sandbox: notebooks only
ever run in an isolated environment without secrets (ADR-0002).
"""

from __future__ import annotations

import ast
import ipaddress
import json
import re
from collections.abc import Iterator, Sequence
from itertools import chain
from urllib.parse import urlsplit

from reposentinel.lessons.models import Cell, ContractViolation, LessonStoppedError
from reposentinel.lessons.notebook_edit import (
    dotted_name,
    has_open_fence,
    import_aliases,
    markdown_headings,
    read_cells,
    split_magics,
    string_value,
)
from reposentinel.lessons.packages import unknown_packages
from reposentinel.lessons.reader_safety import hidden_text, python_blocks, risky_fences, risky_uses

_MIN_CODE_LINES = 130
_MIN_DESCRIPTION_WORDS = 30
_MIN_EXPLANATION_WORDS = 8
_PIP_RE = re.compile(r"^\s*[!%]pip\s+install\s+(.*?)\s*(?:\s#.*)?$")
_PIP_FLAGS = {"-q", "-U", "--quiet", "--upgrade"}
_VERSION = r"(?:==|>=|<=|~=|!=|<|>)[\w.*]+"
_PACKAGE_RE = re.compile(rf"^[A-Za-z0-9][\w.-]*(?:\[[\w,-]+\])?(?:{_VERSION}(?:,{_VERSION})*)?$")
_KEY_RE = re.compile(
    r"sk-[A-Za-z0-9_-]{20,}|AIza[0-9A-Za-z_-]{30,}|gh[pousr]_[A-Za-z0-9]{30,}"
    r"|github_pat_\w{40,}|hf_[A-Za-z]{30,}|AKIA[0-9A-Z]{16}|xox[baprs]-[\w-]{20,}"
    r"|tvly-[A-Za-z0-9_-]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----"
)
_SECRET_NAME_RE = re.compile(
    r"(?i)(?:api_?key|secret(?:_key)?|passw(?:or)?d|(?:access|auth)_token)$"
)
_PLACEHOLDER_RE = re.compile(
    r"(?i)your|xxx|\.\.\.|<|placeholder|dummy|fake|test|example|change|here"
)
_BANNED = re.compile(
    r"os\.(?:system|popen|exec\w*|spawn\w*|posix_spawn\w*)|subprocess(?:\..*)?|pty\.spawn"
    r"|(?:(?:__)?builtins(?:__)?\.)?(?:eval|exec|compile|__import__)|get_ipython|importlib\.import_module"
    r"|asyncio\.create_subprocess_\w+"
)
_NETWORK = {"urllib", "requests", "httpx", "aiohttp", "urllib3", "socket", "http"}
_SDKS = tuple(
    "openai anthropic cohere mistralai litellm groq google.genai google.generativeai "
    "langchain_openai langchain_anthropic langchain_google_genai".split()
)
_SDK_METHODS = re.compile(
    r"(?:messages|completions|responses|embeddings)\.(?:create|parse|stream)$|generate_content$"
)
_MOCK_RE = re.compile(r"(?i)mock|fake|stub|simulat")

Found = Iterator[tuple[str, str]]


def _words(text: str) -> int:
    """Words of prose: headings, quotes, lists, tables, code and HTML do not count."""
    prose = re.sub(r"```[\s\S]*?```|<[^>]+>", " ", text)
    kept = [ln for ln in prose.split("\n") if not re.match(r"\s*(?:[#>|*+-]|\d+\.)\s", ln)]
    return len(" ".join(kept).split())


def _safe_pip(line: str) -> bool:
    match = _PIP_RE.match(line)
    if not match:
        return False
    args = [a.strip("\"'") for a in match.group(1).split()]
    packages = [a for a in args if a not in _PIP_FLAGS]
    return bool(packages) and all(_PACKAGE_RE.match(a) for a in packages)


def _banned_uses(tree: ast.Module, names: dict[str, str]) -> Found:
    for node in ast.walk(tree):
        used = ""
        if isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Load):
            used = dotted_name(node, names)
        elif isinstance(node, ast.Import):
            used = next((a.name for a in node.names if a.name.startswith("subprocess")), "")
        elif isinstance(node, ast.ImportFrom) and node.module == "subprocess":
            used = "subprocess"
        elif isinstance(node, ast.ImportFrom) and node.module == "os":
            used = "os.system" if any(a.name == "*" for a in node.names) else ""
        elif isinstance(node, ast.Call) and dotted_name(node.func, names) == "getattr":
            if len(node.args) > 1:
                used = f"{dotted_name(node.args[0], names)}.{string_value(node.args[1])}"
        if used and _BANNED.fullmatch(used):
            yield "dangerous-call", f"{used} is not allowed"


def _env_access(node: ast.AST, names: dict[str, str]) -> tuple[ast.AST, ast.AST] | None:
    """``(the os.environ or os.getenv node, the key)`` when *node* looks one key up."""
    if isinstance(node, ast.Call) and node.args:
        func = node.func
        if dotted_name(func, names) == "os.getenv":
            return func, node.args[0]
        if isinstance(func, ast.Attribute) and func.attr in ("get", "setdefault"):
            return func.value, node.args[0]
    if isinstance(node, ast.Subscript):
        # Writing a variable reads nothing, so any key may be set.
        read = isinstance(node.ctx, ast.Load)
        return node.value, node.slice if read else ast.Constant("_API_KEY")
    if isinstance(node, ast.Compare) and isinstance(node.ops[0], (ast.In, ast.NotIn)):
        return node.comparators[0], node.left
    return None


def _env_reads(tree: ast.Module, names: dict[str, str]) -> Found:
    allowed: set[int] = set()
    for node in ast.walk(tree):
        access = _env_access(node, names)
        if access and (string_value(access[1]) or "").endswith("_API_KEY"):
            allowed.add(id(access[0]))
    for node in ast.walk(tree):
        if isinstance(node, (ast.Name, ast.Attribute)) and id(node) not in allowed:
            if dotted_name(node, names) in ("os.environ", "os.getenv", "os.environb"):
                yield "environment", "only *_API_KEY environment variables may be read"


def _secrets(tree: ast.Module) -> Found:
    pairs: list[tuple[str, ast.AST]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            pairs += [(dotted_name(t, {}), node.value) for t in node.targets]
        elif isinstance(node, ast.keyword) and node.arg:
            pairs.append((node.arg, node.value))
    for name, value in pairs:
        text = string_value(value) or ""
        opaque = len(text) >= 12 and " " not in text and re.search(r"\d", text)
        if _SECRET_NAME_RE.search(name) and opaque and not _PLACEHOLDER_RE.search(text):
            yield "secret", f"{name} is set to a hard-coded value"


def _is_raw_ip(value: str) -> bool:
    try:
        host = urlsplit(value).hostname if "://" in value else value
    except ValueError:
        return False
    if not host:
        return False
    if "://" in value and re.fullmatch(r"\d+|0x[0-9a-fA-F]+", host):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return not (address.is_loopback or address.is_unspecified)


def _raw_ips(tree: ast.Module, names: dict[str, str]) -> Found:
    """Addresses in URLs anywhere, and bare addresses passed to a network library."""
    found = [v for n in ast.walk(tree) if "://" in (v := string_value(n) or "")]
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and dotted_name(node.func, names).split(".")[0] in _NETWORK:
            found += [string_value(n) or "" for n in ast.walk(node)]
    for address in found:
        if _is_raw_ip(address):
            yield "raw-ip", f"a request to the raw address {address[:60]!r} is not allowed"


def _remote_pickle(tree: ast.Module, names: dict[str, str]) -> Found:
    """Unpickling in a notebook that also fetches from the network runs remote code."""
    loaders = {"pickle.load", "pickle.loads", "pandas.read_pickle", "joblib.load", "dill.loads"}
    fetches = any(target.split(".")[0] in _NETWORK for target in names.values())
    for node in ast.walk(tree):
        if fetches and isinstance(node, ast.Call) and dotted_name(node.func, names) in loaders:
            yield "remote-pickle", "unpickling is not allowed in code that downloads data"


def _parse_cells(cells: Sequence[Cell]) -> tuple[dict[int, ast.Module], list[tuple[int, str, str]]]:
    """Syntax trees by cell index, plus shell and syntax problems."""
    trees: dict[int, ast.Module] = {}
    problems: list[tuple[int, str, str]] = []
    for index, cell in enumerate(cells):
        if cell.kind != "code":
            continue
        python, magics = split_magics(cell.source)
        problems += [
            (index, "shell", f"only 'pip install <packages>' is allowed, not {m[:60]!r}")
            for m in magics
            if not _safe_pip(m)
        ]
        try:
            trees[index] = ast.parse(python)
        except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
            reason = getattr(exc, "msg", type(exc).__name__)
            problems.append((index, "syntax", f"the code does not parse: {reason}"))
    return trees, problems


def _safety(cells: Sequence[Cell]) -> Iterator[ContractViolation]:
    trees, problems = _parse_cells(cells)
    names = import_aliases(list(trees.values()))
    for index, tree in trees.items():
        found = chain(
            _banned_uses(tree, names),
            _env_reads(tree, names),
            _secrets(tree),
            _raw_ips(tree, names),
            _remote_pickle(tree, names),
            risky_uses(tree, names),
        )
        problems += [(index, rule, detail) for rule, detail in found]
    problems += [
        (i, "secret", "a value that looks like a real key is in the text")
        for i, cell in enumerate(cells)
        if _KEY_RE.search(cell.source)
    ]
    problems += hidden_text(cells)
    problems += unknown_packages(cells)
    for index, rule, detail in dict.fromkeys(problems):
        yield ContractViolation(rule=rule, detail=f"cell {index}: {detail}")


def _has_heading(cells: Sequence[Cell], pattern: str) -> bool:
    return any(
        re.search(pattern, heading, re.IGNORECASE)
        for cell in cells
        if cell.kind == "markdown"
        for _, heading in markdown_headings(cell.source)
    )


def _intro_rules(cells: Sequence[Cell]) -> Found:
    first_code = next((i for i, c in enumerate(cells) if c.kind == "code"), len(cells))
    intro = "\n".join(c.source for c in cells[1:first_code])
    if _words(intro) < _MIN_DESCRIPTION_WORDS:
        yield "description", f"describe the lesson in at least {_MIN_DESCRIPTION_WORDS} words"
    if not re.search(r"(?i)prerequisite", intro):
        yield "prerequisites", "state the prerequisites near the top"
    if not re.search(r"(?i)\b(?:time|duration)\b[^\n\d]{0,20}\d", intro):
        yield "time-estimate", "state the estimated time, such as 'Time: 2 hours'"
    if not re.search(r"(?i)objectives|you(?:'|’)?(?:ll| will) (?:learn|build)", intro):
        yield "objectives", "list the learning objectives near the top"


def _body_rules(cells: Sequence[Cell]) -> Found:
    for index, cell in enumerate(cells):
        before = cells[index - 1] if index else None
        explained = before and before.kind == "markdown" and _explains(before.source)
        if cell.kind == "code" and not explained:
            yield "explanation", f"cell {index}: explain the code in a Markdown cell before it"
    lines = sum(1 for c in cells if c.kind == "code" for ln in c.source.split("\n") if ln.strip())
    if lines < _MIN_CODE_LINES:
        yield "code-lines", f"{lines} non-blank lines of code; at least {_MIN_CODE_LINES} needed"
    if not _has_heading(cells, r"\bexercises?\b"):
        yield "exercises", "add an 'Exercises' section"
    linked = any(re.search(r"\]\(|https?://", c.source) for c in cells[1:] if c.kind == "markdown")
    if not _has_heading(cells, r"references|further reading") or not linked:
        yield "references", "add a 'References' section with links"


def _explains(source: str) -> bool:
    text = "\n".join(ln for ln in source.split("\n") if not ln.lstrip().startswith("#"))
    return len(text.split()) >= _MIN_EXPLANATION_WORDS


def _structure_rules(cells: Sequence[Cell], raw: list[dict[str, object]]) -> Found:
    if not cells or cells[0].kind != "markdown" or "colab-badge" not in cells[0].source:
        yield "badge", "the first cell must be the Colab badge"
    if len(cells) < 2 or not any(level == 1 for level, _ in markdown_headings(cells[1].source)):
        yield "title", "the second cell must hold the '# ' title"
    for index, cell in enumerate(raw):
        if cell.get("outputs") or cell.get("execution_count") is not None:
            yield "outputs", f"cell {index}: saved output is not allowed"


def _violations(found: Sequence[tuple[str, str]]) -> list[ContractViolation]:
    return [ContractViolation(rule=rule, detail=detail) for rule, detail in found]


def check_notebook(content: str, is_new: bool) -> tuple[ContractViolation, ...]:
    """Every broken rule. Edited notebooks (``is_new=False``) skip the new-lesson rules."""
    try:
        cells = read_cells(content)
    except LessonStoppedError as exc:
        return (ContractViolation(rule="notebook", detail=str(exc)),)
    found = list(_structure_rules(cells, json.loads(content.removeprefix("\ufeff"))["cells"]))
    if is_new:
        found += [*_intro_rules(cells), *_body_rules(cells)]
    return (*_violations(found), *_safety(cells))


def check_markdown(content: str) -> tuple[ContractViolation, ...]:
    """Rules for a Markdown lesson: shape, closed fences and safe Python examples."""
    headings = markdown_headings(content)
    found: list[tuple[str, str]] = []
    if not any(level == 1 for level, _ in headings):
        found.append(("title", "add a '# ' title"))
    if _words(content) < _MIN_DESCRIPTION_WORDS:
        found.append(("description", f"write at least {_MIN_DESCRIPTION_WORDS} words of prose"))
    if sum(1 for level, _ in headings if level == 2) < 2:
        found.append(("sections", "use at least two '## ' sections"))
    if has_open_fence(content):
        found.append(("fence", "a code fence is never closed"))
    if _KEY_RE.search(content):
        found.append(("secret", "a value that looks like a real key is in the text"))
    found += risky_fences(content)
    page = [Cell(kind="markdown", source=content)]
    found += [(rule, detail) for _, rule, detail in hidden_text(page)]
    cells = python_blocks(content)
    # Fragments need not parse in a page that is only read.
    return (*_violations(found), *(v for v in _safety(cells) if v.rule not in ("syntax", "secret")))


def _is_sdk(dotted: str) -> bool:
    return any(dotted == sdk or dotted.startswith(f"{sdk}.") for sdk in _SDKS)


def _calls_sdk(function: ast.AST, names: dict[str, str]) -> bool:
    for node in ast.walk(function):
        if isinstance(node, ast.Call):
            dotted = dotted_name(node.func, names)
            if _is_sdk(dotted) or _SDK_METHODS.search(dotted):
                return True
    return False


def _reached(trees: Sequence[ast.Module]) -> set[str]:
    """Names called from top-level code, directly or through other functions."""
    functions = (ast.FunctionDef, ast.AsyncFunctionDef)
    bodies: dict[str, list[ast.AST]] = {}
    queue: list[ast.AST] = []
    for node in (n for tree in trees for n in ast.walk(tree)):
        if isinstance(node, functions):
            bodies.setdefault(node.name, []).append(node)
    for statement in (s for tree in trees for s in tree.body):
        if isinstance(statement, ast.ClassDef):
            queue += [s for s in statement.body if not isinstance(s, functions)]
        elif not isinstance(statement, functions):
            queue.append(statement)
    reached: set[str] = set()
    while queue:
        for node in ast.walk(queue.pop()):
            name = (
                dotted_name(node, {}).split(".")[-1]
                if isinstance(node, (ast.Name, ast.Attribute))
                else ""
            )
            if name in bodies and name not in reached:
                reached.add(name)
                queue += bodies[name]
    return reached


def _cell_notes(tree: ast.Module, names: dict[str, str], reached: set[str]) -> Iterator[str]:
    for node in ast.walk(tree):
        text = string_value(node) or ""
        if re.fullmatch(r"\w+_API_KEY", text):
            yield f"needs {text}; code that uses it is skipped without the key"
        elif isinstance(node, ast.Call) and _is_sdk(dotted := dotted_name(node.func, names)):
            yield f"needs an API key: {dotted} calls an external AI service"
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if _MOCK_RE.search(node.name):
                yield f"{node.name} is mocked, so it does not test the real service"
            elif not isinstance(node, ast.ClassDef) and node.name not in reached:
                if _calls_sdk(node, names):
                    yield f"{node.name} calls an AI service but is never called"
        elif isinstance(node, ast.ImportFrom) and node.module == "unittest.mock":
            yield "results are mocked with unittest.mock"


def find_untested(content: str) -> tuple[str, ...]:
    """Code that a passing run does not prove: keyed, mocked or never called (AC-10)."""
    try:
        cells = read_cells(content)
    except LessonStoppedError:
        return ()
    trees, _ = _parse_cells(cells)
    names = import_aliases(list(trees.values()))
    reached = _reached(list(trees.values()))
    notes = (
        f"cell {index}: {note}"
        for index, tree in trees.items()
        for note in _cell_notes(tree, names, reached)
    )
    return tuple(dict.fromkeys(notes))

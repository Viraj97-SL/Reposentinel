"""Break the line that is said to prove a claim, on purpose and by code (SPEC-005, FR-13).

A check that still passes after the break never depended on that line, so it proves nothing.
An assert is not broken itself: turning it round would always fail. What it checks is broken.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from reposentinel.curriculum.models import Frozen
from reposentinel.lessons.code_lines import find_lines
from reposentinel.lessons.models import Cell

MAX_MUTATIONS = 6
_MAX_SHOWN = 120
# How far to follow the values of an assert back to the code that made them.
_MAX_STEPS = 4
_MAGIC_RE = re.compile(r"(?m)^(\s*)[!%].*$")
_Function = ast.FunctionDef | ast.AsyncFunctionDef
_Break = tuple["_Code", ast.AST, ast.AST, str]


class Edit(Frozen):
    """Replace the characters from *start* to *end* of one cell."""

    cell: int
    start: int
    end: int
    new: str


class Mutation(Frozen):
    # More than one if the lesson has the same line more than once.
    edits: tuple[Edit, ...]
    before: str
    after: str


@dataclass(frozen=True)
class _Code:
    """A code cell that parses. Magic lines become ``pass``, so line numbers stay the same."""

    index: int
    source: str
    tree: ast.Module

    def offset(self, line: int, column: int) -> int:
        """The character at a position of ``ast``, which counts columns in bytes."""
        lines = self.source.split("\n")
        text = lines[line - 1].encode()[:column].decode(errors="ignore")
        return sum(len(before) + 1 for before in lines[: line - 1]) + len(text)

    def span(self, first: ast.AST, last: ast.AST) -> tuple[int, int]:
        start = self.offset(getattr(first, "lineno"), getattr(first, "col_offset"))
        end = self.offset(getattr(last, "end_lineno"), getattr(last, "end_col_offset"))
        return start, end

    def text(self, node: ast.AST) -> str:
        start, end = self.span(node, node)
        return self.source[start:end]


def parse_code(source: str) -> ast.Module | None:
    """The cell as Python, or None if it is something else, such as a shell script."""
    try:
        return ast.parse(_MAGIC_RE.sub(r"\1pass", source))
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None


def mutations(cells: Sequence[Cell], quote: str) -> tuple[Mutation, ...]:
    """Ways to break the line *quote*, best first. Each still parses and changes the code."""
    codes = _codes(cells)
    found = [(code, line) for code in codes for line in find_lines(code.source, quote)]
    places = [(code, node) for code, line in found if (node := _smallest(code, line, quote))]
    if not places:
        return ()
    if isinstance(places[0][1], ast.Assert):
        groups = [[one] for one in _behind(codes, *places[0])]
    else:
        # The same line everywhere is broken everywhere, or another copy would hide the break.
        ways = [list(_breaks(code, node)) for code, node in places]
        groups = [list(group) for group in zip(*ways, strict=False)]
    made = [mutation for group in groups if (mutation := _mutation(group))]
    return tuple(dict.fromkeys(made))[:MAX_MUTATIONS]


def is_assert(quote: str) -> bool:
    """True if the broken code is what the line checks, not the line itself."""
    return quote.lstrip().startswith("assert")


def _codes(cells: Sequence[Cell]) -> list[_Code]:
    return [
        _Code(index, cell.source, tree)
        for index, cell in enumerate(cells)
        if cell.kind == "code" and (tree := parse_code(cell.source))
    ]


def _smallest(code: _Code, line: int, quote: str) -> ast.stmt | ast.ExceptHandler | None:
    """The statement at *line*. If there are two on it, the one that has the quoted text."""
    nodes = [
        node
        for node in ast.walk(code.tree)
        if isinstance(node, (ast.stmt, ast.ExceptHandler))
        and node.lineno <= line <= (node.end_lineno or node.lineno)
    ]

    def rank(node: ast.stmt | ast.ExceptHandler) -> tuple[bool, int]:
        lines = (node.end_lineno or node.lineno) - node.lineno
        return not find_lines(code.text(node), quote), lines

    return min(nodes, key=rank, default=None)


def _mutation(group: Sequence[_Break]) -> Mutation | None:
    edits = []
    for code, first, last, new in group:
        start, end = code.span(first, last)
        source = code.source[:start] + new + code.source[end:]
        tree = parse_code(source)
        if tree is None or ast.dump(tree) == ast.dump(code.tree):
            return None
        edits.append(Edit(cell=code.index, start=start, end=end, new=new))
    code, first, last, new = group[0]
    start, end = code.span(first, last)
    before = " ".join(code.source[start:end].split())
    return Mutation(
        edits=tuple(dict.fromkeys(edits)),
        before=before[:_MAX_SHOWN],
        after=" ".join(new.split())[:_MAX_SHOWN],
    )


def _breaks(code: _Code, node: ast.AST) -> Iterator[_Break]:
    """Ways to break one statement, the most telling first."""

    def swap(target: ast.AST, new: str) -> _Break:
        return code, target, target, new

    match node:
        case ast.If(test=test):
            yield swap(test, f"not ({code.text(test)})")
        case ast.While(test=test):
            yield swap(test, "False")
        case ast.For(iter=items):
            yield swap(items, "()")
        case ast.With(items=items) | ast.AsyncWith(items=items):
            yield swap(items[0].context_expr, "__import__('contextlib').nullcontext()")
        case ast.ExceptHandler(type=ast.expr() as caught):
            yield swap(caught, "()")
        case ast.Return(value=ast.expr() as value) | ast.Assign(value=value):
            yield from (swap(value, new) for new in _instead(code, value))
        case ast.AnnAssign(value=ast.expr() as value):
            yield from (swap(value, new) for new in _instead(code, value))
        case ast.Raise() | ast.Delete() | ast.AugAssign() | ast.Expr():
            yield swap(node, "pass")
        case ast.FunctionDef() | ast.AsyncFunctionDef():
            yield from (_empty(code, node, new) for new in _results(node))


def _instead(code: _Code, value: ast.expr) -> Iterator[str]:
    """Other values: the work is left out, a condition is turned round, a limit is moved."""
    match value:
        case ast.Compare() | ast.BoolOp() | ast.UnaryOp(op=ast.Not()):
            yield f"not ({code.text(value)})"
        case ast.Constant(value=bool() as known):
            yield str(not known)
        case ast.Constant(value=int() | float() as number):
            yield repr(number * 2 + 1)
        case ast.BinOp(left=left):
            yield f"({code.text(left)})"
        case ast.ListComp(generators=[ast.comprehension(ifs=[test, *_]), *_]):
            begin = code.span(value, value)[0]
            low, high = (at - begin for at in code.span(test, test))
            text = code.text(value)
            yield f"{text[:low]}not ({text[low:high]}){text[high:]}"
        case ast.Call(args=[first, *_]) if not isinstance(first, ast.Starred):
            yield f"({code.text(first)})"
        case ast.Call(func=ast.Attribute(value=owner)):
            yield f"({code.text(owner)})"
        case ast.List() | ast.Dict() | ast.Set() | ast.Tuple():
            yield f"type({code.text(value)})()"
    yield "None"


def _empty(code: _Code, function: _Function, result: str) -> _Break:
    return code, function.body[0], function.body[-1], f"return {result}"


def _results(function: _Function) -> list[str]:
    """A function that does nothing gives back its first argument, or None."""
    names = [arg.arg for arg in (*function.args.posonlyargs, *function.args.args)]
    return [*[name for name in names if name not in ("self", "cls")][:1], "None"]


def _behind(codes: Sequence[_Code], place: _Code, node: ast.AST) -> Iterator[_Break]:
    """Break what an assert checks: first the lesson's functions behind it, then the values.

    A result that was typed in has nothing behind it, so nothing can be broken.
    """
    limit = (place.index, getattr(node, "lineno"))
    earlier = [
        (code, stmt)
        for code in codes
        for stmt in ast.walk(code.tree)
        if isinstance(stmt, ast.stmt) and (code.index, stmt.lineno) < limit
    ]
    functions: dict[ast.AST, _Code] = {}
    values: dict[ast.AST, _Code] = {}
    names, seen = _loaded(node), set[str]()
    for _ in range(_MAX_STEPS):
        wanted = [name for name in names if name not in seen]
        seen.update(wanted)
        names = []
        for name in wanted:
            for code, stmt in _makers(earlier, name):
                is_function = isinstance(stmt, _Function)
                (functions if is_function else values).setdefault(stmt, code)
                # What a function uses inside is its own matter.
                names += [] if is_function else _loaded(stmt)
    for number in range(2):
        for function, code in functions.items():
            yield from list(_breaks(code, function))[number : number + 1]
    for value, code in values.items():
        if any(isinstance(n, (ast.Call, ast.BinOp, ast.comprehension)) for n in ast.walk(value)):
            yield from _breaks(code, value)


def _loaded(node: ast.AST) -> list[str]:
    """Names that *node* reads, in the order of the text."""
    names = [n for n in ast.walk(node) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)]
    names.sort(key=lambda n: (n.lineno, n.col_offset))
    return list(dict.fromkeys(n.id for n in names))


def _makers(earlier: Sequence[tuple[_Code, ast.stmt]], name: str) -> list[tuple[_Code, ast.stmt]]:
    """The last statement that gave *name* its value."""
    made = [(code, stmt) for code, stmt in earlier if name in _made_by(stmt)]
    return sorted(made, key=lambda pair: (pair[0].index, pair[1].lineno))[-1:]


def _made_by(stmt: ast.stmt) -> set[str]:
    if isinstance(stmt, _Function):
        return {stmt.name}
    if not isinstance(stmt, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
        return set()
    targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
    return {n.id for target in targets for n in ast.walk(target) if isinstance(n, ast.Name)}

"""Find lessons that teach names which no longer work (SPEC-004).

Plain code and a hand-kept rules file. Lesson code is parsed with ``ast`` and is never
imported or run, and no model is asked.
"""

from __future__ import annotations

import ast
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from datetime import date
from typing import NamedTuple

import structlog
from markdown_it import MarkdownIt

from reposentinel.curriculum.models import (
    Curriculum,
    Frozen,
    Operation,
    RepoMap,
    WorkOrder,
)
from reposentinel.curriculum.outdated_rules import (
    Rule,
    RuleKind,
    RulesError,
    Severity,
    load_rules,
    stale_rules,
)
from reposentinel.curriculum.placement import is_approved_path
from reposentinel.lessons.models import LessonStoppedError
from reposentinel.lessons.notebook_edit import (
    dotted_name,
    import_aliases,
    read_cells,
    split_magics,
    string_value,
)

__all__ = [
    "Candidate", "Finding", "Remaining", "Rule", "RuleKind", "RulesError", "ScanResult",
    "Severity", "Skipped", "eligible_paths", "load_rules", "rank", "remaining", "scan",
    "stale_rules", "work_order",
]  # fmt: skip

logger = structlog.get_logger(__name__)

_MAX_OBJECTIVES = 8
_MAX_QUERIES = 6
_MAX_TITLE = 120
_PARSE_ERRORS = (SyntaxError, ValueError, RecursionError, MemoryError)
_PARSER = MarkdownIt("commonmark")

# A model ID only counts in a call to one of these (FR-3), so that routers, price
# tables and simulations that merely name a model are left alone.
_SDK_ROOTS = (
    "openai", "anthropic", "google.genai", "google.generativeai", "litellm",
    "langchain_openai", "langchain_anthropic", "langchain_google_genai",
    "langchain.chat_models", "llama_index.llms",
)  # fmt: skip
# For clients built elsewhere, such as ``client.chat.completions.create``.
_SDK_ENDPOINTS = (
    "chat.completions.create", "chat.completions.parse", "completions.create",
    "responses.create", "responses.parse", "responses.stream", "messages.create",
    "messages.stream", "models.generate_content", "models.generate_content_stream",
    "chats.create",
)  # fmt: skip
_MODEL_PREFIXES = (
    "models/", "openai/", "openai:", "anthropic/", "anthropic:", "gemini/", "google_genai:",
)  # fmt: skip


class Finding(Frozen):
    """One place where a rule matches."""

    rule_id: str
    kind: RuleKind
    severity: Severity
    path: str
    # Notebook cell index from 0; None on a Markdown page.
    cell: int | None
    # Line within the cell, or the line where the page's code block starts.
    line: int
    name: str
    replacement: str
    source: str
    checked: date
    effective: date | None = None

    @property
    def where(self) -> str:
        return f"cell {self.cell}" if self.cell is not None else f"line {self.line}"


class Skipped(Frozen):
    """Something that could not be read, so it was not checked (NFR-2)."""

    path: str
    cell: int | None = None
    line: int = 1
    reason: str

    @property
    def where(self) -> str:
        return f"cell {self.cell}" if self.cell is not None else f"line {self.line}"


class ScanResult(Frozen):
    findings: tuple[Finding, ...] = ()
    skipped: tuple[Skipped, ...] = ()


class Candidate(Frozen):
    path: str
    findings: tuple[Finding, ...]


class Remaining(Frozen):
    """What a rescan of a draft still objects to (FR-7)."""

    still_present: tuple[Finding, ...] = ()
    new: tuple[Finding, ...] = ()
    unreadable: tuple[Skipped, ...] = ()

    @property
    def clean(self) -> bool:
        return not (self.still_present or self.new or self.unreadable)

    @property
    def reason(self) -> str:
        parts = [f"still present in {f.where}: {f.name}" for f in self.still_present]
        parts += [f"new in {f.where}: {f.name}" for f in self.new]
        parts += [f"could not check {s.where}: {s.reason}" for s in self.unreadable]
        return "; ".join(parts)


class _Block(NamedTuple):
    """One notebook cell or one fenced block, parsed."""

    cell: int | None
    line: int
    tree: ast.Module


class _Hit(NamedTuple):
    rule: Rule
    name: str
    line: int


def scan(files: Mapping[str, str | None], rules: Sequence[Rule]) -> ScanResult:
    """Every rule match in the notebooks and Markdown pages of *files* (FR-2)."""
    findings: list[Finding] = []
    skipped: list[Skipped] = []
    for path in sorted(files):
        if not path.endswith((".ipynb", ".md")):
            continue
        blocks, unread = _blocks(path, files[path])
        skipped += unread
        findings += _file_findings(path, blocks, rules)
    for item in skipped:
        logger.warning("outdated_scan_skipped", path=item.path, cell=item.cell, reason=item.reason)
    findings.sort(key=lambda f: (f.path, f.cell or 0, f.line))
    return ScanResult(findings=tuple(findings), skipped=tuple(skipped))


def _blocks(path: str, content: str | None) -> tuple[list[_Block], list[Skipped]]:
    if content is None:
        return [], [Skipped(path=path, reason="the file was not loaded")]
    try:
        sources = list(_sources(path, content))
    except (LessonStoppedError, *_PARSE_ERRORS) as exc:
        return [], [Skipped(path=path, reason=str(exc) or type(exc).__name__)]
    blocks: list[_Block] = []
    skipped: list[Skipped] = []
    for cell, line, source in sources:
        try:
            blocks.append(_Block(cell, line, ast.parse(split_magics(source)[0])))
        except _PARSE_ERRORS as exc:
            reason = f"the code does not parse ({type(exc).__name__})"
            skipped.append(Skipped(path=path, cell=cell, line=line, reason=reason))
    return blocks, skipped


def _sources(path: str, content: str) -> Iterator[tuple[int | None, int, str]]:
    """``(cell, first line, code)``. Prose and saved output are never returned."""
    if path.endswith(".ipynb"):
        for index, cell in enumerate(read_cells(content)):
            if cell.kind == "code":
                yield index, 1, cell.source
        return
    for token in _PARSER.parse(content):
        language = (token.info.strip().lower().split() or [""])[0].strip("{}.")
        if token.type == "fence" and language in ("python", "py", "python3", "ipython"):
            yield None, (token.map or [0])[0] + 1, token.content


def _file_findings(path: str, blocks: list[_Block], rules: Sequence[Rule]) -> Iterator[Finding]:
    active = [rule for rule in rules if all(item.path != path for item in rule.ignore)]
    # Cells share one namespace, so an alias may come from an earlier cell.
    names = import_aliases([block.tree for block in blocks])
    for block in blocks:
        for hit in _hits(block.tree, names, active):
            yield Finding(
                rule_id=hit.rule.id,
                kind=hit.rule.kind,
                severity=hit.rule.severity,
                path=path,
                cell=block.cell,
                line=hit.line if block.cell is not None else block.line,
                name=hit.name,
                replacement=hit.rule.replacement,
                source=hit.rule.source,
                checked=hit.rule.checked,
                effective=hit.rule.effective,
            )


def _hits(tree: ast.Module, names: dict[str, str], rules: Sequence[Rule]) -> Iterator[_Hit]:
    by_kind = {kind: [r for r in rules if r.kind is kind] for kind in RuleKind}
    # A symbol is reported once per block, at its first line.
    first: dict[str, _Hit] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            yield from _import_hits(node, by_kind[RuleKind.IMPORT])
        elif isinstance(node, ast.Attribute):
            yield from _method_hits(node, by_kind[RuleKind.METHOD])
        elif isinstance(node, ast.Call):
            yield from _model_hits(node, names, by_kind[RuleKind.MODEL])
        elif isinstance(node, ast.ClassDef):
            yield from _config_hits(node, names, by_kind[RuleKind.CLASS_CONFIG])
        for hit in _name_hits(node, names, by_kind[RuleKind.NAME]):
            if hit.rule.id not in first or hit.line < first[hit.rule.id].line:
                first[hit.rule.id] = hit
    yield from first.values()


def _imported(node: ast.Import | ast.ImportFrom) -> Iterator[tuple[str, str]]:
    """``(module, full dotted target)``. Relative imports are the lesson's own files."""
    if isinstance(node, ast.Import):
        yield from ((item.name, item.name) for item in node.names)
    elif node.module and not node.level:
        yield from ((node.module, f"{node.module}.{item.name}") for item in node.names)


def _under(target: str, match: str) -> bool:
    """Whole parts only: ``langchain.chains`` never matches ``langchain_core``."""
    return target == match or target.startswith(f"{match}.")


def _import_hits(node: ast.Import | ast.ImportFrom, rules: Sequence[Rule]) -> Iterator[_Hit]:
    found: dict[tuple[str, str], _Hit] = {}
    for module, target in _imported(node):
        for rule in rules:
            for match in rule.match:
                if _under(target, match):
                    name = module if _under(module, match) else target
                    found[rule.id, name] = _Hit(rule, name, node.lineno)
    yield from found.values()


def _method_hits(node: ast.Attribute, rules: Sequence[Rule]) -> Iterator[_Hit]:
    yield from (_Hit(rule, node.attr, node.lineno) for rule in rules if node.attr in rule.match)


def _name_hits(node: ast.AST, names: dict[str, str], rules: Sequence[Rule]) -> Iterator[_Hit]:
    if not rules:
        return
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        used = [target for _, target in _imported(node)]
    elif isinstance(node, (ast.Name, ast.Attribute)):
        used = [dotted_name(node, names)]
    else:
        return
    for rule in rules:
        for target in used:
            if target in rule.match:
                yield _Hit(rule, target.rpartition(".")[2], node.lineno)


def _is_sdk_call(func: str) -> bool:
    if any(func.startswith(f"{root}.") for root in _SDK_ROOTS):
        return True
    return any(f".{func}".endswith(f".{endpoint}") for endpoint in _SDK_ENDPOINTS)


def _model_hits(node: ast.Call, names: dict[str, str], rules: Sequence[Rule]) -> Iterator[_Hit]:
    values = [string_value(k.value) for k in node.keywords if k.arg in ("model", "model_name")]
    if not any(values) or not _is_sdk_call(dotted_name(node.func, names)):
        return
    for value in filter(None, values):
        model = next((value[len(p) :] for p in _MODEL_PREFIXES if value.startswith(p)), value)
        yield from (_Hit(rule, model, node.lineno) for rule in rules if model in rule.match)


def _config_hits(
    node: ast.ClassDef, names: dict[str, str], rules: Sequence[Rule]
) -> Iterator[_Hit]:
    bases = {dotted_name(base, names) for base in node.bases}
    for inner in node.body:
        if isinstance(inner, ast.ClassDef) and inner.name == "Config":
            for rule in rules:
                if bases & set(rule.match):
                    yield _Hit(rule, "class Config", inner.lineno)


def eligible_paths(repo_map: RepoMap, curriculum: Curriculum) -> frozenset[str]:
    """Lessons that ``deepen`` may edit."""
    return frozenset(
        lesson.path for lesson in repo_map.lessons if is_approved_path(lesson.path, curriculum)
    )


def rank(
    findings: Iterable[Finding], eligible: Collection[str], today: date
) -> tuple[Candidate, ...]:
    """Eligible lessons, most urgent first (FR-4)."""
    grouped: dict[str, list[Finding]] = {}
    for finding in findings:
        if finding.path in eligible:
            grouped.setdefault(finding.path, []).append(finding)

    def urgency(item: tuple[str, list[Finding]]) -> tuple[int, date, int, str]:
        path, found = item
        worst = min(_severity_rank(f, today) for f in found)
        soonest = min(f.effective or date.max for f in found)
        return worst, soonest, -len(found), path

    ordered = sorted(grouped.items(), key=urgency)
    return tuple(Candidate(path=path, findings=tuple(found)) for path, found in ordered)


# For the author. The reviewer never sees the old lesson, so it is not asked about this.
KEEP_THE_REST = "Keep every cell that is not named here unchanged"


def _severity_rank(finding: Finding, today: date) -> int:
    """A scheduled shutdown that has happened is broken."""
    passed = finding.effective is not None and finding.effective <= today
    broken = finding.severity is Severity.SCHEDULED and passed
    return list(Severity).index(Severity.BROKEN if broken else finding.severity)


def work_order(path: str, findings: Iterable[Finding], repo_map: RepoMap) -> WorkOrder:
    """The ``deepen`` order for one lesson, written by code (FR-5)."""
    own = [finding for finding in findings if finding.path == path]
    lesson = repo_map.get(path)
    if not own or lesson is None:
        raise ValueError(f"no findings to fix in a known lesson at {path!r}")
    title = "".join(c for c in f"Update outdated code in {lesson.title}" if c.isprintable())
    rules = ", ".join(sorted({f.rule_id for f in own}))
    queries = dict.fromkeys(f"{f.name} deprecated, replaced by {f.replacement}" for f in own)
    return WorkOrder(
        operation=Operation.DEEPEN,
        target_path=path,
        title=title[:_MAX_TITLE],
        objectives=_objectives(own),
        closest_lessons=(path,),
        rationale=f"{len(own)} outdated names found by rules: {rules}.",
        search_queries=tuple(queries)[:_MAX_QUERIES],
    )


def _objectives(findings: Sequence[Finding]) -> tuple[str, ...]:
    """One line per old name, joined when there are more than an order can hold."""
    places: dict[tuple[str, str], dict[str, None]] = {}
    for finding in findings:
        places.setdefault((finding.name, finding.replacement), {})[finding.where] = None
    lines = [
        f"Replace {name} ({', '.join(where)}) with {replacement}"
        for (name, replacement), where in places.items()
    ]
    # One place is kept for the closing objective.
    size = -(-len(lines) // (_MAX_OBJECTIVES - 1))
    joined = ["; ".join(lines[i : i + size]) for i in range(0, len(lines), size)]
    return (*joined, KEEP_THE_REST)


def remaining(
    draft_content: str,
    path: str,
    findings: Iterable[Finding],
    rules: Sequence[Rule],
    original: str | None = None,
) -> Remaining:
    """Rescan a draft of *path* against the findings it was meant to fix (FR-7).

    What was already wrong in *original* and was not to be fixed is not held against it.
    """
    targeted = {(f.rule_id, f.name) for f in findings if f.path == path}
    result = scan({path: draft_content}, rules)
    before = scan({path: original}, rules) if original is not None else ScanResult()
    known = targeted | {(f.rule_id, f.name) for f in before.findings}
    is_worse = len(result.skipped) > len(before.skipped)
    return Remaining(
        still_present=tuple(f for f in result.findings if (f.rule_id, f.name) in targeted),
        new=tuple(f for f in result.findings if (f.rule_id, f.name) not in known),
        unreadable=result.skipped if is_worse else (),
    )

"""Try to break what a lesson claims about its own code (RepoSentinel, SPEC-005).

Runs after the lesson has passed and its result was uploaded. The tests come from a hidden block
in the pull request's description, read from the event file. Each runs in a fresh process with a
fresh copy of the repository: once as it is, then with the line behind the claim broken on
purpose. If nothing notices the break, the claim is not proven. The results are advice only.

Test code is as untrusted as the notebook that ran before it on the same machine.
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import base64
import binascii
import contextlib
import hashlib
import inspect
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import tempfile
import time
import traceback
import types
import zlib
from pathlib import Path
from typing import Any

# ``python -I`` leaves the script's own folder off the path.
sys.path.append(str(Path(__file__).resolve().parent))

import run_lessons as lessons  # noqa: E402 -- after the path line
from key_gate import python_only  # noqa: E402

MARK = "reposentinel:claim-tests:"
BRANCH_PREFIX = "reposentinel/"
MAX_EVENT = 10_000_000
MAX_BLOCK = 24_000
MAX_JSON = 100_000
MAX_TESTS = 5
MAX_TEST_CHARS = 4_000
MAX_MUTATIONS = 6
MAX_DETAIL = 400
# All claim tests together, and one process: loading the lesson and running one test.
TOTAL_SECONDS = 300
PROCESS_SECONDS = 90
MIN_SECONDS = 5
# The job is stopped after 25 minutes, which would fail the lesson. Stop well before.
JOB_SECONDS = 1320
LIMITS = {"RLIMIT_AS": 12 * 2**30, "RLIMIT_FSIZE": 2**30, "RLIMIT_NPROC": 4096, "RLIMIT_CORE": 0}
_BLOCK = re.compile(rf"<!-- {MARK}1 ([A-Za-z0-9+/=]{{1,{MAX_BLOCK}}}) -->")
_CLAIM_FILE = "<claim test>"
_CELL_FILE = "<cell "
_MISSING = ("NameError", "ImportError", "ModuleNotFoundError", "SyntaxError")


class NotRunError(Exception):
    """No claim test can run. The message is the reported reason."""


# Reading the tests


def description(event: dict[str, Any], head: str) -> str:
    """The description, only for a branch of the bot in this repository itself."""
    try:
        pull = event["pull_request"]
        source, target = pull["head"], pull["base"]["repo"]["full_name"]
        is_ours = source["repo"]["full_name"] == target and source["sha"] == head
        if not is_ours or not source["ref"].startswith(BRANCH_PREFIX):
            return ""
        return str(pull["body"] or "")
    except (KeyError, TypeError, AttributeError):
        return ""


def decode(body: str) -> dict[str, Any]:
    """The tests in *body*. Raises ``NotRunError`` for anything unexpected."""
    blocks = _BLOCK.findall(body)
    if len(blocks) != 1 or body.count(MARK) != 1:
        raise NotRunError("the description does not hold exactly one readable block of tests")
    try:
        packed = zlib.decompressobj()
        raw = packed.decompress(base64.b64decode(blocks[0], validate=True), MAX_JSON)
        document = json.loads(raw) if packed.eof else None
    except (binascii.Error, zlib.error, ValueError, RecursionError) as exc:
        raise NotRunError("the block of tests is damaged") from exc
    if not _is_valid(document):
        raise NotRunError("the block of tests is not valid")
    return document


def _is_valid(document: Any) -> bool:
    if not isinstance(document, dict) or set(document) != {"path", "sha256", "stop_by", "tests"}:
        return False
    tests = document["tests"]
    if not all(isinstance(document[key], str) for key in ("path", "sha256")):
        return False
    if not _is_number(document["stop_by"], 2**40) or not isinstance(tests, list):
        return False
    if not 1 <= len(tests) <= MAX_TESTS or not all(map(_is_test, tests)):
        return False
    return len({test["id"] for test in tests}) == len(tests)


def _is_number(value: Any, limit: int) -> bool:
    return type(value) is int and 0 <= value <= limit


def _is_test(test: Any) -> bool:
    if not isinstance(test, dict) or set(test) != {"id", "code", "any", "mutations"}:
        return False
    code, broken = test["code"], test["mutations"]
    if not _is_number(test["id"], 100) or type(test["any"]) is not bool:
        return False
    if not isinstance(code, str) or not 0 < len(code) <= MAX_TEST_CHARS:
        return False
    if not isinstance(broken, list) or len(broken) > MAX_MUTATIONS:
        return False
    return all(isinstance(m, list) and 0 < len(m) <= 50 and all(map(_is_edit, m)) for m in broken)


def _is_edit(edit: Any) -> bool:
    if not isinstance(edit, dict) or set(edit) != {"cell", "start", "end", "new"}:
        return False
    if not all(_is_number(edit[key], MAX_EVENT) for key in ("cell", "start", "end")):
        return False
    return isinstance(edit["new"], str) and edit["start"] <= edit["end"]


def _load(path: Path, limit: int) -> dict[str, Any]:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise NotRunError(f"{path.name} could not be read")
    try:
        document = json.loads(path.read_bytes())
    except (OSError, ValueError, RecursionError) as exc:
        raise NotRunError(f"{path.name} could not be read") from exc
    if not isinstance(document, dict):
        raise NotRunError(f"{path.name} could not be read")
    return document


def _check_lesson(root: Path, head: str, document: dict[str, Any], lesson: dict[str, Any]) -> None:
    """The tests must belong to exactly the notebook that has just passed."""
    entries = lesson.get("notebooks") or []
    paths = [
        entry["path"] for entry in entries if entry["outcome"] in ("passed", "not fully tested")
    ]
    if document["path"] not in paths or lesson.get("head_sha") != head:
        raise NotRunError("the tests are for a notebook that did not pass in this run")
    content = lessons._git(root, "show", f"{head}:{document['path']}")
    if hashlib.sha256(content).hexdigest() != document["sha256"]:
        raise NotRunError("the tests are for another version of the lesson")


# One process: the lesson, then one test


class _InProcess:
    """Runs cells here, without Jupyter: this process is thrown away after one test."""

    def __init__(self) -> None:
        module = types.ModuleType("__main__")
        self.names = module.__dict__
        self.names["display"] = lambda *args, **kwargs: None
        # Pickle, dataclasses and multiprocessing look names up here.
        self._replaced, sys.modules["__main__"] = sys.modules["__main__"], module
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)

    def run(self, source: str, name: str) -> None:
        code = compile(
            source, name, "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT, dont_inherit=True
        )
        result = eval(code, self.names)  # noqa: S307 -- the point of this process
        if inspect.iscoroutine(result):
            self._loop.run_until_complete(result)

    def execute(self, source: str, index: int, timeout: float) -> None:
        try:
            self.run(python_only(source), f"{_CELL_FILE}{index}>")
        except BaseException as exc:  # SystemExit too: every end must be reported
            raise lessons.CellError(type(exc).__name__, _text(exc)) from exc

    def close(self) -> None:
        pass


def _text(exc: BaseException) -> str:
    try:
        return str(exc)[:MAX_DETAIL]
    except Exception:
        return ""


def _last_file(exc: BaseException) -> str:
    """Where it was raised: the last place that is the lesson or the test, not a library."""
    names = [frame.f_code.co_filename for frame, _ in traceback.walk_tb(exc.__traceback__)]
    ours = [name for name in names if name == _CLAIM_FILE or name.startswith(_CELL_FILE)]
    return ours[-1] if ours else ""


def _is_own_fault(exc: BaseException) -> bool:
    """A missing name, a wrong call or a failed import says nothing about the claim.

    A test can hide its own mistake: ``except Exception: assert False``.
    """
    seen: list[BaseException] = []
    current: BaseException | None = exc
    while current is not None and current not in seen:
        seen.append(current)
        current = current.__cause__ or current.__context__
    for one in seen:
        is_missing = isinstance(one, NameError) and not isinstance(one, UnboundLocalError)
        if is_missing or isinstance(one, (ImportError, SyntaxError)):
            return True
        if isinstance(one, (TypeError, AttributeError)) and _last_file(one) == _CLAIM_FILE:
            return True
    return False


def _limit() -> None:
    """Mistakes of a test must not take the whole machine down."""
    import resource

    for name, value in LIMITS.items():
        with contextlib.suppress(AttributeError, ValueError, OSError):
            kind = getattr(resource, name)
            hard = resource.getrlimit(kind)[1]
            value = value if hard == resource.RLIM_INFINITY else min(value, hard)
            resource.setrlimit(kind, (value, value))


def _edited(cells: list[Any], edits: list[dict[str, Any]]) -> None:
    for edit in sorted(edits, key=lambda e: -e["start"]):
        cell = cells[edit["cell"]]
        cell.source = cell.source[: edit["start"]] + edit["new"] + cell.source[edit["end"] :]


def child(job_path: str, out: str) -> None:
    """Load the lesson, run one test and write what happened. Never returns."""
    job = json.loads(Path(job_path).read_text("utf-8"))

    def report(stage: str, **fields: Any) -> None:
        text = json.dumps({"stage": stage, **fields})
        Path(out).write_text(text, "utf-8", errors="replace")

    try:
        _limit()
        cells = lessons._nbformat.read(job["notebook"], as_version=4).cells
        _edited(cells, job["edits"])
        sys.path.insert(0, os.getcwd())
        kernel, result = _InProcess(), lessons._result("")
        lessons._run_cells(result, cells, kernel, float("inf"))
        if result["outcome"] == "failed":
            report("lesson", type=result["error_type"], message=result["error"][:MAX_DETAIL])
            return
        report("loaded")
        try:
            kernel.run(job["code"], _CLAIM_FILE)
            report("done")
        except BaseException as exc:  # SystemExit too: every end must be reported
            own = _is_own_fault(exc)
            is_assert = isinstance(exc, AssertionError) and _last_file(exc) == _CLAIM_FILE
            fields = {"own": own, "broken": is_assert and not own}
            report("test", type=type(exc).__name__, message=_text(exc), **fields)
    finally:
        # Threads that the lesson left running must not keep this process alive.
        os._exit(0)


# The other side: start processes and judge what they report


def _run_child(root: Path, head: str, job: dict[str, Any], seconds: float) -> dict[str, Any]:
    """What one fresh process reported. *stage* is "none" if it reported nothing usable."""
    with tempfile.TemporaryDirectory(prefix="claim-", ignore_cleanup_errors=True) as folder:
        base = Path(folder).resolve()
        repo, out, job_file = base / "repo", base / "out.json", base / "job.json"
        (base / "tmp").mkdir()
        lessons._git(root, "worktree", "add", "--detach", "--force", str(repo), head)
        notebook = repo / job["path"]
        job_file.write_text(json.dumps({**job, "notebook": str(notebook)}), "utf-8")
        command = [sys.executable, "-I", str(Path(__file__).resolve()), "--child"]
        process = subprocess.Popen(
            [*command, str(job_file), str(out)],
            cwd=notebook.parent,
            env=lessons.code_env() | {"TMPDIR": str(base / "tmp")},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        is_late = False
        try:
            process.wait(max(seconds, 0.1))
        except subprocess.TimeoutExpired:
            is_late = True
        finally:
            # Also what the test left behind.
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        return _child_report(out) | {"late": is_late}


def _child_report(out: Path) -> dict[str, Any]:
    """The file was written by untrusted code, so only known fields and types are kept."""
    try:
        found = _load(out, 20_000)
    except (NotRunError, OSError):
        return {"stage": "none", "why": "", "type": "", "own": False, "broken": False}
    stage, name = found.get("stage"), str(found.get("type", ""))[:100]
    message = str(found.get("message", ""))[:MAX_DETAIL]
    return {
        "stage": stage if stage in ("lesson", "loaded", "test", "done") else "none",
        "type": name,
        "why": f"{name}: {message}" if message else name,
        "own": found.get("own") is True,
        "broken": found.get("broken") is True,
    }


def judge(test: dict[str, Any], run: Any) -> dict[str, Any]:
    """The result of one claim test. ``run(edits)`` starts a process, or returns None if there
    is no time left for one."""

    def result(outcome: str, detail: str, mutation: int | None = None) -> dict[str, Any]:
        return {"id": test["id"], "outcome": outcome, "detail": detail, "mutation": mutation}

    first = run([])
    if first is None:
        return result("not run", "no time was left")
    problem = _problem(first)
    if problem:
        return result(*problem)
    survived: int | None = None
    for number, edits in enumerate(test["mutations"]):
        found = run(edits)
        if found is None:
            return result("not proven", "it passed, but no time was left to break the line")
        effect = _effect(found)
        if effect == "caught":
            return result("held", "", number)
        if effect == "survived":
            survived = number if survived is None else survived
            # The first way to break the line itself is the most telling. The other rule is for
            # an assert, behind which there are several things to break.
            if not test["any"]:
                break
    if survived is not None:
        return result("not proven", "every check still passed after the line was broken", survived)
    return result("not proven", "it passed, but the line could not be broken in a way that runs")


def _problem(report: dict[str, Any]) -> tuple[str, str] | None:
    """Why a test on the unchanged lesson did not simply pass."""
    stage, why = report["stage"], report["why"]
    if stage == "done":
        return None
    if stage == "lesson":
        return "not run", f"the lesson did not load a second time: {why}"
    if stage == "none":
        how = "in time" if report["late"] else "a second time"
        return "not run", f"the lesson did not load {how}"
    if stage == "loaded":
        how = "did not finish in time" if report["late"] else "ended its own process"
        return "invalid", f"the test {how}"
    if report["broken"]:
        return "broken", why
    return "invalid", f"the test failed for another reason than the claim: {why}"


def _effect(report: dict[str, Any]) -> str:
    """Whether the break was "caught" or "survived". "unusable" if it only crashed or hung."""
    if report["stage"] == "done":
        return "survived"
    if report["stage"] == "lesson":
        # The lesson's own assert is a check of the claim too.
        return "caught" if report["type"] == "AssertionError" else "unusable"
    if report["stage"] == "test":
        is_missing = report["type"] in _MISSING
        return "unusable" if is_missing else "caught"
    return "unusable"


def run_tests(root: Path, head: str, document: dict[str, Any], deadline: float) -> list[Any]:
    """Judge every test until *deadline*, a value of ``time.monotonic``."""

    def runner(code: str) -> Any:
        def run(edits: list[dict[str, Any]]) -> dict[str, Any] | None:
            left = deadline - time.monotonic()
            if left < MIN_SECONDS:
                return None
            job = {"path": document["path"], "code": code, "edits": edits}
            return _run_child(root, head, job, min(left, PROCESS_SECONDS))

        return run

    results = []
    for test in document["tests"]:
        try:
            results.append(judge(test, runner(test["code"])))
        except (OSError, subprocess.SubprocessError) as exc:
            detail = f"the process could not be started ({type(exc).__name__})"
            results.append(
                {"id": test["id"], "outcome": "not run", "detail": detail, "mutation": None}
            )
    return results


def summary(claim_tests: dict[str, Any]) -> str:
    lines = ["## Claim tests (advice only)", ""]
    if claim_tests["reason"]:
        return "\n".join([*lines, f"Not run: {lessons._cell(claim_tests['reason'])}"])
    lines += ["| Test | Result | Detail |", "|---|---|---|"]
    for r in claim_tests["results"]:
        lines.append(f"| {r['id'] + 1} | {r['outcome']} | {lessons._cell(r['detail'])} |")
    return "\n".join(lines)


def _all(args: argparse.Namespace, lesson: dict[str, Any], body: str) -> dict[str, Any]:
    now = time.time()
    try:
        document = decode(body)
        _check_lesson(args.root, args.head, document, lesson)
        left = min(document["stop_by"], args.started + JOB_SECONDS, now + TOTAL_SECONDS) - now
        if left < MIN_SECONDS:
            raise NotRunError("no time was left after the lesson")
        results = run_tests(args.root, args.head, document, time.monotonic() + left)
    except NotRunError as exc:
        return {"reason": str(exc)[:300], "results": []}
    except (OSError, subprocess.SubprocessError, KeyError, TypeError) as exc:
        return {"reason": f"the tests could not be prepared ({type(exc).__name__})", "results": []}
    return {"reason": "", "results": results}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--head", required=True)
    parser.add_argument("--started", required=True, type=int)
    for name in ("--lesson", "--out"):
        parser.add_argument(name, required=True, type=Path)
    parser.add_argument("--root", default=Path("."), type=Path)
    args = parser.parse_args(argv)
    args.root = args.root.resolve()
    body = description(_load(Path(os.environ["GITHUB_EVENT_PATH"]), MAX_EVENT), args.head)
    if MARK not in body:
        print("This pull request has no claim tests.")
        return 0
    lesson = _load(args.lesson, MAX_EVENT)
    token = secrets.token_hex(16)
    print(f"::stop-commands::{token}", flush=True)
    try:
        claim_tests = _all(args, lesson, body)
    finally:
        print(f"::{token}::", flush=True)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.unlink(missing_ok=True)  # untrusted code may have planted a file or a link here
    with args.out.open("x", encoding="utf-8") as handle:
        json.dump({**lesson, "schema_version": 2, "claim_tests": claim_tests}, handle)
    if target := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(target, "a", encoding="utf-8", errors="replace") as handle:
            handle.write(summary(claim_tests) + "\n")
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        child(*sys.argv[2:4])
    sys.exit(main())

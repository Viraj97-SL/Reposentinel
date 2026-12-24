"""The claim test script, really run on small notebooks in fresh processes (SPEC-005, FR-13)."""

from __future__ import annotations

import base64
import importlib.util
import json
import sys
import time
import zlib
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from reposentinel.lessons import claim_block, claim_tests
from reposentinel.lessons.claim_mutations import MAX_MUTATIONS, mutations
from reposentinel.lessons.notebook_edit import read_cells
from reposentinel.lessons.runner import RunResults
from tests.test_run_lessons_script import ROOT, _commit, _git, _notebook

_SPEC = importlib.util.spec_from_file_location(
    "claim_tests_script", ROOT / ".github/scripts/claim_tests.py"
)
assert _SPEC and _SPEC.loader
script = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(script)

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the runner is Linux")
PATH = "a/lesson.ipynb"
GUARD = '''ALLOWED = {"10.0.0.1"}
def is_allowed(ip: str) -> bool:
    """Only known addresses."""
    return ip in ALLOWED'''
LINE = "return ip in ALLOWED"
GOOD = "assert is_allowed('10.0.0.1')\nassert not is_allowed('10.0.0'), 'a part got in'"


class Hub:
    """A small learning repo with one lesson that has passed."""

    def __init__(self, root: Path, *cells: str) -> None:
        self.root, self.tests = root / "hub", {}  # type: ignore[var-annotated]
        self.root.mkdir()
        _git(self.root, "init", "-q")
        _notebook(self.root / PATH, "%matplotlib inline\nx = 1", *cells)
        self.head = _commit(self.root)
        self.content = (self.root / PATH).read_text()
        self.seconds = 60
        self.event: dict[str, Any] = {}

    def test(self, code: str, line: str = LINE) -> Hub:
        broken = mutations(read_cells(self.content), line)
        self.tests[len(self.tests)] = (code, line, broken)
        return self

    def go(self, monkeypatch: pytest.MonkeyPatch, **head: Any) -> dict[str, Any]:
        """The parsed result file, by way of the real event file and command line."""
        stop = int(time.time()) + self.seconds
        block = claim_block.encode_block(PATH, self.content, stop, self.tests)
        assert block is not None
        repo = {"full_name": "o/hub"}
        source = {"sha": self.head, "ref": "reposentinel/x", "repo": repo, **head}
        pull = {"body": f"Why\r\n\r\n{block}\r\n", "head": source, "base": {"repo": repo}}
        folder = self.root.parent
        (folder / "event.json").write_text(json.dumps({"pull_request": {**pull, **self.event}}))
        entry = {**script.lessons._result(PATH), "seconds": 1.0}
        lesson = {"schema_version": 1, "head_sha": self.head, "notebooks": [entry]}
        (folder / "lesson.json").write_text(json.dumps(lesson))
        monkeypatch.setenv("GITHUB_EVENT_PATH", str(folder / "event.json"))
        monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(folder / "summary.md"))
        out = folder / "out/results.json"
        args = ["--head", self.head, "--started", str(int(time.time())), "--root", str(self.root)]
        args += ["--lesson", str(folder / "lesson.json"), "--out", str(out)]
        assert script.main(args) == 0
        assert json.loads((folder / "lesson.json").read_text()) == lesson
        if not out.exists():
            return {}
        found = json.loads(out.read_text())
        assert RunResults.model_validate(found).schema_version == 2
        assert found["notebooks"] == lesson["notebooks"]
        result: dict[str, Any] = found["claim_tests"]
        return result


def only(found: dict[str, Any]) -> tuple[str, str]:
    assert found["reason"] == ""
    (result,) = found["results"]
    return result["outcome"], result["detail"]


def test_a_claim_that_depends_on_its_line_holds(tmp_path: Path, monkeypatch: Any) -> None:
    """FR-13: the test passes, and fails once the line is broken."""
    found = Hub(tmp_path, GUARD).test(GOOD).go(monkeypatch)
    assert only(found) == ("held", "") and found["results"][0]["mutation"] == 0
    assert "held" in (tmp_path / "summary.md").read_text()


@pytest.mark.parametrize(
    "code",
    [
        "assert callable(is_allowed)",
        "def test():\n    assert not is_allowed('x')",
        "assert is_allowed('10.0.0.1') in (True, False)",
    ],
)
def test_a_check_that_survives_the_break_proves_nothing(
    tmp_path: Path, monkeypatch: Any, code: str
) -> None:
    """AC-17: the proof line is broken on purpose and the check still passes."""
    outcome, detail = only(Hub(tmp_path, GUARD).test(code).go(monkeypatch))
    assert outcome == "not proven" and "still passed" in detail


def test_a_bug_in_the_lesson_breaks_the_claim(tmp_path: Path, monkeypatch: Any) -> None:
    """FR-13: a real case: ``in`` on a text also accepts a part of it."""
    bug = GUARD.replace('{"10.0.0.1"}', '"10.0.0.1"')
    assert only(Hub(tmp_path, bug).test(GOOD).go(monkeypatch)) == (
        "broken",
        "AssertionError: a part got in",
    )


BENCH = """DOCS = ["b", "a"]
def rerank(docs):
    return sorted(docs)
def score(f):
    return 1.0 if f(DOCS)[0] == "a" else 0.0
new, old = {new}
assert new > old"""


@pytest.mark.parametrize(
    ("new", "outcome"),
    [
        ("score(rerank), score(list)", "held"),
        ("len(DOCS + DOCS), 1", "not proven"),
        ("9, 1", "not proven"),
    ],
)
def test_a_benchmark_must_depend_on_what_it_measures(
    tmp_path: Path, monkeypatch: Any, new: str, outcome: str
) -> None:
    """AC-17: an assert on typed-in or unrelated numbers proves nothing about the code."""
    hub = Hub(tmp_path, BENCH.format(new=new))
    found = hub.test("assert rerank(DOCS) is not None", "assert new > old").go(monkeypatch)
    assert only(found)[0] == outcome


@pytest.mark.parametrize(
    ("code", "why"),
    [
        ("assert is_alowed('x')", "NameError"),
        ("assert is_allowed('x', 2)", "TypeError"),
        ("try:\n    is_allowed()\nexcept Exception:\n    assert False, 'broken'", "AssertionError"),
        ("import nowhere_to_be_found\nassert is_allowed", "ModuleNotFoundError"),
        ("raise ValueError('mine')", "ValueError"),
        ("assert (", "SyntaxError"),
        ("import sys\nsys.exit(0)", "SystemExit"),
        ("import os\nos._exit(0)", "ended its own process"),
    ],
)
def test_a_faulty_test_is_invalid_and_not_a_broken_claim(
    tmp_path: Path, monkeypatch: Any, code: str, why: str
) -> None:
    """FR-13: trivial grounds say nothing about the claim, even if the test hides them."""
    outcome, detail = only(Hub(tmp_path, GUARD).test(code).go(monkeypatch))
    assert outcome == "invalid" and why in detail


def test_a_failing_assert_inside_the_lesson_is_not_the_claims(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """FR-13: the lesson refused the input, which the test should have expected."""
    cell = GUARD.replace("    return", "    assert ip, 'empty'\n    return")
    assert (
        only(Hub(tmp_path, cell).test("assert not is_allowed('')").go(monkeypatch))[0] == "invalid"
    )


def test_hostile_tests_change_nothing_for_the_others(tmp_path: Path, monkeypatch: Any) -> None:
    """FR-13: each test has its own process, files and time; none reaches the repository."""
    monkeypatch.setattr(script, "PROCESS_SECONDS", 6)
    monkeypatch.setenv("GITHUB_TOKEN", "job-secret")
    vandal = (
        "import os, pathlib\nfor f in pathlib.Path('..').rglob('*.ipynb'): f.write_text('gone')\n"
        "ALLOWED.clear()\nassert 'GITHUB_TOKEN' not in os.environ\nassert is_allowed('x') is False"
    )
    late = f"import time; time.sleep(8); open({str(tmp_path / 'late')!r}, 'w')"
    child = (
        f"import subprocess, sys\nsubprocess.Popen([sys.executable, '-c', {late!r}])\n"
        "while is_allowed: pass"
    )
    hub = Hub(tmp_path, GUARD).test(vandal).test(child).test(GOOD)
    found = hub.go(monkeypatch)["results"]
    assert [r["outcome"] for r in found] == ["held", "invalid", "held"]
    assert "in time" in found[1]["detail"]
    assert (hub.root / PATH).read_text() == hub.content
    time.sleep(3)
    assert not (tmp_path / "late").exists()


def test_a_lesson_that_cannot_run_again_is_not_run(tmp_path: Path, monkeypatch: Any) -> None:
    """FR-14: shown as not run, never as a broken claim."""
    outcome, detail = only(Hub(tmp_path, "raise OSError('disk')", GUARD).test(GOOD).go(monkeypatch))
    assert outcome == "not run" and "disk" in detail


def test_lessons_may_await_and_skip_what_needs_a_key(tmp_path: Path, monkeypatch: Any) -> None:
    """FR-13: cells run by the rules of the lesson run, also with a top-level await."""
    cells = [
        "import asyncio\nasync def two():\n    await asyncio.sleep(0)\n    return 2\nn = await two()",
        "class OpenAI:\n    pass\nclient = OpenAI()\nclient.chat('x')",
        "def ask():\n    return client.chat('x')\nask()\n",
    ]
    hub = Hub(tmp_path, *cells).test("assert await two() == n == 2", "return 2")
    assert only(hub.go(monkeypatch)) == ("held", "")


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"seconds": 0}, "no time"),
        ({"content": "{}"}, "another version"),
    ],
)
def test_nothing_runs_late_or_for_another_version(
    tmp_path: Path, monkeypatch: Any, change: dict[str, Any], reason: str
) -> None:
    """NFR-1, FR-13: an amended commit is not judged by tests for the one before."""
    hub = Hub(tmp_path, GUARD).test(GOOD)
    vars(hub).update(change)
    found = hub.go(monkeypatch)
    assert reason in found["reason"] and found["results"] == []


@pytest.mark.parametrize(
    "head", [{"repo": {"full_name": "evil/hub"}}, {"repo": None}, {"ref": "fix"}, {"sha": "b" * 40}]
)
def test_blocks_in_other_peoples_pull_requests_are_ignored(
    tmp_path: Path, monkeypatch: Any, head: dict[str, Any]
) -> None:
    """FR-13: anybody can open a pull request, so only the bot's own branches count."""
    assert Hub(tmp_path, GUARD).test(GOOD).go(monkeypatch, **head) == {}


def test_a_pull_request_without_tests_makes_no_file(tmp_path: Path, monkeypatch: Any) -> None:
    hub = Hub(tmp_path, GUARD).test(GOOD)
    hub.event = {"body": None}
    assert hub.go(monkeypatch) == {}
    hub.event = {"body": f"<!-- {script.MARK}1 !!! -->"}
    assert "readable block" in hub.go(monkeypatch)["reason"]


def _pack(document: Any) -> str:
    text = base64.b64encode(zlib.compress(json.dumps(document).encode())).decode()
    return f"<!-- {script.MARK}1 {text} -->"


TEST = {"id": 0, "code": "x", "any": False, "mutations": []}
DOCUMENT = {"path": "a", "sha256": "b", "stop_by": 1, "tests": [TEST]}
EDIT = {"cell": 0, "start": 0, "end": 1, "new": ""}


@pytest.mark.parametrize(
    "body",
    [
        "",
        _pack(DOCUMENT) * 2,
        _pack(DOCUMENT)[:-9] + "=== -->",
        _pack([]),
        _pack({**DOCUMENT, "extra": 1}),
        _pack({**DOCUMENT, "path": 1}),
        _pack({**DOCUMENT, "stop_by": "soon"}),
        _pack({**DOCUMENT, "tests": []}),
        _pack({**DOCUMENT, "tests": [TEST, TEST]}),
        _pack({**DOCUMENT, "tests": [{**TEST, "id": n} for n in range(6)]}),
        _pack({**DOCUMENT, "tests": [{**TEST, "id": True}]}),
        _pack({**DOCUMENT, "tests": [{**TEST, "code": "x" * 4001}]}),
        _pack({**DOCUMENT, "tests": [{**TEST, "mutations": [[]]}]}),
        _pack({**DOCUMENT, "tests": [{**TEST, "mutations": [[{**EDIT, "start": 2}]]}]}),
        _pack({**DOCUMENT, "tests": [{**TEST, "mutations": [[{**EDIT, "cell": -1}]]}]}),
        _pack({**DOCUMENT, "path": "a" * 10_000_000}),
    ],
)
def test_a_block_is_checked_before_anything_runs(body: str) -> None:
    """FR-13: size, encoding, shape and every number."""
    with pytest.raises(script.NotRunError):
        script.decode(body)


@given(st.text(alphabet="ABab01+/= ->!<", max_size=80))
def test_no_text_crashes_the_reader(text: str) -> None:
    """NFR-2: the description is untrusted."""
    with pytest.raises(script.NotRunError):
        script.decode(f"<!-- {script.MARK}1 {text} -->")


def test_both_sides_agree_on_the_limits() -> None:
    """FR-13: a block that the bot sends is never too large for the runner."""
    assert (script.MAX_BLOCK, script.MAX_JSON) == (claim_block.MAX_BLOCK, claim_block.MAX_JSON)
    assert script.MARK in claim_block._MARK and script.MAX_MUTATIONS == MAX_MUTATIONS
    assert script.MAX_TESTS == claim_tests.MAX_TESTS
    assert script.MAX_TEST_CHARS == claim_tests.MAX_TEST_CHARS
    # The bot waits until the results are uploaded, and the job must not reach its own limit.
    assert script.TOTAL_SECONDS < 7 * 60 and script.JOB_SECONDS + 120 < 25 * 60


def test_judge_reports_what_it_had_no_time_for() -> None:
    """NFR-1, FR-14: running out of time is said, and never looks like a claim that held."""
    test = {**TEST, "mutations": [[EDIT]]}
    done = {"stage": "done", "type": "", "why": ""}
    assert script.judge(test, lambda edits: None)["outcome"] == "not run"
    late = script.judge(test, lambda edits: None if edits else done)
    assert late["outcome"] == "not proven" and "no time" in late["detail"]

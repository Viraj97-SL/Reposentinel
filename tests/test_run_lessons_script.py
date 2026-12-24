"""The learning-repo script (FR-9, FR-10, AC-9, AC-10); a fake kernel runs the cells."""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import types
from pathlib import Path
from typing import Any

import nbformat
import pytest
import yaml
from hypothesis import given
from hypothesis import strategies as st

from reposentinel.lessons.runner import RunResults

ROOT = Path(__file__).parent.parent / "target_repo"
_SPEC = importlib.util.spec_from_file_location(
    "run_lessons", ROOT / ".github/scripts/run_lessons.py"
)
assert _SPEC and _SPEC.loader
script = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(script)


class FakeKernel:
    def __init__(self) -> None:
        self.names: dict[str, Any] = {}
        self.ran: list[str] = []

    def execute(self, source: str, index: int, timeout: float) -> None:
        self.ran.append(source)
        try:
            with contextlib.redirect_stdout(None):
                exec(source, self.names)  # noqa: S102 -- test double for a kernel
        except Exception as exc:
            raise script.CellError(type(exc).__name__, str(exc)) from exc

    def close(self) -> None:
        pass


def _notebook(path: Path, *cells: str, **metadata: Any) -> None:
    nb = nbformat.v4.new_notebook()
    nb.metadata.update(metadata)
    nb.cells = [nbformat.v4.new_code_cell(c) for c in cells]
    path.parent.mkdir(parents=True, exist_ok=True)
    nbformat.write(nb, path)


def _run(tmp_path: Path, *cells: str) -> tuple[dict[str, Any], FakeKernel]:
    _notebook(tmp_path / "n.ipynb", *cells)
    kernel = FakeKernel()
    return script.run_notebook(tmp_path, "n.ipynb", lambda cwd: kernel, 300), kernel


def test_passing_notebook(tmp_path: Path) -> None:
    """FR-9: every cell runs."""
    result, kernel = _run(tmp_path, "x = 1", "y = x + 1")
    assert result["outcome"] == "passed" and len(kernel.ran) == 2


def test_failing_cell_is_reported_and_cut(tmp_path: Path) -> None:
    """AC-9: index, type and a message of at most 2,000 characters."""
    result, kernel = _run(tmp_path, "x = 1", "raise ValueError('z' * 5000)", "x = 2")
    assert (result["outcome"], result["failed_cell"]) == ("failed", 1)
    assert result["error_type"] == "ValueError" and len(result["error"]) == 2000
    assert len(kernel.ran) == 2


def test_api_calls_are_skipped_but_definitions_run(tmp_path: Path) -> None:
    """AC-10: cells calling an API, and cells depending on them, are named."""
    result, kernel = _run(
        tmp_path,
        "class OpenAI:\n    def __init__(self, **kw): pass",
        "client = OpenAI(api_key='sk-...')",
        "def ask(q):\n    return client.chat(q)\nanswer = ask('hi')",
        "print(answer)",
        "total = 2 + 2",
    )
    assert result["outcome"] == "not fully tested"
    assert [s["cell"] for s in result["skipped"]] == [2, 3]
    assert "answer" in result["skipped"][1]["reason"]
    assert any("def ask" in code for code in kernel.ran)
    assert kernel.names["total"] == 4


def test_never_called_api_function_is_not_fully_tested(tmp_path: Path) -> None:
    """FR-10: code that is never called is not proven."""
    result, _ = _run(
        tmp_path,
        "class OpenAI:\n    pass\nclient = OpenAI()",
        "def extract(t):\n    return client.chat.create(t)",
        "data = [1]",
    )
    assert result["outcome"] == "not fully tested"
    assert result["skipped"] == [] and "extract" in result["untested"][0]


@pytest.mark.parametrize(
    "source",
    [
        "import os\nkey = os.environ['OPENAI_API_KEY']",
        "class AuthenticationError(Exception): pass\nraise AuthenticationError('401')",
        "raise ValueError('The api_key client option must be set')",
    ],
)
def test_missing_key_at_run_time_is_skipped(tmp_path: Path, source: str) -> None:
    """AC-10: a missing-key error is a skip, and dependants are skipped too."""
    result, _ = _run(tmp_path, f"{source}\nvalue = 1", "print(value)")
    assert result["outcome"] == "not fully tested"
    assert [s["cell"] for s in result["skipped"]] == [0, 1]


def test_ordinary_type_error_is_not_hidden(tmp_path: Path) -> None:
    """AC-9: a real bug that mentions api_key is still a failure."""
    result, _ = _run(tmp_path, "raise TypeError('unexpected argument api_key')")
    assert result["outcome"] == "failed"


def test_broken_notebook_file_is_failed(tmp_path: Path) -> None:
    """FR-9: an unreadable notebook is a failure, not a crash."""
    (tmp_path / "n.ipynb").write_text("{not json")
    result = script.run_notebook(tmp_path, "n.ipynb", lambda cwd: FakeKernel(), 300)
    assert result["outcome"] == "failed"


def test_time_limit(tmp_path: Path) -> None:
    """NFR-1: a notebook that runs out of time is reported as timed out."""
    _notebook(tmp_path / "n.ipynb", "x = 1")
    result = script.run_notebook(tmp_path, "n.ipynb", lambda cwd: FakeKernel(), 0)
    assert result["outcome"] == "timed out"


@given(st.text(max_size=200))
def test_cell_analysis_never_crashes(source: str) -> None:
    """NFR-2: any cell text can be analysed."""
    script.KeyGate().split(source)
    script.imports_of([source])


def test_requirements_come_from_imports_only() -> None:
    """NFR-2: only safe requirement names reach pip; the file cannot add options."""
    imports = script.imports_of(
        ["%matplotlib inline\nimport sklearn.svm, os\nfrom PIL import Image"]
    )
    assert imports == {"sklearn", "os", "PIL"}
    text = "--index-url https://evil\nscikit-learn>=1.5.0  # c\npillow @ https://evil/x.whl\n"
    assert script.requirements_for(imports, text, set()) == ["pillow", "scikit-learn>=1.5.0"]
    assert script.requirements_for({"helpers"}, "", {"helpers"}) == []


def _git(repo: Path, *args: str) -> str:
    cmd = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args]
    return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout.strip()


def _commit(repo: Path) -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "c")
    return _git(repo, "rev-parse", "HEAD")


@pytest.mark.skipif(sys.platform == "win32", reason="Windows cannot store these file names")
def test_changed_notebooks_with_odd_names(tmp_path: Path) -> None:
    """FR-9: odd names are handled; metadata-only changes and symlinks are not run."""
    _git(tmp_path, "init", "-q")
    _notebook(tmp_path / "meta.ipynb", "x = 1")
    _notebook(tmp_path / "gone.ipynb", "x = 1")
    base = _commit(tmp_path)
    _notebook(tmp_path / "meta.ipynb", "x = 1", touched=True)
    (tmp_path / "gone.ipynb").unlink()
    odd = "dir/-a $(touch pwned) ;é\n.ipynb"
    _notebook(tmp_path / odd, "x = 1")
    (tmp_path / "link.ipynb").symlink_to("/etc/passwd")
    head = _commit(tmp_path)
    assert script.changed_notebooks(tmp_path, base, head) == [odd]
    assert not (tmp_path / "pwned").exists()


def test_end_to_end_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """FR-9: the JSON matches what RepoSentinel reads, and failure sets the exit code."""
    _git(tmp_path, "init", "-q")
    (tmp_path / "requirements.txt").write_text("")
    base = _commit(tmp_path)
    _notebook(tmp_path / "a.ipynb", "raise KeyError('x')")
    head = _commit(tmp_path)
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setattr(script, "install", lambda specs: {})
    monkeypatch.setattr(script, "NbKernel", lambda cwd: FakeKernel())
    out = tmp_path / "out/results.json"
    code = script.main(["--base", base, "--head", head, "--out", str(out), "--root", str(tmp_path)])
    assert code == 1
    parsed = RunResults.model_validate(json.loads(out.read_text()))
    assert parsed.head_sha == head and parsed.notebooks[0].error_type == "KeyError"
    assert "a.ipynb" in summary.read_text()


def test_workflow_is_locked_down() -> None:
    """NFR-2 (ADR-0002): read-only, no secrets, pinned actions, time limit."""
    text = (ROOT / ".github/workflows/run-lessons.yml").read_text()
    flow = yaml.safe_load(text)
    assert set(flow[True]) == {"pull_request"}
    assert flow["permissions"] == {"contents": "read"}
    assert "secrets." not in text and "cache:" not in text and "actions/cache" not in text
    (job,) = flow["jobs"].values()
    assert job["timeout-minutes"] == 25 and "permissions" not in job
    for step in job["steps"]:
        if "uses" in step:
            assert re.search(r"@[0-9a-f]{40}$", step["uses"])
        assert "${{" not in step.get("run", "")
    assert job["steps"][0]["with"]["persist-credentials"] is False
    assert flow["concurrency"]["cancel-in-progress"] is True
    (run,) = [s["run"] for s in job["steps"] if "git show" in s.get("run", "")]
    for script_file in (ROOT / ".github/scripts").glob("*.py"):
        assert script_file.name in run


@pytest.mark.skipif(sys.platform == "win32", reason="the runner is Linux")
def test_a_base_commit_without_the_claim_script_does_not_fail_the_lesson(tmp_path: Path) -> None:
    """AC-18, FR-14, SPEC-005: the workflow's own commands, on a base with the old scripts."""
    flow = yaml.safe_load((ROOT / ".github/workflows/run-lessons.yml").read_text())
    steps = {step["name"]: step.get("run", "") for step in flow["jobs"]["run"]["steps"]}
    hub, temp = tmp_path / "hub", tmp_path / "temp"
    (hub / ".github/scripts").mkdir(parents=True)
    (temp / "lesson-results").mkdir(parents=True)
    _git(hub, "init", "-q")
    for name in ("run_lessons.py", "key_gate.py"):
        source = (ROOT / ".github/scripts" / name).read_text()
        (hub / ".github/scripts" / name).write_text(source)
    sha = _commit(hub)
    path = f"{Path(sys.executable).parent}:{os.environ['PATH']}"
    env = {"PATH": path, "RUNNER_TEMP": str(temp), "BASE_SHA": sha, "HEAD_SHA": sha}
    for name in ("Run changed notebooks", "Test the lesson's claims"):
        command = ["bash", "-e", "-o", "pipefail", "-c", steps[name]]
        subprocess.run(command, cwd=hub, env={**env, "STARTED_AT": "1"}, check=True)
    assert json.loads((temp / "lesson-results/results.json").read_text())["schema_version"] == 1
    assert not (temp / "claim-results").exists()


def test_claim_tests_cannot_touch_the_result_of_the_lesson() -> None:
    """FR-13, FR-14, SPEC-005: they start after its upload, and cannot fail the job."""
    text = (ROOT / ".github/workflows/run-lessons.yml").read_text()
    flow = yaml.safe_load(text)
    # "edited" is left out: a changed description alone starts nothing.
    assert "types" not in flow[True]["pull_request"]
    steps = flow["jobs"]["run"]["steps"]
    names = [step["name"] for step in steps]
    upload, claims = names.index("Upload the results"), names.index("Test the lesson's claims")
    assert upload < claims
    for step in steps[claims:]:
        assert step["continue-on-error"] is True and step["timeout-minutes"] <= 7
        assert step["if"] == "success()"
    first, second = steps[upload]["with"], steps[-1]["with"]
    assert first["name"] != second["name"] and first["path"] != second["path"]
    assert ".body" not in text and "event.pull_request.title" not in text


def test_install_records_versions_and_retries_one_by_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-9: exact versions are recorded; one bad package does not block the rest."""
    calls: list[list[str]] = []

    def fake_run(command: list[str], **kw: Any) -> Any:
        calls.append(command)
        if "slow" in command[command.index("--") + 1 :]:
            raise subprocess.TimeoutExpired(command, 1)
        return types.SimpleNamespace(returncode=0)

    monkeypatch.setattr(script.subprocess, "run", fake_run)
    versions = script.install(["pytest>=8.0.0", "slow"])
    assert versions == {"pytest": pytest.__version__, "slow": "not installed"}
    assert len(calls) == 3 and all(c[1] == "-I" and "--" in c for c in calls)


class _TimeoutError(Exception):
    pass


class _DeadError(Exception):
    pass


class _CellError(Exception):
    ename, evalue = "ValueError", "bad"


@pytest.mark.parametrize(
    "raised,expected",
    [
        (_TimeoutError, "CellTimedOut"),
        (_DeadError, "CellError"),
        (_CellError, "CellError"),
        (None, None),
    ],
)
def test_real_kernel_wrapper(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    raised: type[Exception] | None,
    expected: str | None,
) -> None:
    """NFR-2, FR-9: the kernel sees no job secrets and its errors are translated."""
    seen: dict[str, Any] = {}

    class Client:
        def __init__(self, nb: Any, **kw: Any) -> None:
            seen.update(kw)

        def setup_kernel(self, env: dict[str, str]) -> Any:
            seen["env"] = env
            return contextlib.nullcontext()

        def execute_cell(self, cell: Any, index: int) -> None:
            if raised:
                raise raised()

    exceptions = types.ModuleType("nbclient.exceptions")
    exceptions.__dict__.update(
        CellTimeoutError=_TimeoutError, DeadKernelError=_DeadError, CellExecutionError=_CellError
    )
    module = types.ModuleType("nbclient")
    module.__dict__.update(NotebookClient=Client)
    monkeypatch.setitem(sys.modules, "nbclient", module)
    monkeypatch.setitem(sys.modules, "nbclient.exceptions", exceptions)
    monkeypatch.setenv("GITHUB_TOKEN", "job-secret")
    kernel = script.NbKernel(tmp_path)
    if expected:
        with pytest.raises(getattr(script, expected)):
            kernel.execute("x", 0, 5)
    else:
        kernel.execute("x", 0, 5)
    kernel.close()
    assert "GITHUB_TOKEN" not in seen["env"]
    assert seen["resources"]["metadata"]["path"] == str(tmp_path)


def test_object_left_half_built_by_a_skipped_call_is_not_used() -> None:
    """AC-10: seen live: a skipped ``store.add()`` made the next line fail on an empty store."""
    gate = script.KeyGate()
    gate.split("from openai import OpenAI\nclient = OpenAI()")
    source = (
        "class Store:\n"
        "    def __init__(self):\n        self.items = []\n"
        "    def add(self, text):\n"
        "        self.items.append(client.embeddings.create(input=text))\n"
        "store = Store()\nstore.add('a')\nprint(store.items[0])\nprint('still runs')"
    )
    code, reason = gate.split(source)
    assert code is not None and reason is not None
    assert "store = Store()" in code and "still runs" in code
    assert "store.add('a')" not in code and "store.items[0]" not in code

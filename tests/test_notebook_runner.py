"""Reading the Actions result (FR-9, FR-10, AC-9, AC-10) without any network."""

from __future__ import annotations

import io
import json
import zipfile
from types import SimpleNamespace as Stub
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest
from github import Auth, Github, GithubException
from github.Requester import Requester

from reposentinel.lessons import runner
from reposentinel.lessons.models import ExecutionReport, LessonStoppedError, RunOutcome

PATH = "03_AI_Engineer/advanced/09_new.ipynb"
SHA = "a" * 40
STORE = "https://storage.example.net/blob?sig=1"


def _result(**kw: Any) -> dict[str, Any]:
    base = {
        "path": PATH,
        "outcome": "passed",
        "failed_cell": None,
        "error_type": None,
        "error": None,
        "skipped": [],
        "untested": [],
        "seconds": 1.0,
        "packages": {"numpy": "2.0.0"},
    }
    return {**base, **kw}


def _zip(results: list[dict[str, Any]] | None = None, **members: bytes) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        if results is not None:
            document = {"schema_version": 1, "head_sha": SHA, "notebooks": results}
            archive.writestr("results.json", json.dumps(document))
        for name, data in members.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def _run(conclusion: str = "success", status: str = "completed", **kw: Any) -> MagicMock:
    run = MagicMock()
    run.id, run.status, run.conclusion = 1, status, conclusion
    run.path, run.event = runner.WORKFLOW_PATH, "pull_request"
    run.head_repository.full_name = "o/hub"
    run.head_sha, run.html_url = SHA, "https://github.com/o/hub/actions/runs/1"
    artifact = Stub(
        id=1,
        name=runner.ARTIFACT_NAME,
        expired=False,
        size_in_bytes=500,
        archive_download_url="https://api.github.com/a/1/zip",
    )
    run.get_artifacts.return_value = [artifact]
    for key, value in kw.items():
        setattr(run, key, value)
    return run


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        assert seconds > 0
        self.now += seconds


async def _wait(
    runs: list[Any], payload: bytes = b"", deadline: float = 3600, seen: list[Any] | None = None
) -> ExecutionReport:
    repo = MagicMock()
    repo.full_name = "o/hub"
    repo.get_workflow_runs.return_value = runs
    repo.requester.requestJson.return_value = (302, {"location": STORE}, "")

    def handle(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(200, content=payload)

    clock = Clock()
    return await runner.wait_for_run(
        repo, SHA, PATH, deadline, clock, clock.sleep, transport=httpx.MockTransport(handle)
    )


HELD = {"id": 0, "outcome": "held", "detail": "ok\x00", "mutation": 1}


def _claims(**changes: Any) -> bytes:
    """The second artifact: the same file as version 2, with the claim tests."""
    tests = {"reason": "", "results": [HELD]}
    document = {"schema_version": 2, "head_sha": SHA, "notebooks": [_result()]}
    return _zip(None, **{"results.json": json.dumps({**document, "claim_tests": tests, **changes})})  # type: ignore[arg-type]


async def _wait_claims(claims: bytes | int | None, lesson: bytes = b"", **run: Any) -> Any:
    """Wait with claim tests on. *claims* is the second artifact, or a status of its storage."""
    made = _run(**run)
    if claims is not None:
        first = made.get_artifacts.return_value[0]
        second = Stub(
            **{**vars(first), "id": 2, "name": "claim-test-results", "archive_download_url": "two"}
        )
        made.get_artifacts.return_value = [first, second]
    repo = MagicMock(full_name="o/hub")
    repo.get_workflow_runs.return_value = [made]
    repo.requester.requestJson.side_effect = lambda verb, url: (
        302,
        {"location": f"{STORE}{url}"},
        "",
    )

    def handle(request: httpx.Request) -> httpx.Response:
        if not str(request.url).endswith("two"):
            return httpx.Response(200, content=lesson or _zip([_result()]))
        if isinstance(claims, int):
            return httpx.Response(claims)
        return httpx.Response(200, content=claims or b"")

    clock = Clock()
    return await runner.wait_for_run(
        repo, SHA, PATH, 3600, clock, clock.sleep, httpx.MockTransport(handle), has_claim_tests=True
    )


async def test_claim_results_of_version_2_are_read() -> None:
    """FR-13, SPEC-005: they come beside the lesson's own result."""
    report = await _wait_claims(_claims())
    assert report.outcome is RunOutcome.PASSED
    (result,) = report.claim_tests.results
    assert (result.outcome, result.detail, result.mutation) == ("held", "ok", 1)


async def test_an_old_runner_still_works() -> None:
    """AC-18, SPEC-005: version 1 is read as before, and the claim tests did not run."""
    report = await _wait_claims(None)
    assert report.outcome is RunOutcome.PASSED
    assert report.claim_tests.results == () and "old" in report.claim_tests.reason
    assert (await _wait([_run()], _zip([_result()]))).claim_tests is None


@pytest.mark.parametrize(
    "claims",
    [
        b"junk",
        404,
        _claims(schema_version=1),
        _claims(claim_tests=None),
        _claims(claim_tests={"reason": "", "results": [HELD, HELD]}),
        _claims(claim_tests={"reason": "", "results": [{**HELD, "outcome": "great"}]}),
        _claims(claim_tests={"reason": "", "results": [{**HELD, "detail": "x" * 501}]}),
        _claims(head_sha="b" * 40),
        _claims(notebooks=[_result(path="other.ipynb")]),
        b"0" * 1_100_000,
    ],
)
async def test_bad_claim_results_never_change_the_lesson(claims: bytes | int) -> None:
    """FR-14, SPEC-005: whatever the claim tests wrote, the lesson passed."""
    report = await _wait_claims(claims)
    assert report.outcome is RunOutcome.PASSED and report.error is None
    assert report.claim_tests.results == () and report.claim_tests.reason


async def test_claim_results_cannot_replace_the_result_of_the_lesson() -> None:
    """FR-13, SPEC-005: a second file that says "failed" or "passed" counts for nothing."""
    failed = _result(outcome="failed", failed_cell=1)
    assert (await _wait_claims(_claims(notebooks=[failed]))).outcome is RunOutcome.PASSED
    report = await _wait_claims(_claims(), _zip([failed]), conclusion="failure")
    assert report.outcome is RunOutcome.FAILED and report.claim_tests is None


async def test_passed_run() -> None:
    """FR-9: a green run with a matching artifact passes."""
    seen: list[httpx.Request] = []
    report = await _wait([_run()], _zip([_result()]), seen=seen)
    assert report.outcome is RunOutcome.PASSED
    assert report.run_url == "https://github.com/o/hub/actions/runs/1"
    assert str(seen[0].url) == STORE
    assert "authorization" not in seen[0].headers


async def test_failed_cell_reaches_the_author() -> None:
    """AC-9: the failing cell index, error type and message come back."""
    bad = _result(outcome="failed", failed_cell=4, error_type="ValueError", error="bad\x00 shape")
    report = await _wait([_run("failure")], _zip([bad]))
    assert (report.outcome, report.failed_cell) == (RunOutcome.FAILED, 4)
    assert report.error == "ValueError: bad shape"


async def test_not_fully_tested_names_cells() -> None:
    """AC-10: skipped cells and their reasons are reported."""
    partial = _result(
        outcome="not fully tested",
        skipped=[{"cell": 2, "reason": "calls an API"}],
        untested=["ask() needs an API key"],
    )
    report = await _wait([_run()], _zip([partial]))
    assert report.outcome is RunOutcome.NOT_FULLY_TESTED
    assert report.skipped_cells == (2,)
    assert "calls an API" in str(report.error) and "ask()" in str(report.error)


@pytest.mark.parametrize(
    "conclusion,result",
    [
        ("failure", _result()),
        ("success", _result(outcome="failed", failed_cell=1)),
        ("success", _result(outcome="timed out")),
        ("success", _result(failed_cell=1)),
        ("success", _result(skipped=[{"cell": 1, "reason": "x"}])),
    ],
)
async def test_forged_artifact_is_failed(conclusion: str, result: dict[str, Any]) -> None:
    """FR-9: if the conclusion and the artifact disagree, the run is FAILED."""
    report = await _wait([_run(conclusion)], _zip([result]))
    assert report.outcome is RunOutcome.FAILED
    assert "disagree" in str(report.error)


@pytest.mark.parametrize(
    "payload",
    [
        b"not a zip",
        _zip(None),
        _zip([_result()], **{"../evil": b"x"}),
        _zip(None, **{"results.json": b" " * 3_000_000}),
        _zip(None, **{"results.json": b"{}"}),
        _zip(None, **{"results.json": b"[" * 100_000}),
        _zip([_result(path="other.ipynb")]),
        _zip([_result(), _result()]),
        _zip([_result(error="x" * 2001)]),
        _zip([_result(surprise=1)]),
        b"0" * 1_100_000,
    ],
    ids=["junk", "empty", "traversal", "bomb", "schema", "deep", "missing", "twice",
         "long", "extra", "huge"],
)  # fmt: skip
async def test_unsafe_or_invalid_artifact_is_failed(payload: bytes) -> None:
    """FR-9: an artifact from untrusted code is capped and validated."""
    report = await _wait([_run()], payload)
    assert report.outcome is RunOutcome.FAILED
    assert report.error


async def test_artifact_for_another_commit_is_failed() -> None:
    """FR-9: the results must be for the commit we asked about."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        document = {"schema_version": 1, "head_sha": "b" * 40, "notebooks": [_result()]}
        archive.writestr("results.json", json.dumps(document))
    report = await _wait([_run()], buffer.getvalue())
    assert report.outcome is RunOutcome.FAILED


@pytest.mark.parametrize(
    "artifacts",
    [
        [],
        [Stub(id=1, name=runner.ARTIFACT_NAME, expired=True, size_in_bytes=1)],
        [Stub(id=1, name=runner.ARTIFACT_NAME, expired=False, size_in_bytes=10**9)],
    ],
)
async def test_unusable_artifact_is_failed(artifacts: list[Any]) -> None:
    """FR-9: no usable results means the lesson did not pass."""
    run = _run()
    run.get_artifacts.return_value = artifacts
    assert (await _wait([run])).outcome is RunOutcome.FAILED


@pytest.mark.parametrize(
    "conclusion,outcome",
    [("timed_out", RunOutcome.TIMED_OUT), ("cancelled", RunOutcome.FAILED),
     ("action_required", RunOutcome.FAILED)],
)  # fmt: skip
async def test_other_conclusions(conclusion: str, outcome: RunOutcome) -> None:
    """FR-9: a run that did not finish normally never passes."""
    assert (await _wait([_run(conclusion)])).outcome is outcome


async def test_no_run_within_three_minutes() -> None:
    """FR-9: a missing workflow is reported, not waited on forever."""
    other = _run(path=".github/workflows/other.yml")
    report = await _wait([other])
    assert report.outcome is RunOutcome.TIMED_OUT
    assert "3 minutes" in str(report.error)


async def test_deadline_passes_while_running() -> None:
    """NFR-1: the run stops waiting at the deadline."""
    report = await _wait([_run(status="in_progress")], deadline=100)
    assert report.outcome is RunOutcome.TIMED_OUT
    assert report.run_url and "time limit" in str(report.error)


async def test_repeated_api_errors_stop_the_lesson() -> None:
    """NFR-3: GitHub being down is a recorded failure."""
    repo = MagicMock()
    repo.get_workflow_runs.side_effect = GithubException(502)
    clock = Clock()
    with pytest.raises(LessonStoppedError, match="GitHub"):
        await runner.wait_for_run(repo, SHA, PATH, 3600, clock, clock.sleep)


@pytest.mark.parametrize(
    "answer",
    [(200, {}, ""), (302, {}, ""), (302, {"location": "http://plain.example/x"}, "")],
)
async def test_bad_download_redirect_stops(answer: tuple[int, dict[str, str], str]) -> None:
    """NFR-2: the artifact is only fetched from an https redirect."""
    repo = MagicMock(full_name="o/hub")
    repo.get_workflow_runs.return_value = [_run()]
    repo.requester.requestJson.return_value = answer
    clock = Clock()
    with pytest.raises(LessonStoppedError):
        await runner.wait_for_run(repo, SHA, PATH, 3600, clock, clock.sleep)


async def test_real_pygithub_requester_does_not_leak_the_token() -> None:
    """NFR-2: with the locked PyGithub, only the GitHub API request carries the token."""
    sent: list[tuple[str, dict[str, str]]] = []

    class Connection:
        def __init__(self, host: str, *args: Any, **kwargs: Any) -> None:
            self.host = host

        def request(
            self, verb: str, url: str, body: Any, headers: dict[str, str], stream: bool = False
        ) -> None:
            sent.append((self.host, dict(headers)))

        def getresponse(self) -> Any:
            return Stub(status=302, getheaders=lambda: {"Location": STORE}.items(), read=lambda: "")

        def close(self) -> None:
            pass

    stored: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        stored.append(request)
        return httpx.Response(200, content=_zip([_result()]))

    Requester.injectConnectionClasses(Connection, Connection)  # type: ignore[arg-type]
    try:
        requester = Github(auth=Auth.Token("test-token"), retry=None).requester
        repo = MagicMock(requester=requester, full_name="o/hub")
        repo.get_workflow_runs.return_value = [_run()]
        clock = Clock()
        report = await runner.wait_for_run(
            repo, SHA, PATH, 3600, clock, clock.sleep, transport=httpx.MockTransport(handle)
        )
    finally:
        Requester.resetConnectionClasses()
    assert report.outcome is RunOutcome.PASSED
    assert [host for host, _ in sent] == ["api.github.com"]
    assert "test-token" in sent[0][1]["Authorization"]
    assert "authorization" not in stored[0].headers


@pytest.mark.parametrize("conclusion", ["success", "failure"])
async def test_extra_entry_cannot_hide_a_failure(conclusion: str) -> None:
    """NFR-2: a forged pass for our notebook beside a dummy failure is refused."""
    dummy = _result(path="dummy.ipynb", outcome="failed", failed_cell=0)
    report = await _wait([_run(conclusion)], _zip([_result(), dummy]))
    assert report.outcome is RunOutcome.FAILED and report.failed_cell is None


async def test_run_from_a_fork_is_ignored() -> None:
    """NFR-2: an outsider's pull request at the same commit cannot fail our lesson."""
    fork = _run("action_required")
    fork.id, fork.head_repository.full_name = 99, "evil/hub"
    report = await _wait([_run(), fork], _zip([_result()]))
    assert report.outcome is RunOutcome.PASSED


async def test_package_that_does_not_install_fails_the_lesson() -> None:
    """NFR-2: a made-up package name never reaches readers."""
    result = _result(packages={"numpy": "2.0.0", "made-up": "not installed"})
    report = await _wait([_run()], _zip([result]))
    assert report.outcome is RunOutcome.FAILED and "made-up" in str(report.error)

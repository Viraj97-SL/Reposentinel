"""Wait for the learning repo's notebook run and read its result (FR-9, FR-10).

The artifact was written on a machine that ran untrusted code, so it is capped,
never extracted to disk, validated, and must agree with the run's conclusion.
"""

from __future__ import annotations

import asyncio
import io
import json
import zipfile
from collections.abc import Awaitable, Callable
from typing import Literal, Self, TypeVar

import httpx
import requests
from github import GithubException
from github.Artifact import Artifact
from github.Repository import Repository
from github.WorkflowRun import WorkflowRun
from pydantic import Field, ValidationError, model_validator

from reposentinel.curriculum.models import Frozen
from reposentinel.lessons.models import (
    ClaimTestReport,
    ExecutionReport,
    LessonStoppedError,
    RunOutcome,
)
from reposentinel.utils.logging import get_logger
from reposentinel.utils.redact import redact

log = get_logger(__name__)

WORKFLOW_PATH = ".github/workflows/run-lessons.yml"
ARTIFACT_NAME = "lesson-run-results"
# Written after the lesson's own result was uploaded, so it cannot change that (SPEC-005).
CLAIM_ARTIFACT_NAME = "claim-test-results"
_RESULT_FILE = "results.json"
_POLL_SECONDS = 15.0
_APPEAR_SECONDS = 180.0
_API_ATTEMPTS = 4
_MAX_ZIP_BYTES = 1_000_000
_MAX_JSON_BYTES = 2_000_000

T = TypeVar("T")


class SkippedCell(Frozen):
    cell: int = Field(ge=0)
    reason: str = Field(max_length=300)


class NotebookResult(Frozen):
    """One notebook in the artifact. Mirrors ``run_lessons.py``."""

    path: str = Field(max_length=500)
    outcome: RunOutcome
    failed_cell: int | None = Field(default=None, ge=0)
    error_type: str | None = Field(default=None, max_length=200)
    error: str | None = Field(default=None, max_length=2000)
    skipped: tuple[SkippedCell, ...] = Field(default=(), max_length=500)
    untested: tuple[str, ...] = Field(default=(), max_length=50)
    seconds: float = Field(ge=0)
    packages: dict[str, str] = Field(default_factory=dict, max_length=200)


class RunResults(Frozen):
    """The result file. Version 2 is version 1 with the results of the claim tests."""

    schema_version: Literal[1, 2]
    head_sha: str = Field(max_length=64)
    notebooks: tuple[NotebookResult, ...] = Field(max_length=200)
    claim_tests: ClaimTestReport | None = None

    @model_validator(mode="after")
    def _only_version_2_has_claim_tests(self) -> Self:
        if self.schema_version == 1 and self.claim_tests is not None:
            raise ValueError("version 1 has no claim tests")
        return self


class _BadArtifactError(Exception):
    """The artifact cannot be trusted; the run counts as failed."""


async def _call(function: Callable[[], T], sleep: Callable[[float], Awaitable[None]]) -> T:
    """Run a blocking PyGithub call, retrying short outages."""
    for attempt in range(1, _API_ATTEMPTS + 1):
        try:
            return await asyncio.to_thread(function)
        except (GithubException, requests.RequestException, httpx.HTTPError) as exc:
            if attempt == _API_ATTEMPTS:
                raise LessonStoppedError(redact(f"GitHub request failed: {exc}")) from exc
            log.warning("runner.github_retry", attempt=attempt)
            await sleep(_POLL_SECONDS)
    raise AssertionError("unreachable")


def _find_run(repo: Repository, head_sha: str) -> WorkflowRun | None:
    runs = [
        run
        for run in repo.get_workflow_runs(head_sha=head_sha)
        if run.path == WORKFLOW_PATH
        and run.event == "pull_request"
        and run.head_sha == head_sha
        # Anyone can open a pull request from a fork at the same commit.
        and run.head_repository.full_name == repo.full_name
    ]
    return max(runs, key=lambda run: run.id, default=None)


async def wait_for_run(
    repo: Repository,
    head_sha: str,
    path: str,
    deadline: float,
    clock: Callable[[], float],
    sleep: Callable[[float], Awaitable[None]],
    transport: httpx.BaseTransport | None = None,
    has_claim_tests: bool = False,
) -> ExecutionReport:
    """The result for notebook *path* at commit *head_sha*.

    *deadline* is a value of *clock*. *transport* replaces the network in tests.
    With *has_claim_tests*, their results are read too, and never change the outcome.
    """
    appear_by = clock() + _APPEAR_SECONDS
    run: WorkflowRun | None = None
    while True:
        run = await _call(lambda: _find_run(repo, head_sha), sleep)
        if run is not None and run.status == "completed":
            break
        limit = deadline if run is not None else min(deadline, appear_by)
        if clock() >= limit:
            return _timed_out(run, deadline <= clock())
        await sleep(max(min(_POLL_SECONDS, limit - clock()), 1.0))
    report = await _call(lambda: _report(repo, run, head_sha, path, transport), sleep)
    if not has_claim_tests or report.outcome in (RunOutcome.FAILED, RunOutcome.TIMED_OUT):
        return report
    found = await asyncio.to_thread(_claim_tests, repo, run, head_sha, path, transport)
    return report.model_copy(update={"claim_tests": found})


def _claim_tests(
    repo: Repository,
    run: WorkflowRun,
    head_sha: str,
    path: str,
    transport: httpx.BaseTransport | None,
) -> ClaimTestReport:
    """What the claim tests found. Every problem is a reason, never an error (FR-14)."""
    try:
        if not any(a.name == CLAIM_ARTIFACT_NAME for a in run.get_artifacts()):
            reason = "the run has no claim results; the runner may be old, or was stopped"
            return ClaimTestReport(reason=reason)
        results = _read_results(repo, _find_artifact(run, CLAIM_ARTIFACT_NAME), transport)
        found = results.claim_tests
        if results.head_sha != head_sha or [n.path for n in results.notebooks] != [path]:
            raise _BadArtifactError("the claim results are for something else")
        if found is None or len({r.id for r in found.results}) != len(found.results):
            raise _BadArtifactError("the claim results are missing or contradict each other")
    except (_BadArtifactError, LessonStoppedError) as exc:
        reason = _clean(str(exc))[:300]
    except (GithubException, requests.RequestException, httpx.HTTPError) as exc:
        reason = f"the claim results could not be downloaded ({type(exc).__name__})"
    else:
        cleaned = [r.model_copy(update={"detail": _clean(r.detail)}) for r in found.results]
        return ClaimTestReport(reason=_clean(found.reason), results=tuple(cleaned))
    log.warning("runner.no_claim_results", run_id=run.id, reason=reason)
    return ClaimTestReport(reason=reason)


def _timed_out(run: WorkflowRun | None, deadline_passed: bool) -> ExecutionReport:
    if run is None and not deadline_passed:
        reason = "no workflow run appeared within 3 minutes; is run-lessons.yml installed?"
    else:
        reason = "the notebook run did not finish within the time limit"
    url = run.html_url if run is not None else None
    return ExecutionReport(outcome=RunOutcome.TIMED_OUT, run_url=url, error=reason)


def _report(
    repo: Repository,
    run: WorkflowRun,
    head_sha: str,
    path: str,
    transport: httpx.BaseTransport | None,
) -> ExecutionReport:
    if run.conclusion not in ("success", "failure"):
        timed_out = run.conclusion == "timed_out"
        return ExecutionReport(
            outcome=RunOutcome.TIMED_OUT if timed_out else RunOutcome.FAILED,
            run_url=run.html_url,
            error=f"the workflow run ended as {run.conclusion}",
        )
    try:
        results = _read_results(repo, _find_artifact(run), transport)
        entry = _entry_for(results, run.conclusion, head_sha, path)
    except _BadArtifactError as exc:
        log.warning("runner.bad_artifact", run_id=run.id, reason=str(exc))
        return ExecutionReport(outcome=RunOutcome.FAILED, run_url=run.html_url, error=str(exc))
    return _to_report(entry, run.html_url)


def _find_artifact(run: WorkflowRun, name: str = ARTIFACT_NAME) -> Artifact:
    matches = [a for a in run.get_artifacts() if a.name == name]
    if not matches:
        raise _BadArtifactError("the run produced no results artifact")
    artifact = max(matches, key=lambda a: a.id)
    if artifact.expired or artifact.size_in_bytes > _MAX_ZIP_BYTES:
        raise _BadArtifactError("the results artifact has expired or is too large")
    return artifact


def _download(repo: Repository, url: str, transport: httpx.BaseTransport | None) -> bytes:
    """Fetch the artifact without sending our token to the storage host.

    PyGithub has no artifact download, and its ``getStream`` buffers the whole
    body, so it is only used to obtain the signed redirect URL.
    """
    status, headers, _ = repo.requester.requestJson("GET", url)
    location = headers.get("location", "")
    if status != 302 or not location.startswith("https://"):
        raise LessonStoppedError(f"artifact download was not redirected (HTTP {status})")
    data = bytearray()
    with httpx.Client(transport=transport, timeout=30, follow_redirects=False) as client:
        with client.stream("GET", location) as response:
            if response.status_code != 200:
                # The signed URL is a credential, so it is not put in the message.
                raise LessonStoppedError(f"artifact storage answered {response.status_code}")
            for chunk in response.iter_bytes(64_000):
                data += chunk
                if len(data) > _MAX_ZIP_BYTES:
                    raise _BadArtifactError("the results artifact is too large")
    return bytes(data)


def _read_results(
    repo: Repository, artifact: Artifact, transport: httpx.BaseTransport | None
) -> RunResults:
    blob = _download(repo, artifact.archive_download_url, transport)
    try:
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            if archive.namelist() != [_RESULT_FILE]:
                raise _BadArtifactError("the artifact holds unexpected files")
            with archive.open(_RESULT_FILE) as member:
                raw = member.read(_MAX_JSON_BYTES + 1)
        if len(raw) > _MAX_JSON_BYTES:
            raise _BadArtifactError("the results file is too large")
        return RunResults.model_validate(json.loads(raw))
    except ValidationError as exc:
        raise _BadArtifactError("the results file does not match the schema") from exc
    except (zipfile.BadZipFile, ValueError, RecursionError, NotImplementedError) as exc:
        raise _BadArtifactError("the results artifact could not be read") from exc


def _is_consistent(entry: NotebookResult) -> bool:
    if entry.outcome is RunOutcome.PASSED:
        return entry.failed_cell is None and not (entry.skipped or entry.untested or entry.error)
    return True


def _entry_for(results: RunResults, conclusion: str, head_sha: str, path: str) -> NotebookResult:
    if results.head_sha != head_sha:
        raise _BadArtifactError("the results are for a different commit")
    if [n.path for n in results.notebooks] != [path]:
        # Our pull request changes one notebook. An extra entry could hide its result.
        raise _BadArtifactError("the results do not list exactly this notebook")
    entry = results.notebooks[0]
    bad = {RunOutcome.FAILED, RunOutcome.TIMED_OUT}
    if (entry.outcome in bad) != (conclusion == "failure") or not _is_consistent(entry):
        raise _BadArtifactError(f"the results disagree with the run's conclusion ({conclusion})")
    absent = sorted(name for name, version in entry.packages.items() if version == "not installed")
    if absent and entry.outcome not in bad:
        raise _BadArtifactError(f"packages that do not install: {', '.join(absent)[:200]}")
    return entry


def _clean(text: str) -> str:
    return redact("".join(c for c in text if c.isprintable() or c == "\n"))[:2000]


def _to_report(entry: NotebookResult, run_url: str) -> ExecutionReport:
    error = entry.error
    if error and entry.error_type:
        error = f"{entry.error_type}: {error}"
    if entry.outcome is RunOutcome.NOT_FULLY_TESTED:
        reasons = [f"cell {s.cell}: {s.reason}" for s in entry.skipped]
        error = "\n".join([*reasons, *entry.untested])
    return ExecutionReport(
        outcome=entry.outcome,
        run_url=run_url,
        failed_cell=entry.failed_cell,
        error=_clean(error) if error else None,
        skipped_cells=tuple(s.cell for s in entry.skipped),
    )

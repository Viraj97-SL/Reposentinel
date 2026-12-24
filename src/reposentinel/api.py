"""Approval webhook and (authenticated) monitoring API.

``/health``, ``/approve`` and ``/decide`` are public; everything else exposes run data and
requires ``Authorization: Bearer $API_AUTH_TOKEN``.
"""

import asyncio
import ipaddress
import os
import secrets
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from html import escape
from typing import Annotated, Any, NamedTuple
from urllib.parse import parse_qs

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Path, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.middleware.base import RequestResponseEndpoint

from reposentinel.config.settings import get_settings
from reposentinel.lessons.lesson_plan import (
    MAX_NOTE_CHARS,
    OwnerNoteError,
    PlanStatus,
    clean_note,
)
from reposentinel.schemas.core import ApprovalStatus
from reposentinel.services.key_check import KEY_CHECK_WORKFLOW
from reposentinel.services.lesson_memory import RULE_KIND, Decision, LessonMemory
from reposentinel.services.lesson_plans import NARROW, PLAN_KIND, PLAN_WORKFLOW
from reposentinel.services.memory_store import MemoryStore
from reposentinel.services.startup_report import report_publish_failure
from reposentinel.services.state_store import StateStore
from reposentinel.utils.logging import configure_logging, get_logger
from reposentinel.utils.redact import register_secrets

log = get_logger(__name__)

_db_url = os.environ["DATABASE_URL"]

_ACTIONS = {"approve": ApprovalStatus.APPROVED, "reject": ApprovalStatus.REJECTED}
_AGENTS = ("repo_analyst", "content_scout", "synthesis_engine", "qa_validator", "publisher")
# Room for the longest note: a character can take nine bytes in a form.
_MAX_FORM_BYTES = 4096
_RATE_LIMIT = 60
_RATE_WINDOW_SECONDS = 60.0
_MAX_TRACKED_CLIENTS = 10_000
_SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
        "base-uri 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",  # approval tokens live in the URL
    "Cache-Control": "no-store",
    "Strict-Transport-Security": "max-age=31536000",
}


class RateLimiter:
    """Fixed-window, per-client, in-process limiter (the API is one process)."""

    def __init__(self, limit: int, window: float) -> None:
        self._limit = limit
        self._window = window
        self._hits: OrderedDict[str, tuple[float, int]] = OrderedDict()

    def allow(self, client: str) -> bool:
        now = time.monotonic()
        started, count = self._hits.pop(client, (now, 0))
        if now - started >= self._window:
            started, count = now, 0
        self._hits[client] = (started, count + 1)
        if len(self._hits) > _MAX_TRACKED_CLIENTS:
            self._hits.popitem(last=False)
        return count < self._limit


def _client_key(request: Request) -> str:
    """Rate-limit bucket. Railway's edge sets X-Real-IP; the peer is its proxy."""
    peer = request.client.host if request.client else ""
    try:
        address = ipaddress.ip_address(request.headers.get("x-real-ip", peer))
    except ValueError:
        return "unknown"
    # One IPv6 customer controls a whole /64.
    return (
        str(ipaddress.ip_network((address, 64), strict=False))
        if address.version == 6
        else str(address)
    )


rate_limiter = RateLimiter(_RATE_LIMIT, _RATE_WINDOW_SECONDS)


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Ensure all DB tables exist when the API process starts."""
    configure_logging()
    register_secrets(get_settings().secret_values())
    store = StateStore(_db_url)
    try:
        store.connect()
        store.initialise_schema()
    finally:
        store.close()
    yield


# Interactive docs are off: they would publish the API surface to anyone.
app = FastAPI(
    title="RepoSentinel API",
    version="2.1.0",
    lifespan=_lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


@app.middleware("http")
async def _harden(request: Request, call_next: RequestResponseEndpoint) -> Response:
    if rate_limiter.allow(_client_key(request)):
        response = await call_next(request)
    else:
        response = JSONResponse({"detail": "Too many requests"}, status_code=429)
    for name, value in _SECURITY_HEADERS.items():
        response.headers[name] = value
    return response


@app.exception_handler(Exception)
async def _unhandled(_request: Request, exc: Exception) -> JSONResponse:
    """Log the detail server-side; never echo internals to the caller."""
    log.error("api.unhandled_error", error=f"{type(exc).__name__}: {exc}")
    return JSONResponse({"detail": "Internal server error"}, status_code=500)


# ---------------------------------------------------------------------------
# Dependencies
# ---------------------------------------------------------------------------


# One store (= one connection) per request. A module-level store shared by
# FastAPI's worker threads let one request close another's connection
# mid-query, which surfaced as random 500s under concurrent load.
def get_store() -> Iterator[StateStore]:
    store = StateStore(_db_url)
    try:
        yield store
    finally:
        store.close()


def get_memory() -> Iterator[MemoryStore]:
    memory = MemoryStore(_db_url)
    try:
        yield memory
    finally:
        memory.close()


_bearer = HTTPBearer(auto_error=False)


def require_auth(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> None:
    expected = get_settings().api_auth_token
    if not expected:
        # Fail closed: forgetting to configure a token must not mean "public".
        raise HTTPException(
            status_code=503, detail="Monitoring API disabled: API_AUTH_TOKEN not set"
        )
    supplied = credentials.credentials if credentials else ""
    if not secrets.compare_digest(supplied.encode(), expected.encode()):
        raise HTTPException(
            status_code=401, detail="Unauthorized", headers={"WWW-Authenticate": "Bearer"}
        )


Store = Annotated[StateStore, Depends(get_store)]
Memory = Annotated[MemoryStore, Depends(get_memory)]


def get_lesson_memory(store: Store) -> LessonMemory:
    return LessonMemory(store)


Lessons = Annotated[LessonMemory, Depends(get_lesson_memory)]
Limit = Annotated[int, Query(ge=1, le=100)]
_protected = [Depends(require_auth)]


def _jsonable(row: dict[str, Any]) -> dict[str, Any]:
    return {k: v.isoformat() if hasattr(v, "isoformat") else v for k, v in row.items()}


# ---------------------------------------------------------------------------
# Approval flow
# ---------------------------------------------------------------------------


def _run_publish(run_id: str) -> None:
    """Load saved validation data for *run_id* and run only the publisher step."""
    from reposentinel.agents.orchestrator import Orchestrator

    try:
        asyncio.run(Orchestrator().publish_approved_run(run_id))
    except Exception as exc:
        # The human already saw "approved"; a silent failure here would leave
        # them waiting for a PR that never arrives.
        report_publish_failure(get_settings(), run_id, f"{type(exc).__name__}: {exc}")


def _page(title: str, body: str) -> str:
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{title}</title></head>"
        '<body style="font-family:Arial,sans-serif;text-align:center;padding:50px">'
        f"<h1>{title}</h1>{body}</body></html>"
    )


def _parse_action(action: str) -> ApprovalStatus:
    if action not in _ACTIONS:
        raise HTTPException(status_code=400, detail="Invalid action")
    return _ACTIONS[action]


@app.get("/approve", response_class=HTMLResponse)
def confirm_decision(token: str, action: str, store: Store) -> str:
    """Show a confirmation page. Deliberately changes nothing.

    Mail scanners and link previews issue GETs for every URL in an email, so
    a GET that published would let a spam filter approve a run.
    """
    status = _parse_action(action)
    if not store.is_token_pending(token, status):
        raise HTTPException(status_code=404, detail="Link is invalid, expired or already used.")
    return _page(
        f"{action.capitalize()} this update?",
        '<form method="post" action="/approve">'
        f'<input type="hidden" name="token" value="{escape(token, quote=True)}">'
        f'<input type="hidden" name="action" value="{action}">'
        f'<button type="submit" style="font-size:18px;padding:12px 28px">Confirm {action}</button>'
        "</form>",
    )


class _Form(NamedTuple):
    token: str
    action: str
    note: str


async def _decision_form(request: Request) -> _Form:
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > _MAX_FORM_BYTES:
            raise HTTPException(status_code=413, detail="Request too large")
    form = parse_qs(body.decode("utf-8", errors="replace"))
    return _Form(*(form.get(name, [""])[0] for name in _Form._fields))


@app.post("/approve", response_class=HTMLResponse)
def record_decision(
    form: Annotated[_Form, Depends(_decision_form)],
    store: Store,
    background_tasks: BackgroundTasks,
) -> str:
    token, action = form.token, form.action
    status = _parse_action(action)
    run_id = store.consume_approval_token(token, status, f"{action.capitalize()} via email link")
    if not run_id:
        raise HTTPException(status_code=404, detail="Link is invalid, expired or already used.")
    if status is ApprovalStatus.APPROVED:
        background_tasks.add_task(_run_publish, run_id)
        return _page("Successfully Approved", "<p>RepoSentinel is creating the pull request.</p>")
    return _page("Successfully Rejected", "<p>Nothing will be published for this run.</p>")


# ---------------------------------------------------------------------------
# Decision links (SPEC-006, FR-4)
# ---------------------------------------------------------------------------

_DEAD_LINK = "Link is invalid, expired or already used."


def _describe(decision: Decision, lessons: LessonMemory) -> str | None:
    """What is decided, as HTML. None if there is nothing left to decide."""
    shown: tuple[tuple[str, str], ...] = ()
    if decision.kind == RULE_KIND:
        rule = lessons.get_rule(int(decision.subject))
        shown = rule.shown() if rule and rule.status == "proposed" else ()
    elif decision.kind == PLAN_KIND:
        plan = lessons.get_plan(int(decision.subject))
        shown = plan.shown() if plan and plan.status is PlanStatus.PROPOSED else ()
    lines = [f"<p><strong>{escape(name)}:</strong> {escape(value)}</p>" for name, value in shown]
    return "".join(lines) or None


def _note_field(decision: Decision) -> str:
    """Where the owner writes how to narrow a plan. No other decision takes a note."""
    if (decision.kind, decision.action) != (PLAN_KIND, NARROW):
        return ""
    return (
        '<p><label for="note">Which part do you want?</label></p>'
        f'<p><textarea id="note" name="note" rows="4" cols="50" maxlength="{MAX_NOTE_CHARS}" '
        "required></textarea></p>"
        "<p>Write nothing private: the lesson and its pull request are public.</p>"
    )


@app.get("/decide", response_class=HTMLResponse)
def confirm_link(token: str, lessons: Lessons) -> str:
    """Show what the link decides. Changes nothing, because mail scanners open links."""
    decision = lessons.open_decision(token)
    details = _describe(decision, lessons) if decision else None
    if decision is None or details is None:
        raise HTTPException(status_code=404, detail=_DEAD_LINK)
    action = escape(decision.action)
    return _page(
        f"{action.capitalize()} this {escape(decision.kind)}?",
        f'{details}<form method="post" action="/decide">'
        f'<input type="hidden" name="token" value="{escape(token, quote=True)}">'
        f"{_note_field(decision)}"
        f'<button type="submit" style="font-size:18px;padding:12px 28px">Confirm {action}</button>'
        "</form>",
    )


@app.post("/decide", response_class=HTMLResponse)
def record_link(form: Annotated[_Form, Depends(_decision_form)], lessons: Lessons) -> str:
    """The stored token says what is decided. Besides it, only the owner's note is read."""
    try:
        note = clean_note(form.note)
        decision = lessons.decide(form.token, note) if note else lessons.decide(form.token)
    except OwnerNoteError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if decision is None:
        raise HTTPException(status_code=404, detail=_DEAD_LINK)
    return _page("Recorded", f"<p>Your answer was: {escape(decision.action)}.</p>")


@app.get("/rules", dependencies=_protected)
def list_rules(
    lessons: Lessons, limit: Limit = 100, offset: Annotated[int, Query(ge=0)] = 0
) -> dict[str, Any]:
    """Rules learned from corrections, newest first, with how often each was repeated."""
    rules = [rule.model_dump(mode="json") for rule in lessons.list_rules(limit, offset)]
    return {"rules": rules, "limit": limit, "offset": offset}


@app.post("/rules/{rule_id}/retire", dependencies=_protected)
def retire_rule(
    rule_id: Annotated[int, Path(ge=1, le=2_147_483_647)], lessons: Lessons
) -> dict[str, Any]:
    if not lessons.retire_rule(rule_id):
        raise HTTPException(status_code=404, detail="No active rule with this number")
    return {"id": rule_id, "status": "retired"}


# ---------------------------------------------------------------------------
# Monitoring
# ---------------------------------------------------------------------------


def _is_midweek(run: dict[str, Any]) -> bool:
    """A key check or a lesson plan, not a run that writes a lesson."""
    snapshot = run.get("config_snapshot")
    midweek = (KEY_CHECK_WORKFLOW, PLAN_WORKFLOW)
    return isinstance(snapshot, dict) and snapshot.get("workflow") in midweek


@app.get("/health")
def health(store: Store) -> dict[str, Any]:
    """Public liveness check: DB connectivity and last run status only."""
    try:
        recent = store.list_recent_runs(limit=10)
    except Exception as exc:
        log.error("api.health_db_unreachable", error=str(exc))
        raise HTTPException(status_code=503, detail="Database unreachable") from exc
    # A key check or plan that passed on Wednesday must not hide a run that failed on Sunday.
    runs = [r for r in recent if not _is_midweek(r)]
    return {"status": "ok", "last_run_status": runs[0]["status"] if runs else "no_runs"}


@app.get("/metrics", dependencies=_protected)
def metrics(memory: Memory, limit: Limit = 20) -> list[dict[str, Any]]:
    """Return KPIs for the last N completed runs (quality score, timing, file counts)."""
    return [_jsonable(row) for row in memory.get_historical_quality(limit=limit)]


@app.get("/runs", dependencies=_protected)
def list_runs(
    store: Store, limit: Limit = 20, offset: Annotated[int, Query(ge=0)] = 0
) -> dict[str, Any]:
    """Paginated list of pipeline runs with status."""
    rows = store.list_recent_runs(limit=limit, offset=offset)
    verdicts = store.get_verdicts_for_runs([r["run_id"] for r in rows])
    runs = [{**_jsonable(r), "health_verdict": verdicts.get(r["run_id"])} for r in rows]
    return {"runs": runs, "limit": limit, "offset": offset}


@app.get("/runs/{run_id}", dependencies=_protected)
def get_run(run_id: str, store: Store) -> dict[str, Any]:
    """Full detail for a single run including per-agent outputs."""
    run = store.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    outputs = {agent: store.get_agent_output(run_id, agent) for agent in _AGENTS}
    return {
        "run": _jsonable(run),
        "agent_outputs": {agent: out for agent, out in outputs.items() if out is not None},
    }


@app.get("/runs/{run_id}/health", dependencies=_protected)
def get_run_health(run_id: str, store: Store) -> dict[str, Any]:
    """Health verdict + signals for a single run -- e.g. a source that
    returned zero results or an LLM response that fell back to a default,
    surfaced explicitly instead of requiring a log dive to notice a run
    that "succeeded" while quietly under-performing.
    """
    health_row = store.get_run_health(run_id)
    if not health_row:
        raise HTTPException(status_code=404, detail="No health record for this run")
    return _jsonable(health_row)


@app.get("/knowledge", dependencies=_protected)
def get_knowledge(memory: Memory) -> dict[str, Any]:
    """Current repo knowledge state: all topics with quality scores and coverage dates."""
    rows = [_jsonable(row) for row in memory.get_all_knowledge()]
    return {
        "topics": rows,
        "source_quality": memory.get_source_quality(),
        "total_topics": len(rows),
    }

"""Every model call of a lesson run, stored so that a verdict can be replayed (SPEC-005, FR-8).

A thread with its own connection does the writing. The database can therefore neither hold
up the lesson nor share a transaction with it, and a call that is cancelled is still stored.
"""

from __future__ import annotations

import itertools
import json
import queue
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import psycopg2
import psycopg2.extensions

from reposentinel.schemas.core import LLMUsage
from reposentinel.utils.logging import get_logger
from reposentinel.utils.redact import redact

log = get_logger(__name__)

RETENTION_DAYS = 90
# The longest review prompt is about half of this. It bounds a row at about 1 MB.
MAX_TEXT_CHARS = 250_000
_FINISH_SECONDS = 30.0
_MAX_ERROR_CHARS = 300

TABLES = ("lesson_calls", "lesson_drafts")
DDL = """
-- One row per model call of a lesson run. Text is redacted; cut_json holds the full
-- length of each text that was cut.
CREATE TABLE IF NOT EXISTS lesson_calls (
    run_id            VARCHAR(36) REFERENCES pipeline_runs(run_id) ON DELETE CASCADE,
    call_number       INTEGER     NOT NULL,
    step              TEXT        NOT NULL,
    prompt            TEXT        NOT NULL,
    input             TEXT        NOT NULL,
    answer            TEXT        NOT NULL,
    failure           TEXT,
    model             TEXT        NOT NULL,
    code_version      TEXT        NOT NULL,
    prompt_tokens     INTEGER     NOT NULL,
    completion_tokens INTEGER     NOT NULL,
    total_tokens      INTEGER     NOT NULL,
    cost_usd          DOUBLE PRECISION NOT NULL,
    cut_json          JSONB       NOT NULL,
    created_at        TIMESTAMP   NOT NULL DEFAULT NOW(),
    PRIMARY KEY (run_id, call_number)
);

-- Every version of a lesson that was turned down, whole. No single call holds it.
CREATE TABLE IF NOT EXISTS lesson_drafts (
    run_id       VARCHAR(36) REFERENCES pipeline_runs(run_id) ON DELETE CASCADE,
    draft_number INTEGER     NOT NULL,
    path         TEXT        NOT NULL,
    reason       TEXT        NOT NULL,
    content      TEXT        NOT NULL,
    code_version TEXT        NOT NULL,
    cut_json     JSONB       NOT NULL,
    created_at   TIMESTAMP   NOT NULL DEFAULT NOW(),
    PRIMARY KEY (run_id, draft_number)
);
"""

# A write that is repeated after a lost connection may already have arrived.
_INSERT_CALL = """
    INSERT INTO lesson_calls
        (step, prompt, input, answer, failure, model, cut_json, run_id, call_number,
         code_version, prompt_tokens, completion_tokens, total_tokens, cost_usd)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    ON CONFLICT DO NOTHING
"""
_INSERT_DRAFT = """
    INSERT INTO lesson_drafts
        (path, reason, content, cut_json, run_id, draft_number, code_version)
    VALUES (%s, %s, %s, %s, %s, %s, %s)
    ON CONFLICT DO NOTHING
"""


@dataclass(frozen=True)
class ModelCall:
    """One request to the model, answered or not."""

    step: str
    prompt: str
    input: str
    model: str
    answer: str = ""
    failure: str | None = None
    usage: LLMUsage = field(default_factory=LLMUsage)


@dataclass(frozen=True)
class _Record:
    sql: str
    # Untrusted text by name, in the order of the statement.
    texts: dict[str, str | None]
    values: tuple[Any, ...]


def delete_old_calls(cur: psycopg2.extensions.cursor) -> None:
    """Remove calls and drafts that outlive their run's own clean-up."""
    for sql in (
        "DELETE FROM lesson_calls WHERE created_at < NOW() - make_interval(days => %s)",
        "DELETE FROM lesson_drafts WHERE created_at < NOW() - make_interval(days => %s)",
    ):
        cur.execute(sql, (RETENTION_DAYS,))


def _storable(texts: dict[str, str | None]) -> tuple[list[str | None], str]:
    """The texts without secrets and within the limit, and the lengths of those cut."""
    # Redacted first: half a secret would no longer be recognised.
    clean = {name: None if text is None else redact(text) for name, text in texts.items()}
    cut = {name: len(t) for name, t in clean.items() if t is not None and len(t) > MAX_TEXT_CHARS}
    stored = [None if t is None else _encodable(t[:MAX_TEXT_CHARS]) for t in clean.values()]
    return stored, json.dumps(cut)


def _encodable(text: str) -> str:
    """Postgres refuses NUL characters and half surrogate pairs."""
    return text.replace("\x00", "?").encode("utf-8", "replace").decode("utf-8")


def _execute(connection: psycopg2.extensions.connection, sql: str, values: tuple[Any, ...]) -> None:
    with connection.cursor() as cur:
        cur.execute(sql, values)


class LessonCallLog:
    """Stores the calls and rejected drafts of one run. Adding one never raises or waits."""

    def __init__(
        self,
        run_id: str,
        code_version: str,
        connect: Callable[[], psycopg2.extensions.connection],
    ) -> None:
        self._run_id = run_id
        self._code_version = code_version
        self._connect = connect
        self._connection: psycopg2.extensions.connection | None = None
        self._records: queue.SimpleQueue[_Record | None] = queue.SimpleQueue()
        self._call_numbers = itertools.count(1)
        self._draft_numbers = itertools.count(1)
        self._added = 0
        self._handled = 0
        self._failures: list[str] = []
        self._thread: threading.Thread | None = None
        self._is_finished = False

    def add_call(self, call: ModelCall) -> None:
        usage = call.usage
        texts = {
            "step": call.step,
            "prompt": call.prompt,
            "input": call.input,
            "answer": call.answer,
            "failure": call.failure,
            "model": call.model,
        }
        numbers = (usage.prompt_tokens, usage.completion_tokens, usage.total_tokens, usage.cost_usd)
        key = (self._run_id, next(self._call_numbers), self._code_version)
        self._add(_Record(_INSERT_CALL, texts, (*key, *numbers)))

    def add_rejected_draft(self, path: str, content: str, reason: str) -> None:
        texts: dict[str, str | None] = {"path": path, "reason": reason, "content": content}
        key = (self._run_id, next(self._draft_numbers), self._code_version)
        self._add(_Record(_INSERT_DRAFT, texts, key))

    def finish(self, timeout: float = _FINISH_SECONDS) -> list[str]:
        """Wait for the last writes. Returns what went wrong and was not returned before."""
        if self._thread is not None and not self._is_finished:
            self._records.put(None)
            self._thread.join(timeout)
            if self._thread.is_alive():
                left = self._added - self._handled
                self._failures.append(f"{left} records were not stored within {timeout:g} s")
        self._is_finished = True
        failures, self._failures = self._failures, []
        return failures

    def _add(self, record: _Record) -> None:
        if self._is_finished:
            self._fail("a record came after the end of the run")
            return
        self._added += 1
        self._records.put(record)
        if self._thread is None:
            # A daemon: a database that hangs must not keep the finished job alive.
            thread = threading.Thread(target=self._write_all, name="lesson-calls", daemon=True)
            try:
                thread.start()
            except RuntimeError as exc:
                self._fail(f"the writer could not start: {exc}")
                return
            self._thread = thread

    def _fail(self, problem: str) -> None:
        self._failures.append(problem)
        log.error("lesson_calls.not_stored", error=problem)

    def _write_all(self) -> None:
        while (record := self._records.get()) is not None:
            try:
                self._write(record)
            except Exception as exc:
                self._fail(f"{type(exc).__name__}: {str(exc).strip()[:_MAX_ERROR_CHARS]}")
            self._handled += 1
        self._disconnect()

    def _write(self, record: _Record) -> None:
        texts, cut = _storable(record.texts)
        values = (*texts, cut, *record.values)
        if self._connection is not None:
            try:
                _execute(self._connection, record.sql, values)
                return
            except (psycopg2.OperationalError, psycopg2.InterfaceError) as exc:
                # The run can wait on GitHub for so long that the connection is dropped.
                log.warning("lesson_calls.reconnecting", error=str(exc)[:_MAX_ERROR_CHARS])
                self._disconnect()
        self._connection = self._connect()
        self._connection.autocommit = True
        _execute(self._connection, record.sql, values)

    def _disconnect(self) -> None:
        connection, self._connection = self._connection, None
        if connection is None:
            return
        try:
            connection.close()
        except psycopg2.Error as exc:
            log.warning("lesson_calls.close_failed", error=str(exc)[:_MAX_ERROR_CHARS])

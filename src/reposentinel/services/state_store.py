"""PostgreSQL-backed state store for pipeline runs, agent outputs, and approval tokens."""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any

import psycopg2
import psycopg2.extras

from reposentinel.schemas.core import ApprovalStatus, PipelineStatus
from reposentinel.services import lesson_calls
from reposentinel.services.lesson_checks_schema import LESSON_CHECKS_DDL
from reposentinel.services.lesson_memory_schema import LESSON_MEMORY_DDL
from reposentinel.services.lesson_plans_schema import LESSON_PLANS_DDL
from reposentinel.utils.logging import get_logger
from reposentinel.utils.redact import redact, redact_value

log = get_logger(__name__)

# Tables that carry a run_id FK back to pipeline_runs. Kept in one place so the
# CASCADE migration and any future child table both stay consistent.
_RUN_ID_CHILD_TABLES = (
    "agent_outputs",
    "approval_tokens",
    "content_inventory_cache",
    "topic_history",
    "run_metrics",
    "run_health",
    "lesson_runs",
    "lesson_progress",
    *lesson_calls.TABLES,
)

_RUN_SURELY_OVER_HOURS = 3
_CONNECT_ATTEMPTS = 4
_CONNECT_TIMEOUT_SECONDS = 10
# A repository URL in SQL, without a trailing slash or ".git", as _repo_key makes it.
_STORED_REPO = r"lower(regexp_replace(r.config_snapshot->>'repo_url', '(\.git)?/*$', ''))"
# Notice a dropped connection within a minute: a run can wait on GitHub for a long time.
_KEEPALIVE = {
    "keepalives": 1,
    "keepalives_idle": 30,
    "keepalives_interval": 10,
    "keepalives_count": 3,
}


def connect_with_retry(database_url: str) -> psycopg2.extensions.connection:
    """Connect, riding out a database that is still waking up.

    Railway may start the cron container before Postgres accepts connections.
    """
    for attempt in range(1, _CONNECT_ATTEMPTS + 1):
        try:
            return psycopg2.connect(
                database_url, connect_timeout=_CONNECT_TIMEOUT_SECONDS, **_KEEPALIVE
            )
        except psycopg2.OperationalError as exc:
            if attempt == _CONNECT_ATTEMPTS:
                raise
            log.warning("db.connect_retry", attempt=attempt, error=str(exc))
            time.sleep(2**attempt)
    raise AssertionError("unreachable")


def hash_token(token: str) -> str:
    """Approval tokens are stored hashed, so a DB leak cannot approve a run."""
    return hashlib.sha256(token.encode()).hexdigest()


_DDL = """
CREATE TABLE IF NOT EXISTS pipeline_runs (
    run_id          VARCHAR(36)  PRIMARY KEY,
    trigger_time    TIMESTAMP    NOT NULL,
    status          VARCHAR(50)  NOT NULL,
    current_agent   VARCHAR(100),
    config_snapshot JSONB,
    started_at      TIMESTAMP,
    completed_at    TIMESTAMP,
    error_log       TEXT
);

CREATE TABLE IF NOT EXISTS agent_outputs (
    output_id         SERIAL       PRIMARY KEY,
    run_id            VARCHAR(36)  REFERENCES pipeline_runs(run_id) ON DELETE CASCADE,
    agent_name        VARCHAR(100) NOT NULL,
    input_hash        VARCHAR(64),
    output_json       JSONB,
    created_at        TIMESTAMP    DEFAULT NOW(),
    execution_time_ms INTEGER,
    total_tokens      INTEGER      DEFAULT 0,
    cost_usd          DOUBLE PRECISION DEFAULT 0
);
ALTER TABLE agent_outputs ADD COLUMN IF NOT EXISTS total_tokens INTEGER DEFAULT 0;
ALTER TABLE agent_outputs ADD COLUMN IF NOT EXISTS cost_usd DOUBLE PRECISION DEFAULT 0;

CREATE TABLE IF NOT EXISTS approval_tokens (
    token_id     SERIAL      PRIMARY KEY,
    run_id       VARCHAR(36) REFERENCES pipeline_runs(run_id) ON DELETE CASCADE,
    token_hash   VARCHAR(64) UNIQUE NOT NULL,
    status       VARCHAR(20) DEFAULT 'pending',
    feedback     TEXT,
    expires_at   TIMESTAMP   NOT NULL,
    responded_at TIMESTAMP
);
-- Which decision this token may record. Rows from before this column existed
-- stay NULL and therefore match nothing (they are all past their TTL).
ALTER TABLE approval_tokens ADD COLUMN IF NOT EXISTS action VARCHAR(20);

CREATE TABLE IF NOT EXISTS content_inventory_cache (
    inventory_id   SERIAL      PRIMARY KEY,
    run_id         VARCHAR(36) REFERENCES pipeline_runs(run_id) ON DELETE CASCADE,
    repo_sha       VARCHAR(40),
    inventory_json JSONB,
    created_at     TIMESTAMP   DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS repo_knowledge (
    topic              VARCHAR(200) PRIMARY KEY,
    last_covered_at    TIMESTAMP,
    last_run_id        VARCHAR(36),
    best_quality_score FLOAT   DEFAULT 0,
    file_paths         JSONB   DEFAULT '[]',
    notes              TEXT    DEFAULT ''
);

CREATE TABLE IF NOT EXISTS topic_history (
    history_id    SERIAL      PRIMARY KEY,
    run_id        VARCHAR(36) REFERENCES pipeline_runs(run_id) ON DELETE CASCADE,
    topic         VARCHAR(200),
    file_path     TEXT,
    action        VARCHAR(20),
    quality_score FLOAT,
    created_at    TIMESTAMP   DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS source_quality (
    source          VARCHAR(50) PRIMARY KEY,
    total_used      INTEGER   DEFAULT 0,
    avg_relevance   FLOAT     DEFAULT 0.5,
    last_updated_at TIMESTAMP DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS run_metrics (
    run_id           VARCHAR(36) PRIMARY KEY REFERENCES pipeline_runs(run_id) ON DELETE CASCADE,
    quality_score    FLOAT,
    files_created    INTEGER   DEFAULT 0,
    files_updated    INTEGER   DEFAULT 0,
    topics_covered   JSONB     DEFAULT '[]',
    total_tokens     INTEGER   DEFAULT 0,
    cost_usd         DOUBLE PRECISION DEFAULT 0,
    agent_timings_ms JSONB     DEFAULT '{}',
    human_approved   BOOLEAN,
    recorded_at      TIMESTAMP DEFAULT NOW()
);
ALTER TABLE run_metrics ADD COLUMN IF NOT EXISTS cost_usd DOUBLE PRECISION DEFAULT 0;

-- Append-only forensic trail: every meaningful pipeline event, independent of
-- whether the agent-specific tables above ever get written. Cheap insurance
-- against silent data loss when an early-stage bug kills a run before it
-- reaches the normal write paths.
CREATE TABLE IF NOT EXISTS pipeline_events (
    event_id    SERIAL      PRIMARY KEY,
    run_id      VARCHAR(36) REFERENCES pipeline_runs(run_id) ON DELETE CASCADE,
    event       VARCHAR(100) NOT NULL,
    detail_json JSONB       DEFAULT '{}',
    created_at  TIMESTAMP   DEFAULT NOW()
);

-- One row per run, written by post_run_analyst regardless of outcome. This
-- is what makes a "successful" run that actually returned zero YouTube
-- results, or silently fell back to a default plan, distinguishable from a
-- genuinely healthy one without reading raw logs.
CREATE TABLE IF NOT EXISTS run_health (
    run_id       VARCHAR(36) PRIMARY KEY REFERENCES pipeline_runs(run_id) ON DELETE CASCADE,
    verdict      VARCHAR(20) NOT NULL,
    signals_json JSONB       DEFAULT '[]',
    recorded_at  TIMESTAMP   DEFAULT NOW()
);

-- One row per lesson attempt of the v2 workflow, stopped ones included.
CREATE TABLE IF NOT EXISTS lesson_runs (
    lesson_id       SERIAL      PRIMARY KEY,
    run_id          VARCHAR(36) REFERENCES pipeline_runs(run_id) ON DELETE CASCADE,
    status          VARCHAR(20) NOT NULL,
    pr_number       INTEGER,
    work_order_json JSONB,
    sources_json    JSONB       DEFAULT '[]',
    review_json     JSONB,
    execution_json  JSONB,
    total_tokens    INTEGER     DEFAULT 0,
    cost_usd        DOUBLE PRECISION DEFAULT 0,
    error           TEXT,
    created_at      TIMESTAMP   DEFAULT NOW()
);
-- What a person did with the pull request, 'merged' or 'closed'. NULL until then.
ALTER TABLE lesson_runs ADD COLUMN IF NOT EXISTS pr_outcome VARCHAR(20);
ALTER TABLE lesson_runs ADD COLUMN IF NOT EXISTS pr_checked_at TIMESTAMP;

-- Finished steps of a lesson that has no pull request yet. Goes with its run.
CREATE TABLE IF NOT EXISTS lesson_progress (
    run_id     VARCHAR(36) PRIMARY KEY REFERENCES pipeline_runs(run_id) ON DELETE CASCADE,
    saved_json JSONB       NOT NULL,
    updated_at TIMESTAMP   DEFAULT NOW()
);
"""
_DDL += lesson_calls.DDL + LESSON_CHECKS_DDL + LESSON_PLANS_DDL

# One-time migration for databases created before run_id FKs had ON DELETE
# CASCADE. Without this, deleting an old pipeline_runs row that still has
# child rows raises a FK violation, aborts the connection's transaction, and
# (because nothing downstream calls ROLLBACK) silently breaks every later
# write in the same run — this is what caused weeks of empty tables.
_CASCADE_MIGRATION_TEMPLATE = """
DO $$
DECLARE
    tbl text;
    fk_name text;
BEGIN
    FOREACH tbl IN ARRAY ARRAY[{tables}]
    LOOP
        fk_name := tbl || '_run_id_fkey';
        IF EXISTS (
            SELECT 1 FROM pg_constraint
            WHERE conname = fk_name AND confdeltype != 'c'
        ) THEN
            EXECUTE format('ALTER TABLE %I DROP CONSTRAINT %I', tbl, fk_name);
            EXECUTE format(
                'ALTER TABLE %I ADD CONSTRAINT %I FOREIGN KEY (run_id) REFERENCES pipeline_runs(run_id) ON DELETE CASCADE',
                tbl, fk_name
            );
        END IF;
    END LOOP;
END $$;
"""
# {tables} is filled from _RUN_ID_CHILD_TABLES, a hardcoded module-level
# tuple of literal table names, never external/runtime data.
_CASCADE_MIGRATION = _CASCADE_MIGRATION_TEMPLATE.format(  # nosec B608
    tables=", ".join(f"'{t}'" for t in _RUN_ID_CHILD_TABLES)
)


def _repo_key(repo_url: str) -> str:
    return repo_url.rstrip("/").removesuffix(".git").lower()


class StateStore:
    """Thin wrapper around psycopg2 providing CRUD for the pipeline state tables."""

    def __init__(self, database_url: str) -> None:
        self._url = database_url
        self._conn: psycopg2.extensions.connection | None = None

    # ------------------------------------------------------------------
    # Connection management
    # ------------------------------------------------------------------

    def connect(self) -> None:
        self._conn = connect_with_retry(self._url)
        self._conn.autocommit = False
        log.info("state_store.connected", url=self._url.split("@")[-1])

    def close(self) -> None:
        if self._conn and not self._conn.closed:
            self._conn.close()
            log.info("state_store.disconnected")

    def _cursor(self) -> psycopg2.extensions.cursor:
        if not self._conn or self._conn.closed:
            self.connect()
        return self._conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)  # type: ignore[union-attr]

    @contextmanager
    def _cursor_tx(self) -> Iterator[psycopg2.extensions.cursor]:
        """Yield a cursor; commit on clean exit, roll back on any exception.

        Without an explicit rollback, a single failed statement (e.g. a FK
        violation) leaves the connection's transaction "aborted" — every
        later statement on that connection then fails with "current
        transaction is aborted, commands ignored until end of transaction
        block", silently breaking everything else the run tries to persist.
        """
        cur = self._cursor()
        try:
            yield cur
            self._conn.commit()  # type: ignore[union-attr]  # _cursor() connected it
        except Exception:
            if self._conn and not self._conn.closed:
                try:
                    self._conn.rollback()
                except Exception:
                    log.warning("state_store.rollback_failed")
            raise
        finally:
            cur.close()

    def initialise_schema(self) -> None:
        """Create tables if they do not exist yet, then bring older databases
        up to date (e.g. adding ON DELETE CASCADE to run_id foreign keys)."""
        with self._cursor_tx() as cur:
            cur.execute(_DDL)
            cur.execute(LESSON_MEMORY_DDL)
            cur.execute(_CASCADE_MIGRATION)
        log.info("state_store.schema_ready")

    # ------------------------------------------------------------------
    # Pipeline runs
    # ------------------------------------------------------------------

    def create_run(
        self,
        run_id: str,
        config_snapshot: dict[str, Any],
    ) -> None:
        sql = """
            INSERT INTO pipeline_runs (run_id, trigger_time, status, config_snapshot, started_at)
            VALUES (%s, NOW(), %s, %s, NOW())
            ON CONFLICT (run_id) DO NOTHING
        """
        with self._cursor_tx() as cur:
            cur.execute(
                sql,
                (run_id, PipelineStatus.INITIALIZED.value, json.dumps(config_snapshot)),
            )

    def update_run_status(
        self,
        run_id: str,
        status: PipelineStatus,
        current_agent: str | None = None,
        error_log: str | None = None,
    ) -> None:
        fields = ["status = %s", "current_agent = %s"]
        values: list[str | None] = [status.value, current_agent]
        if status in (PipelineStatus.COMPLETED, PipelineStatus.FAILED, PipelineStatus.REJECTED):
            fields.append("completed_at = NOW()")
        if error_log is not None:
            fields.append("error_log = %s")
            values.append(redact(error_log))
        values.append(run_id)
        # nosec B608 -- fields only ever contains hardcoded literal SQL
        # fragments ("status = %s", "completed_at = NOW()", ...); every
        # actual value is parameterized through `values` below, never
        # interpolated into the SQL string.
        sql = f"UPDATE pipeline_runs SET {', '.join(fields)} WHERE run_id = %s"  # nosec B608
        with self._cursor_tx() as cur:
            cur.execute(sql, values)

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._cursor_tx() as cur:
            cur.execute("SELECT * FROM pipeline_runs WHERE run_id = %s", (run_id,))
            row = cur.fetchone()
        return dict(row) if row else None

    def list_recent_runs(self, limit: int = 10, offset: int = 0) -> list[dict[str, Any]]:
        with self._cursor_tx() as cur:
            cur.execute(
                "SELECT * FROM pipeline_runs ORDER BY trigger_time DESC LIMIT %s OFFSET %s",
                (limit, offset),
            )
            return [dict(r) for r in cur.fetchall()]

    # ------------------------------------------------------------------
    # Agent outputs
    # ------------------------------------------------------------------

    def save_agent_output(
        self,
        run_id: str,
        agent_name: str,
        output: dict[str, Any],
        execution_time_ms: int = 0,
        input_payload: dict[str, Any] | None = None,
        total_tokens: int = 0,
        cost_usd: float = 0.0,
    ) -> None:
        input_hash = None
        if input_payload is not None:
            raw = json.dumps(input_payload, sort_keys=True).encode()
            input_hash = hashlib.sha256(raw).hexdigest()

        sql = """
            INSERT INTO agent_outputs
                (run_id, agent_name, input_hash, output_json, execution_time_ms, total_tokens, cost_usd)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
        """
        with self._cursor_tx() as cur:
            cur.execute(
                sql,
                (
                    run_id,
                    agent_name,
                    input_hash,
                    json.dumps(output),
                    execution_time_ms,
                    total_tokens,
                    cost_usd,
                ),
            )

    def get_agent_output(self, run_id: str, agent_name: str) -> dict[str, Any] | None:
        with self._cursor_tx() as cur:
            cur.execute(
                "SELECT output_json FROM agent_outputs WHERE run_id=%s AND agent_name=%s ORDER BY created_at DESC LIMIT 1",
                (run_id, agent_name),
            )
            row = cur.fetchone()
        return row["output_json"] if row else None

    # ------------------------------------------------------------------
    # Lessons (v2 workflow)
    # ------------------------------------------------------------------

    def save_lesson_run(self, run_id: str, record: dict[str, Any]) -> None:
        """Store one lesson attempt. *record* uses the column names without ``_json``."""

        def encoded(key: str) -> str | None:
            value = record.get(key)
            return None if value is None else json.dumps(redact_value(value), default=str)

        with self._cursor_tx() as cur:
            cur.execute(
                """INSERT INTO lesson_runs
                       (run_id, status, pr_number, work_order_json, sources_json, review_json,
                        execution_json, total_tokens, cost_usd, error, bot_commit)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (
                    run_id,
                    record["status"],
                    record.get("pr_number"),
                    encoded("work_order"),
                    encoded("sources"),
                    encoded("review"),
                    encoded("execution"),
                    record.get("total_tokens", 0),
                    record.get("cost_usd", 0.0),
                    redact(record["error"]) if record.get("error") else None,
                    record.get("bot_commit"),
                ),
            )

    def pending_lesson_prs(self, repo_url: str, limit: int) -> list[dict[str, Any]]:
        """One row for each PR of *repo_url* without an outcome, longest unchecked first."""
        # nosec B608 -- _STORED_REPO is a literal; every value is a parameter.
        sql = f"""
            SELECT * FROM (
                SELECT DISTINCT ON (l.pr_number) l.lesson_id, l.run_id, l.pr_number,
                       l.work_order_json, l.review_json, l.pr_checked_at
                FROM lesson_runs l JOIN pipeline_runs r ON r.run_id = l.run_id
                WHERE l.pr_number IS NOT NULL AND l.pr_outcome IS NULL AND {_STORED_REPO} = %s
                ORDER BY l.pr_number, (l.work_order_json IS NULL), (l.review_json IS NULL),
                         l.lesson_id DESC
            ) AS pending
            ORDER BY pr_checked_at NULLS FIRST, lesson_id
            LIMIT %s
        """  # nosec B608
        with self._cursor_tx() as cur:
            cur.execute(sql, (_repo_key(repo_url), limit))
            return [dict(row) for row in cur.fetchall()]

    def set_lesson_pr_outcome(self, repo_url: str, pr_number: int, outcome: str) -> None:
        """Record the person's decision on every row of this PR."""
        # nosec B608 -- _STORED_REPO is a literal; every value is a parameter.
        sql = f"""
            UPDATE lesson_runs AS l SET pr_outcome = %s, pr_checked_at = NOW()
            FROM pipeline_runs AS r
            WHERE r.run_id = l.run_id AND l.pr_number = %s AND {_STORED_REPO} = %s
        """  # nosec B608
        with self._cursor_tx() as cur:
            cur.execute(sql, (outcome, pr_number, _repo_key(repo_url)))

    def mark_lesson_pr_checked(self, repo_url: str, pr_number: int) -> None:
        """Note that the PR was looked at and still has no outcome."""
        # nosec B608 -- _STORED_REPO is a literal; every value is a parameter.
        sql = f"""
            UPDATE lesson_runs AS l SET pr_checked_at = NOW()
            FROM pipeline_runs AS r
            WHERE r.run_id = l.run_id AND l.pr_number = %s AND {_STORED_REPO} = %s
        """  # nosec B608
        with self._cursor_tx() as cur:
            cur.execute(sql, (pr_number, _repo_key(repo_url)))

    def recent_fixes(self, days: int) -> frozenset[tuple[str, str]]:
        """``(path, rule id)`` of outdated code that a lesson run tried to fix lately."""
        with self._cursor_tx() as cur:
            cur.execute(
                """SELECT work_order_json->>'path' AS path, rule.id AS rule_id
                   FROM lesson_runs,
                        jsonb_array_elements_text(work_order_json->'fixes') AS rule(id)
                   WHERE created_at > NOW() - make_interval(days => %s)""",
                (days,),
            )
            return frozenset((row["path"], row["rule_id"]) for row in cur.fetchall())

    def save_lesson_progress(self, run_id: str, saved_json: str | None) -> None:
        """Replace the saved steps of this run, or remove them when *saved_json* is None."""
        with self._cursor_tx() as cur:
            if saved_json is None:
                cur.execute("DELETE FROM lesson_progress WHERE run_id = %s", (run_id,))
                return
            cur.execute(
                """INSERT INTO lesson_progress (run_id, saved_json) VALUES (%s, %s)
                   ON CONFLICT (run_id) DO UPDATE
                   SET saved_json = EXCLUDED.saved_json, updated_at = NOW()""",
                (run_id, saved_json),
            )

    def take_lesson_progress(self) -> dict[str, Any] | None:
        """The newest lesson saved by a run that has ended. Removes them all, so none is
        used twice. A run that crashed never says so, hence the time limit."""
        with self._cursor_tx() as cur:
            cur.execute(
                """DELETE FROM lesson_progress AS p USING pipeline_runs AS r
                   WHERE r.run_id = p.run_id
                     AND (r.status = 'FAILED'
                          OR (r.status <> 'COMPLETED'
                              AND p.updated_at < NOW() - make_interval(hours => %s)))
                   RETURNING p.saved_json, p.updated_at""",
                (_RUN_SURELY_OVER_HOURS,),
            )
            rows = cur.fetchall()
        newest = max(rows, key=lambda row: row["updated_at"], default=None)
        return dict(newest["saved_json"]) if newest else None

    # ------------------------------------------------------------------
    # Approval tokens
    # ------------------------------------------------------------------

    def store_approval_token(
        self,
        run_id: str,
        token: str,
        expires_at: datetime,
        action: ApprovalStatus,
    ) -> None:
        sql = """
            INSERT INTO approval_tokens (run_id, token_hash, expires_at, action)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (token_hash) DO NOTHING
        """
        with self._cursor_tx() as cur:
            cur.execute(sql, (run_id, hash_token(token), expires_at, action.value))

    def get_approval_status(self, run_id: str) -> ApprovalStatus:
        """Return APPROVED/REJECTED if any token for the run has been acted on, else PENDING."""
        with self._cursor_tx() as cur:
            cur.execute(
                """SELECT status FROM approval_tokens
                   WHERE run_id=%s AND status NOT IN ('pending', 'timeout')
                   ORDER BY responded_at DESC LIMIT 1""",
                (run_id,),
            )
            row = cur.fetchone()
        if not row:
            return ApprovalStatus.PENDING
        return ApprovalStatus(row["status"])

    def is_token_pending(self, token: str, action: ApprovalStatus) -> bool:
        """Read-only check used to render the confirmation page."""
        with self._cursor_tx() as cur:
            cur.execute(
                """SELECT 1 FROM approval_tokens
                   WHERE token_hash=%s AND action=%s AND status='pending' AND expires_at > %s""",
                (hash_token(token), action.value, datetime.utcnow()),
            )
            return cur.fetchone() is not None

    def consume_approval_token(
        self,
        token: str,
        status: ApprovalStatus,
        feedback: str = "",
    ) -> str | None:
        """Record a decision exactly once; return its run_id, or None if refused.

        Refused when the token is unknown, expired, already used, or was
        issued for the other action. The run row is locked first and every
        sibling token is closed, and the run status set, in the same transaction, so a double click --
        or approve and reject clicked together -- cannot both take effect.
        """
        token_hash = hash_token(token)
        with self._cursor_tx() as cur:
            cur.execute(
                """SELECT r.run_id FROM pipeline_runs r
                   JOIN approval_tokens t ON t.run_id = r.run_id
                   WHERE t.token_hash=%s FOR UPDATE OF r""",
                (token_hash,),
            )
            if cur.fetchone() is None:
                return None
            cur.execute(
                """UPDATE approval_tokens SET status=%s, feedback=%s, responded_at=NOW()
                   WHERE token_hash=%s AND action=%s AND status='pending' AND expires_at > %s
                   RETURNING run_id""",
                (status.value, feedback, token_hash, status.value, datetime.utcnow()),
            )
            row = cur.fetchone()
            if row is None:
                return None
            approved = status is ApprovalStatus.APPROVED
            run_status = PipelineStatus.PUBLISHING if approved else PipelineStatus.REJECTED
            cur.execute(
                """UPDATE pipeline_runs SET status=%s, completed_at = CASE WHEN %s THEN NULL ELSE NOW() END
                   WHERE run_id=%s""",
                (run_status.value, approved, row["run_id"]),
            )
            cur.execute(
                "UPDATE approval_tokens SET status='timeout' WHERE run_id=%s AND status='pending'",
                (row["run_id"],),
            )
        log.info("approval_token.consumed", run_id=row["run_id"], status=status.value)
        run_id: str = row["run_id"]
        return run_id

    # ------------------------------------------------------------------
    # Content inventory cache
    # ------------------------------------------------------------------

    def cache_inventory(self, run_id: str, repo_sha: str, inventory: dict[str, Any]) -> None:
        with self._cursor_tx() as cur:
            cur.execute(
                "INSERT INTO content_inventory_cache (run_id, repo_sha, inventory_json) VALUES (%s, %s, %s)",
                (run_id, repo_sha, json.dumps(inventory)),
            )

    def get_cached_inventory(self, repo_sha: str) -> dict[str, Any] | None:
        with self._cursor_tx() as cur:
            cur.execute(
                "SELECT inventory_json FROM content_inventory_cache WHERE repo_sha=%s ORDER BY created_at DESC LIMIT 1",
                (repo_sha,),
            )
            row = cur.fetchone()
        return row["inventory_json"] if row else None

    # ------------------------------------------------------------------
    # Token accounting
    # ------------------------------------------------------------------

    def sum_tokens_for_run(self, run_id: str) -> int:
        """Return total LLM tokens consumed across all agents for a run."""
        with self._cursor_tx() as cur:
            cur.execute(
                "SELECT COALESCE(SUM(total_tokens), 0) AS total FROM agent_outputs WHERE run_id=%s",
                (run_id,),
            )
            row = cur.fetchone()
        return int(row["total"]) if row else 0

    def sum_cost_for_run(self, run_id: str) -> float:
        """Return total estimated USD cost across all agents for a run."""
        with self._cursor_tx() as cur:
            cur.execute(
                "SELECT COALESCE(SUM(cost_usd), 0) AS total FROM agent_outputs WHERE run_id=%s",
                (run_id,),
            )
            row = cur.fetchone()
        return float(row["total"]) if row else 0.0

    # ------------------------------------------------------------------
    # Forensic event trail
    # ------------------------------------------------------------------

    def log_event(self, run_id: str, event: str, detail: dict[str, Any] | None = None) -> None:
        """Append a row to pipeline_events. Best-effort: never raises.

        This is the one write path that's allowed to fail silently — it
        exists purely so we have *something* on disk even when a run dies
        before reaching its normal write paths. Logging an event must never
        be the thing that takes down a pipeline node.
        """
        try:
            with self._cursor_tx() as cur:
                cur.execute(
                    "INSERT INTO pipeline_events (run_id, event, detail_json) VALUES (%s, %s, %s)",
                    (run_id, event, json.dumps(redact_value(detail or {}), default=str)),
                )
        except Exception as exc:
            # NB: must not pass event=... here — structlog's bound logger
            # takes the log message itself as a positional "event" arg, so a
            # same-named keyword collides with it ("multiple values for
            # argument 'event'") instead of raising a clean DB error.
            log.warning("state_store.log_event_failed", event_name=event, error=str(exc))

    def get_events_for_run(self, run_id: str) -> list[dict[str, Any]]:
        with self._cursor_tx() as cur:
            cur.execute(
                "SELECT * FROM pipeline_events WHERE run_id=%s ORDER BY created_at ASC",
                (run_id,),
            )
            return [dict(r) for r in cur.fetchall()]

    # ------------------------------------------------------------------
    # Run health
    # ------------------------------------------------------------------

    def save_run_health(self, run_id: str, verdict: str, signals: list[dict[str, Any]]) -> None:
        with self._cursor_tx() as cur:
            cur.execute(
                """
                INSERT INTO run_health (run_id, verdict, signals_json)
                VALUES (%s, %s, %s)
                ON CONFLICT (run_id) DO UPDATE
                    SET verdict = EXCLUDED.verdict,
                        signals_json = EXCLUDED.signals_json,
                        recorded_at = NOW()
                """,
                (run_id, verdict, json.dumps(redact_value(signals))),
            )

    def get_run_health(self, run_id: str) -> dict[str, Any] | None:
        with self._cursor_tx() as cur:
            cur.execute("SELECT * FROM run_health WHERE run_id=%s", (run_id,))
            row = cur.fetchone()
        return dict(row) if row else None

    def get_verdicts_for_runs(self, run_ids: list[str]) -> dict[str, str]:
        """Batched verdict lookup for a page of runs -- one query, not N."""
        if not run_ids:
            return {}
        with self._cursor_tx() as cur:
            cur.execute(
                "SELECT run_id, verdict FROM run_health WHERE run_id = ANY(%s)",
                (run_ids,),
            )
            return {r["run_id"]: r["verdict"] for r in cur.fetchall()}

    # ------------------------------------------------------------------
    # Maintenance
    # ------------------------------------------------------------------

    def cleanup_old_records(
        self,
        log_retention_days: int = 90,
        search_retention_days: int = 30,
    ) -> None:
        """Delete pipeline runs older than log_retention_days and stale inventory cache.

        Deleting an old pipeline_runs row cascades (ON DELETE CASCADE) to
        agent_outputs, approval_tokens, content_inventory_cache,
        topic_history, run_metrics, and pipeline_events automatically — no
        need to delete children first.
        """
        with self._cursor_tx() as cur:
            cur.execute(
                """
                DELETE FROM pipeline_runs
                WHERE trigger_time < NOW() - INTERVAL '%s days'
                  AND status IN ('COMPLETED', 'FAILED', 'REJECTED')
                """,
                (log_retention_days,),
            )
            deleted_runs = cur.rowcount
            cur.execute(
                """
                DELETE FROM content_inventory_cache
                WHERE created_at < NOW() - INTERVAL '%s days'
                """,
                (search_retention_days,),
            )
            deleted_cache = cur.rowcount
            lesson_calls.delete_old_calls(cur)
        log.info(
            "state_store.cleanup_done",
            deleted_runs=deleted_runs,
            deleted_cache=deleted_cache,
        )

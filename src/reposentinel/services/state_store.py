"""PostgreSQL-backed state store for pipeline runs, agent outputs, and approval tokens."""

from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from datetime import datetime
from typing import Any

import psycopg2
import psycopg2.extras

from reposentinel.schemas.core import ApprovalStatus, PipelineStatus
from reposentinel.utils.logging import get_logger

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
)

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
"""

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


class StateStore:
    """Thin wrapper around psycopg2 providing CRUD for the pipeline state tables."""

    def __init__(self, database_url: str) -> None:
        self._url = database_url
        self._conn: psycopg2.extensions.connection | None = None

    # ------------------------------------------------------------------
    # Connection management
    # ------------------------------------------------------------------

    def connect(self) -> None:
        self._conn = psycopg2.connect(self._url)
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
    def _cursor_tx(self):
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
            self._conn.commit()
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
        values: list = [status.value, current_agent]
        if status in (PipelineStatus.COMPLETED, PipelineStatus.FAILED, PipelineStatus.REJECTED):
            fields.append("completed_at = NOW()")
        if error_log is not None:
            fields.append("error_log = %s")
            values.append(error_log)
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

    def list_recent_runs(self, limit: int = 10) -> list[dict[str, Any]]:
        with self._cursor_tx() as cur:
            cur.execute(
                "SELECT * FROM pipeline_runs ORDER BY trigger_time DESC LIMIT %s",
                (limit,),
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
                (run_id, agent_name, input_hash, json.dumps(output), execution_time_ms, total_tokens, cost_usd),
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
    # Approval tokens
    # ------------------------------------------------------------------

    def store_approval_token(
        self,
        run_id: str,
        token_hash: str,
        expires_at: datetime,
    ) -> None:
        sql = """
            INSERT INTO approval_tokens (run_id, token_hash, expires_at)
            VALUES (%s, %s, %s)
            ON CONFLICT (token_hash) DO NOTHING
        """
        with self._cursor_tx() as cur:
            cur.execute(sql, (run_id, token_hash, expires_at))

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

    def get_run_id_from_token(self, token_hash: str) -> str | None:
        """Return the run_id associated with a token, or None if not found."""
        with self._cursor_tx() as cur:
            cur.execute(
                "SELECT run_id FROM approval_tokens WHERE token_hash=%s",
                (token_hash,),
            )
            row = cur.fetchone()
        return row["run_id"] if row else None

    def update_approval_token(
        self,
        token_hash: str,
        status: ApprovalStatus,
        feedback: str = "",
    ) -> bool:
        """Mark an approval token as approved or rejected. Returns False if token not found or expired."""
        with self._cursor_tx() as cur:
            cur.execute(
                "SELECT token_id, expires_at FROM approval_tokens WHERE token_hash=%s AND status='pending'",
                (token_hash,),
            )
            row = cur.fetchone()
            if not row:
                return False
            if row["expires_at"] < datetime.utcnow():
                cur.execute(
                    "UPDATE approval_tokens SET status='timeout' WHERE token_hash=%s",
                    (token_hash,),
                )
                return False
            cur.execute(
                "UPDATE approval_tokens SET status=%s, feedback=%s, responded_at=NOW() WHERE token_hash=%s",
                (status.value, feedback, token_hash),
            )
        log.info("approval_token.updated", token=token_hash[:8] + "…", status=status.value)
        return True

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
                    (run_id, event, json.dumps(detail or {}, default=str)),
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
                (run_id, verdict, json.dumps(signals)),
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
        log.info(
            "state_store.cleanup_done",
            deleted_runs=deleted_runs,
            deleted_cache=deleted_cache,
        )

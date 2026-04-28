"""PostgreSQL-backed state store for pipeline runs, agent outputs, and approval tokens."""

from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

import psycopg2
import psycopg2.extras

from reposentinel.schemas.core import ApprovalStatus, PipelineStatus
from reposentinel.utils.logging import get_logger

log = get_logger(__name__)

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
    run_id            VARCHAR(36)  REFERENCES pipeline_runs(run_id),
    agent_name        VARCHAR(100) NOT NULL,
    input_hash        VARCHAR(64),
    output_json       JSONB,
    created_at        TIMESTAMP    DEFAULT NOW(),
    execution_time_ms INTEGER
);

CREATE TABLE IF NOT EXISTS approval_tokens (
    token_id     SERIAL      PRIMARY KEY,
    run_id       VARCHAR(36) REFERENCES pipeline_runs(run_id),
    token_hash   VARCHAR(64) UNIQUE NOT NULL,
    status       VARCHAR(20) DEFAULT 'pending',
    feedback     TEXT,
    expires_at   TIMESTAMP   NOT NULL,
    responded_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS content_inventory_cache (
    inventory_id   SERIAL      PRIMARY KEY,
    run_id         VARCHAR(36) REFERENCES pipeline_runs(run_id),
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
    run_id        VARCHAR(36) REFERENCES pipeline_runs(run_id),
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
    run_id           VARCHAR(36) PRIMARY KEY REFERENCES pipeline_runs(run_id),
    quality_score    FLOAT,
    files_created    INTEGER   DEFAULT 0,
    files_updated    INTEGER   DEFAULT 0,
    topics_covered   JSONB     DEFAULT '[]',
    total_tokens     INTEGER   DEFAULT 0,
    agent_timings_ms JSONB     DEFAULT '{}',
    human_approved   BOOLEAN,
    recorded_at      TIMESTAMP DEFAULT NOW()
);
"""


class StateStore:
    """Thin wrapper around psycopg2 providing CRUD for the pipeline state tables."""

    def __init__(self, database_url: str) -> None:
        self._url = database_url
        self._conn: Optional[psycopg2.extensions.connection] = None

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
        return self._conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)  # type: ignore[return-value]

    def initialise_schema(self) -> None:
        """Create tables if they do not exist yet."""
        with self._cursor() as cur:
            cur.execute(_DDL)
        self._conn.commit()
        log.info("state_store.schema_ready")

    # ------------------------------------------------------------------
    # Pipeline runs
    # ------------------------------------------------------------------

    def create_run(
        self,
        run_id: str,
        config_snapshot: Dict[str, Any],
    ) -> None:
        sql = """
            INSERT INTO pipeline_runs (run_id, trigger_time, status, config_snapshot, started_at)
            VALUES (%s, NOW(), %s, %s, NOW())
            ON CONFLICT (run_id) DO NOTHING
        """
        with self._cursor() as cur:
            cur.execute(
                sql,
                (run_id, PipelineStatus.INITIALIZED.value, json.dumps(config_snapshot)),
            )
        self._conn.commit()

    def update_run_status(
        self,
        run_id: str,
        status: PipelineStatus,
        current_agent: Optional[str] = None,
        error_log: Optional[str] = None,
    ) -> None:
        fields = ["status = %s", "current_agent = %s"]
        values: list = [status.value, current_agent]
        if status in (PipelineStatus.COMPLETED, PipelineStatus.FAILED, PipelineStatus.REJECTED):
            fields.append("completed_at = NOW()")
        if error_log is not None:
            fields.append("error_log = %s")
            values.append(error_log)
        values.append(run_id)
        sql = f"UPDATE pipeline_runs SET {', '.join(fields)} WHERE run_id = %s"
        with self._cursor() as cur:
            cur.execute(sql, values)
        self._conn.commit()

    def get_run(self, run_id: str) -> Optional[Dict[str, Any]]:
        with self._cursor() as cur:
            cur.execute("SELECT * FROM pipeline_runs WHERE run_id = %s", (run_id,))
            row = cur.fetchone()
        return dict(row) if row else None

    def list_recent_runs(self, limit: int = 10) -> List[Dict[str, Any]]:
        with self._cursor() as cur:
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
        output: Dict[str, Any],
        execution_time_ms: int = 0,
        input_payload: Optional[Dict[str, Any]] = None,
    ) -> None:
        input_hash = None
        if input_payload is not None:
            raw = json.dumps(input_payload, sort_keys=True).encode()
            input_hash = hashlib.sha256(raw).hexdigest()

        sql = """
            INSERT INTO agent_outputs (run_id, agent_name, input_hash, output_json, execution_time_ms)
            VALUES (%s, %s, %s, %s, %s)
        """
        with self._cursor() as cur:
            cur.execute(sql, (run_id, agent_name, input_hash, json.dumps(output), execution_time_ms))
        self._conn.commit()

    def get_agent_output(self, run_id: str, agent_name: str) -> Optional[Dict[str, Any]]:
        with self._cursor() as cur:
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
        with self._cursor() as cur:
            cur.execute(sql, (run_id, token_hash, expires_at))
        self._conn.commit()

    def get_approval_status(self, run_id: str) -> ApprovalStatus:
        """Return APPROVED/REJECTED if any token for the run has been acted on, else PENDING."""
        with self._cursor() as cur:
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

    def get_run_id_from_token(self, token_hash: str) -> Optional[str]:
        """Return the run_id associated with a token, or None if not found."""
        with self._cursor() as cur:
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
        with self._cursor() as cur:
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
                self._conn.commit()
                return False
            cur.execute(
                "UPDATE approval_tokens SET status=%s, feedback=%s, responded_at=NOW() WHERE token_hash=%s",
                (status.value, feedback, token_hash),
            )
        self._conn.commit()
        log.info("approval_token.updated", token=token_hash[:8] + "…", status=status.value)
        return True

    # ------------------------------------------------------------------
    # Content inventory cache
    # ------------------------------------------------------------------

    def cache_inventory(self, run_id: str, repo_sha: str, inventory: Dict[str, Any]) -> None:
        with self._cursor() as cur:
            cur.execute(
                "INSERT INTO content_inventory_cache (run_id, repo_sha, inventory_json) VALUES (%s, %s, %s)",
                (run_id, repo_sha, json.dumps(inventory)),
            )
        self._conn.commit()

    def get_cached_inventory(self, repo_sha: str) -> Optional[Dict[str, Any]]:
        with self._cursor() as cur:
            cur.execute(
                "SELECT inventory_json FROM content_inventory_cache WHERE repo_sha=%s ORDER BY created_at DESC LIMIT 1",
                (repo_sha,),
            )
            row = cur.fetchone()
        return row["inventory_json"] if row else None

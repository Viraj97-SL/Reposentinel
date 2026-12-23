"""Persistent memory store — cross-run knowledge, source quality, and run metrics."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

import psycopg2
import psycopg2.extras

from reposentinel.services.state_store import connect_with_retry
from reposentinel.utils.logging import get_logger

log = get_logger(__name__)

_FRESH_DAYS = 30
_QUALITY_STRONG = 80.0
_QUALITY_WEAK = 70.0


class MemoryStore:
    """CRUD for the four persistent-memory tables added in v2."""

    def __init__(self, database_url: str) -> None:
        self._url = database_url
        self._conn: psycopg2.extensions.connection | None = None

    # ------------------------------------------------------------------
    # Connection management
    # ------------------------------------------------------------------

    def connect(self) -> None:
        self._conn = connect_with_retry(self._url)
        self._conn.autocommit = False

    def initialise_schema(self) -> None:
        """No-op: memory tables are created by StateStore.initialise_schema()."""
        log.debug("memory_store.schema_managed_by_state_store")

    def close(self) -> None:
        if self._conn and not self._conn.closed:
            self._conn.close()

    def _cursor(self) -> psycopg2.extensions.cursor:
        if not self._conn or self._conn.closed:
            self.connect()
        return self._conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)  # type: ignore[union-attr]

    @contextmanager
    def _cursor_tx(self) -> Iterator[psycopg2.extensions.cursor]:
        """Yield a cursor; commit on clean exit, roll back on any exception.

        See StateStore._cursor_tx for why this matters: without it, a failed
        statement leaves the connection's transaction aborted and every
        later write on this connection silently fails too.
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
                    log.warning("memory_store.rollback_failed")
            raise
        finally:
            cur.close()

    # ------------------------------------------------------------------
    # repo_knowledge
    # ------------------------------------------------------------------

    def get_repo_knowledge(self, topics: list[str]) -> dict[str, dict[str, Any]]:
        """Return prior coverage info keyed by topic name."""
        if not topics:
            return {}
        placeholders = ",".join(["%s"] * len(topics))
        # nosec B608 -- placeholders is only ever the literal "%s" repeated;
        # the actual topic values are passed as query parameters below, not
        # interpolated into the SQL string.
        sql = f"SELECT * FROM repo_knowledge WHERE topic IN ({placeholders})"  # nosec B608
        with self._cursor_tx() as cur:
            cur.execute(sql, topics)
            rows = cur.fetchall()
        return {r["topic"]: dict(r) for r in rows}

    def upsert_topic_coverage(
        self,
        run_id: str,
        topic: str,
        file_path: str,
        action: str,
        quality_score: float,
    ) -> None:
        sql = """
            INSERT INTO repo_knowledge (topic, last_covered_at, last_run_id, best_quality_score, file_paths)
            VALUES (%s, NOW(), %s, %s, %s)
            ON CONFLICT (topic) DO UPDATE SET
                last_covered_at    = NOW(),
                last_run_id        = EXCLUDED.last_run_id,
                best_quality_score = GREATEST(repo_knowledge.best_quality_score, EXCLUDED.best_quality_score),
                file_paths         = (
                    SELECT jsonb_agg(DISTINCT val)
                    FROM jsonb_array_elements_text(
                        repo_knowledge.file_paths || EXCLUDED.file_paths
                    ) AS val
                )
        """
        with self._cursor_tx() as cur:
            cur.execute(sql, (topic, run_id, quality_score, json.dumps([file_path])))

    # ------------------------------------------------------------------
    # topic_history
    # ------------------------------------------------------------------

    def record_topic_history(
        self,
        run_id: str,
        topic: str,
        file_path: str,
        action: str,
        quality_score: float,
    ) -> None:
        sql = """
            INSERT INTO topic_history (run_id, topic, file_path, action, quality_score)
            VALUES (%s, %s, %s, %s, %s)
        """
        with self._cursor_tx() as cur:
            cur.execute(sql, (run_id, topic, file_path, action, quality_score))

    def get_topic_history(self, topic: str, limit: int = 5) -> list[dict[str, Any]]:
        with self._cursor_tx() as cur:
            cur.execute(
                "SELECT * FROM topic_history WHERE topic=%s ORDER BY created_at DESC LIMIT %s",
                (topic, limit),
            )
            return [dict(r) for r in cur.fetchall()]

    # ------------------------------------------------------------------
    # source_quality
    # ------------------------------------------------------------------

    def get_source_quality(self) -> dict[str, float]:
        """Return avg_relevance per source."""
        with self._cursor_tx() as cur:
            cur.execute("SELECT source, avg_relevance FROM source_quality")
            return {r["source"]: r["avg_relevance"] for r in cur.fetchall()}

    def update_source_quality(self, source_stats: list[dict[str, Any]]) -> None:
        """Incrementally update avg_relevance using exponential moving average."""
        alpha = 0.3  # weight for new observation
        sql = """
            INSERT INTO source_quality (source, total_used, avg_relevance, last_updated_at)
            VALUES (%s, %s, %s, NOW())
            ON CONFLICT (source) DO UPDATE SET
                total_used      = source_quality.total_used + EXCLUDED.total_used,
                avg_relevance   = (source_quality.avg_relevance * (1 - %s)) + (EXCLUDED.avg_relevance * %s),
                last_updated_at = NOW()
        """
        with self._cursor_tx() as cur:
            for stat in source_stats:
                if stat.get("after_filter", 0) == 0:
                    continue
                cur.execute(
                    sql,
                    (
                        stat["source"],
                        stat.get("after_filter", 0),
                        stat.get("avg_relevance", 0.5),
                        alpha,
                        alpha,
                    ),
                )

    # ------------------------------------------------------------------
    # run_metrics
    # ------------------------------------------------------------------

    def record_run_metrics(
        self,
        run_id: str,
        quality_score: float,
        files_created: int,
        files_updated: int,
        topics_covered: list[str],
        agent_timings_ms: dict[str, int],
        human_approved: bool | None = None,
    ) -> None:
        sql = """
            INSERT INTO run_metrics
                (run_id, quality_score, files_created, files_updated, topics_covered,
                 agent_timings_ms, human_approved)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (run_id) DO UPDATE SET
                quality_score    = EXCLUDED.quality_score,
                files_created    = EXCLUDED.files_created,
                files_updated    = EXCLUDED.files_updated,
                topics_covered   = EXCLUDED.topics_covered,
                agent_timings_ms = EXCLUDED.agent_timings_ms,
                human_approved   = EXCLUDED.human_approved,
                recorded_at      = NOW()
        """
        with self._cursor_tx() as cur:
            cur.execute(
                sql,
                (
                    run_id,
                    quality_score,
                    files_created,
                    files_updated,
                    json.dumps(topics_covered),
                    json.dumps(agent_timings_ms),
                    human_approved,
                ),
            )

    def mark_human_approved(self, run_id: str) -> None:
        with self._cursor_tx() as cur:
            cur.execute("UPDATE run_metrics SET human_approved=TRUE WHERE run_id=%s", (run_id,))

    def get_historical_quality(self, limit: int = 20) -> list[dict[str, Any]]:
        sql = """
            SELECT rm.run_id, rm.quality_score, rm.files_created, rm.files_updated,
                   rm.topics_covered, rm.agent_timings_ms, rm.human_approved,
                   rm.recorded_at, pr.status, pr.trigger_time
            FROM run_metrics rm
            JOIN pipeline_runs pr ON pr.run_id = rm.run_id
            ORDER BY rm.recorded_at DESC
            LIMIT %s
        """
        with self._cursor_tx() as cur:
            cur.execute(sql, (limit,))
            return [dict(r) for r in cur.fetchall()]

    def get_all_knowledge(self) -> list[dict[str, Any]]:
        with self._cursor_tx() as cur:
            cur.execute("SELECT * FROM repo_knowledge ORDER BY last_covered_at DESC")
            return [dict(r) for r in cur.fetchall()]

    def get_all_semantic_topics(self) -> list[dict[str, Any]]:
        """Return topic history entries for semantic context (reuses topic_history table)."""
        with self._cursor_tx() as cur:
            cur.execute(
                """
                SELECT topic, MAX(quality_score) AS best_quality_score,
                       MAX(created_at) AS last_covered_at,
                       COUNT(*) AS coverage_count
                FROM topic_history
                GROUP BY topic
                ORDER BY last_covered_at DESC
                """
            )
            return [dict(r) for r in cur.fetchall()]

    # ------------------------------------------------------------------
    # Helpers used by agents
    # ------------------------------------------------------------------

    def classify_topic_priority(self, topic: str, known: dict[str, Any]) -> str:
        """Return 'skip', 'refresh', or 'new' based on prior knowledge."""
        if not known:
            return "new"
        days_since = None
        if known.get("last_covered_at"):
            last = known["last_covered_at"]
            if isinstance(last, str):
                last = datetime.fromisoformat(last)
            if last.tzinfo is None:
                last = last.replace(tzinfo=UTC)
            days_since = (datetime.now(UTC) - last).days

        quality = known.get("best_quality_score", 0)
        if days_since is not None and days_since <= _FRESH_DAYS and quality >= _QUALITY_STRONG:
            return "skip"
        if quality < _QUALITY_WEAK:
            return "refresh"
        return "refresh"

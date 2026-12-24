"""When each merged lesson was last checked, and for which releases (SPEC-006, FR-9).

A table of its own: ``lesson_runs`` loses its rows after 90 days, before a lesson is old.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import date

from reposentinel.lessons.recheck import TrackedLesson
from reposentinel.services.state_store import _STORED_REPO, StateStore, _repo_key

# nosec B608 below -- _STORED_REPO is a literal; every value is a parameter.
_TRACK_MERGED = f"""
    INSERT INTO lesson_checks AS seen (repo, path, pr_number, checked_at, versions_json)
    SELECT DISTINCT ON (l.work_order_json->>'path')
           %(repo)s, l.work_order_json->>'path', l.pr_number, l.created_at,
           CASE jsonb_typeof(l.work_order_json->'versions')
                WHEN 'object' THEN l.work_order_json->'versions' ELSE '{{}}'::jsonb END
    FROM lesson_runs l JOIN pipeline_runs r ON r.run_id = l.run_id
    WHERE l.pr_outcome = 'merged' AND l.work_order_json->>'path' IS NOT NULL
      AND {_STORED_REPO} = %(repo)s
    ORDER BY l.work_order_json->>'path', l.pr_number DESC, l.lesson_id DESC
    ON CONFLICT (repo, path) DO UPDATE
    SET pr_number = EXCLUDED.pr_number, checked_at = EXCLUDED.checked_at,
        content_hash = NULL,
        -- A release that the newer run did not learn stays as it was.
        versions_json = EXCLUDED.versions_json || seen.versions_json || (
            SELECT COALESCE(jsonb_object_agg(new.key, new.value), '{{}}'::jsonb)
            FROM jsonb_each(EXCLUDED.versions_json) AS new
            WHERE new.value <> '"unknown"'::jsonb)
    WHERE EXCLUDED.pr_number > seen.pr_number
"""  # nosec B608
_ATTEMPTS = f"""
    SELECT l.work_order_json->>'path' AS path, MAX(l.created_at) AS tried_at
    FROM lesson_runs l JOIN pipeline_runs r ON r.run_id = l.run_id
    WHERE l.work_order_json->>'is_recheck' = 'true' AND {_STORED_REPO} = %s
      AND l.created_at > NOW() - make_interval(days => %s)
    GROUP BY 1
"""  # nosec B608


class LessonChecks:
    """The merged lessons of one repository. Shares the run's database connection."""

    def __init__(self, store: StateStore, repo_url: str) -> None:
        self._store = store
        self._repo = _repo_key(repo_url)

    def track_merged(self) -> None:
        """Add newly merged lessons. A newer merge of the same lesson starts it again."""
        with self._store._cursor_tx() as cur:
            cur.execute(_TRACK_MERGED, {"repo": self._repo})

    def lessons(self) -> tuple[TrackedLesson, ...]:
        with self._store._cursor_tx() as cur:
            cur.execute(
                """SELECT path, checked_at, versions_json, content_hash
                   FROM lesson_checks WHERE repo = %s ORDER BY path""",
                (self._repo,),
            )
            return tuple(
                TrackedLesson(
                    path=row["path"],
                    checked_on=row["checked_at"].date(),
                    versions=row["versions_json"],
                    content_hash=row["content_hash"],
                )
                for row in cur.fetchall()
            )

    def save(self, lessons: Iterable[TrackedLesson]) -> None:
        with self._store._cursor_tx() as cur:
            for item in lessons:
                cur.execute(
                    """UPDATE lesson_checks
                       SET checked_at = %s, versions_json = %s, content_hash = %s
                       WHERE repo = %s AND path = %s""",
                    (
                        item.checked_on,
                        json.dumps(dict(item.versions)),
                        item.content_hash,
                        self._repo,
                        item.path,
                    ),
                )

    def attempts(self, days: int) -> dict[str, date]:
        with self._store._cursor_tx() as cur:
            cur.execute(_ATTEMPTS, (self._repo, days))
            return {row["path"]: row["tried_at"].date() for row in cur.fetchall()}

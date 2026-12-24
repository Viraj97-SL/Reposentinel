"""Stored lesson plans and what the owner decided about them (SPEC-006, FR-11, FR-12)."""

from __future__ import annotations

import json
from typing import Any

from reposentinel.curriculum.models import PlacedOrder
from reposentinel.curriculum.refusals import RefusedTopic
from reposentinel.lessons.lesson_plan import LessonPlan, OwnerNoteError, PlanStatus
from reposentinel.services.state_store import StateStore, _repo_key
from reposentinel.utils.redact import mask_emails, redact, redact_value

# Marks these rows in pipeline_runs, so they are not taken for lesson runs.
PLAN_WORKFLOW = "lesson-plan"
PLAN_KIND = "lesson plan"
REJECT, NARROW = "reject", "narrow"
# From a Wednesday to the second Sunday after it, and not to the Wednesday after that.
PLAN_DAYS = 12
REFUSED_DAYS = 56

_COLUMNS = "plan_id AS id, placed_json AS placed, status, owner_note"
_IS_YOUNG = f"created_at > NOW() - make_interval(days => {PLAN_DAYS})"


def _plan(row: Any) -> LessonPlan | None:
    return LessonPlan.model_validate(dict(row)) if row else None


def read_plan(store: StateStore, plan_id: int) -> LessonPlan | None:
    """The plan, if it can still be used."""
    # nosec B608 -- only constants of this module; every value is a parameter.
    sql = f"""SELECT {_COLUMNS} FROM lesson_plans
              WHERE plan_id = %s AND status IN ('proposed', 'narrowed') AND {_IS_YOUNG}"""  # nosec B608
    with store._cursor_tx() as cur:
        cur.execute(sql, (plan_id,))
        return _plan(cur.fetchone())


def decide_plan(cur: Any, subject: str, action: str, note: str) -> bool:
    """What a confirmed link does. False if the plan was used, replaced or answered."""
    if action == REJECT:
        status, kept = PlanStatus.REJECTED, None
    elif action == NARROW:
        if not note:
            raise OwnerNoteError("Write what to narrow, and confirm again.")
        status, kept = PlanStatus.NARROWED, mask_emails(redact(note))
    else:
        return False
    # nosec B608 -- only constants of this module; every value is a parameter.
    sql = f"""UPDATE lesson_plans SET status = %s, owner_note = %s, decided_at = NOW()
              WHERE plan_id = %s AND status = 'proposed' AND {_IS_YOUNG}"""  # nosec B608
    cur.execute(sql, (status.value, kept, int(subject)))
    return bool(cur.rowcount == 1)


class LessonPlans:
    """The plans of one repository. Shares the run's database connection."""

    def __init__(self, store: StateStore, repo_url: str) -> None:
        self._store = store
        self._repo = _repo_key(repo_url)

    def waiting(self) -> LessonPlan | None:
        # nosec B608 -- only constants of this module; every value is a parameter.
        sql = f"""SELECT {_COLUMNS} FROM lesson_plans
                  WHERE repo = %s AND status IN ('proposed', 'narrowed') AND {_IS_YOUNG}"""  # nosec B608
        with self._store._cursor_tx() as cur:
            cur.execute(sql, (self._repo,))
            return _plan(cur.fetchone())

    def refused(self) -> tuple[RefusedTopic, ...]:
        with self._store._cursor_tx() as cur:
            cur.execute(
                """SELECT placed_json->'order'->>'title' AS title, placed_json->>'path' AS path
                   FROM lesson_plans
                   WHERE repo = %s AND status = 'rejected'
                     AND decided_at > NOW() - make_interval(days => %s)
                   ORDER BY plan_id""",
                (self._repo, REFUSED_DAYS),
            )
            return tuple(RefusedTopic.model_validate(dict(row)) for row in cur.fetchall())

    def save(self, run_id: str, placed: PlacedOrder, total_tokens: int) -> LessonPlan | None:
        """Store a new plan in place of the last one, whose links then stop working.

        Returns None, and stores nothing, if the owner narrowed the last one and it still waits.
        """
        # nosec B608 -- only constants of this module; every value is a parameter.
        replace = f"""UPDATE lesson_plans SET status = 'replaced', closed_at = NOW()
                      WHERE repo = %s AND (status = 'proposed'
                                           OR (status = 'narrowed' AND NOT {_IS_YOUNG}))"""  # nosec B608
        insert = f"""INSERT INTO lesson_plans (repo, run_id, placed_json, total_tokens)
                     SELECT %s, %s, %s, %s
                     WHERE NOT EXISTS (SELECT 1 FROM lesson_plans
                                       WHERE repo = %s AND status = 'narrowed')
                     RETURNING {_COLUMNS}"""  # nosec B608
        stored = json.dumps(redact_value(placed.model_dump(mode="json")))
        with self._store._cursor_tx() as cur:
            cur.execute(replace, (self._repo,))
            cur.execute(insert, (self._repo, run_id, stored, total_tokens, self._repo))
            return _plan(cur.fetchone())

    def close(self, plan: LessonPlan, status: PlanStatus, reason: str | None = None) -> bool:
        with self._store._cursor_tx() as cur:
            cur.execute(
                """UPDATE lesson_plans SET status = %s, reason = %s, closed_at = NOW()
                   WHERE plan_id = %s AND repo = %s AND status = %s""",
                (
                    status.value,
                    redact(reason) if reason else None,
                    plan.id,
                    self._repo,
                    plan.status.value,
                ),
            )
            return bool(cur.rowcount == 1)

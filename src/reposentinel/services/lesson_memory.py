"""Stored corrections, rules and decision links (SPEC-006, FR-1 to FR-8).

Nothing here makes a rule active except ``decide``, which needs an unused token.
"""

from __future__ import annotations

import json
import secrets
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from pydantic import BaseModel

from reposentinel.lessons.corrections import CellChange, Correction, CorrectionStatus
from reposentinel.lessons.lesson_plan import LessonPlan
from reposentinel.lessons.rules import DraftedRule, Rule
from reposentinel.services.lesson_plans import PLAN_KIND, decide_plan, read_plan
from reposentinel.services.state_store import _STORED_REPO, StateStore, _repo_key, hash_token
from reposentinel.utils.logging import get_logger
from reposentinel.utils.redact import redact, redact_value

log = get_logger(__name__)

RULE_KIND = "rule"
APPROVE, REJECT = "approve", "reject"
# Each try costs tokens, and all tries of one lesson share one limit (NFR-2).
MAX_DRAFT_TRIES = 3
# A rule whose links ran out unanswered is listed once more, then never again.
MAX_TIMES_SENT = 2
_RULE_COLUMNS = (
    "rule_id AS id, text, reason, scope, error_type, forbidden, status, pr_number, repeats"
)


class MergedLesson(BaseModel):
    """A merged pull request whose correction is not stored yet."""

    run_id: str
    pr_number: int
    path: str | None
    bot_commit: str


class StoredCorrection(BaseModel):
    """A correction that waits for its rules."""

    correction_id: int
    pr_number: int
    lesson_path: str
    changes: tuple[CellChange, ...]
    total_tokens: int


class Decision(BaseModel):
    """What one link decides. Which kinds exist is up to the callers."""

    kind: str
    subject: str
    action: str


def _decide_rule(cur: Any, subject: str, action: str, note: str) -> bool:
    """A rule takes no note, so *note* is ignored."""
    status = {APPROVE: "active", REJECT: "rejected"}.get(action)
    if status is None:
        return False
    cur.execute(
        """UPDATE lesson_rules SET status = %s, decided_at = NOW()
           WHERE rule_id = %s AND status = 'proposed'""",
        (status, int(subject)),
    )
    return bool(cur.rowcount == 1)


# What a confirmed link does, in the same transaction that uses it up. False refuses it.
_EFFECTS: Mapping[str, Callable[[Any, str, str, str], bool]] = {
    RULE_KIND: _decide_rule,
    PLAN_KIND: decide_plan,
}


class LessonMemory:
    """Uses the connection of *store*, and closes with it."""

    def __init__(self, store: StateStore) -> None:
        self._store = store

    # -- Corrections ----------------------------------------------------

    def merged_lessons(self, repo_url: str, limit: int) -> list[MergedLesson]:
        """Merged lessons without a stored correction, the ones checked longest ago first.

        Lessons from before the bot's commit was stored are left out.
        """
        # nosec B608 -- _STORED_REPO is a literal; every value is a parameter.
        sql = f"""
            SELECT run_id, pr_number, bot_commit, path FROM (
                SELECT DISTINCT ON (l.pr_number) l.run_id, l.pr_number, l.bot_commit,
                       l.work_order_json->>'path' AS path, l.pr_checked_at
                FROM lesson_runs l JOIN pipeline_runs r ON r.run_id = l.run_id
                WHERE l.pr_outcome = 'merged' AND l.bot_commit IS NOT NULL
                  AND {_STORED_REPO} = %s
                  AND NOT EXISTS (SELECT 1 FROM lesson_corrections c
                                  WHERE c.repo = %s AND c.pr_number = l.pr_number)
                ORDER BY l.pr_number, l.lesson_id DESC
            ) AS waiting
            ORDER BY pr_checked_at NULLS FIRST, pr_number
            LIMIT %s
        """  # nosec B608
        repo = _repo_key(repo_url)
        with self._store._cursor_tx() as cur:
            cur.execute(sql, (repo, repo, limit))
            return [MergedLesson.model_validate(dict(row)) for row in cur.fetchall()]

    def note_failed_read(self, repo_url: str, pr_number: int) -> None:
        """Move a lesson that cannot be read to the back, so it cannot hide the others."""
        self._store.mark_lesson_pr_checked(repo_url, pr_number)

    def save_correction(self, repo_url: str, lesson: MergedLesson, found: Correction) -> None:
        changes = [change.model_dump(mode="json") for change in found.changes]
        with self._store._cursor_tx() as cur:
            cur.execute(
                """INSERT INTO lesson_corrections
                       (repo, pr_number, run_id, lesson_path, status, reason, bot_commit,
                        merge_commit, merged_at, changes_json)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (repo, pr_number) DO NOTHING""",
                (
                    _repo_key(repo_url),
                    lesson.pr_number,
                    lesson.run_id,
                    lesson.path or "",
                    found.status.value,
                    redact(found.reason) if found.reason else None,
                    lesson.bot_commit,
                    found.merge_commit,
                    found.merged_at,
                    json.dumps(redact_value(changes)),
                ),
            )

    def undrafted(self, repo_url: str, limit: int) -> list[StoredCorrection]:
        """Corrections that rules were not drafted from yet, newest first."""
        with self._store._cursor_tx() as cur:
            cur.execute(
                """SELECT correction_id, pr_number, lesson_path, changes_json AS changes,
                          total_tokens
                   FROM lesson_corrections
                   WHERE repo = %s AND status = %s AND drafted_at IS NULL AND draft_tries < %s
                   ORDER BY pr_number DESC LIMIT %s""",
                (_repo_key(repo_url), CorrectionStatus.CORRECTED.value, MAX_DRAFT_TRIES, limit),
            )
            return [StoredCorrection.model_validate(dict(row)) for row in cur.fetchall()]

    def start_drafting(self, correction_id: int) -> None:
        """Counted before the model is asked, so that a crash counts too."""
        with self._store._cursor_tx() as cur:
            cur.execute(
                """UPDATE lesson_corrections SET draft_tries = draft_tries + 1
                   WHERE correction_id = %s""",
                (correction_id,),
            )

    def add_tokens(self, correction_id: int, tokens: int) -> None:
        with self._store._cursor_tx() as cur:
            cur.execute(
                """UPDATE lesson_corrections SET total_tokens = total_tokens + %s
                   WHERE correction_id = %s""",
                (tokens, correction_id),
            )

    def finish_drafting(
        self,
        repo_url: str,
        correction: StoredCorrection,
        rules: Sequence[DraftedRule],
        repeated: Iterable[int],
    ) -> None:
        """Store the proposed rules and count repeats, once for each correction."""
        repo = _repo_key(repo_url)
        with self._store._cursor_tx() as cur:
            cur.execute(
                """UPDATE lesson_corrections SET drafted_at = NOW()
                   WHERE correction_id = %s AND drafted_at IS NULL""",
                (correction.correction_id,),
            )
            if cur.rowcount != 1:
                return
            cur.execute(
                """UPDATE lesson_rules SET repeats = repeats + 1
                   WHERE repo = %s AND status = 'active' AND rule_id = ANY(%s)""",
                (repo, sorted(set(repeated))),
            )
            for rule in rules:
                self._propose(cur, repo, correction, rule)

    @staticmethod
    def _propose(cur: Any, repo: str, correction: StoredCorrection, rule: DraftedRule) -> None:
        """A rule that already waits, is active or was rejected is not proposed again."""
        cur.execute(
            """INSERT INTO lesson_rules
                   (repo, correction_id, pr_number, text, reason, scope, error_type, forbidden)
               SELECT %s, %s, %s, %s, %s, %s, %s, %s
               WHERE NOT EXISTS (
                   SELECT 1 FROM lesson_rules
                   WHERE repo = %s AND lower(text) = lower(%s) AND status <> 'retired')""",
            (
                repo,
                correction.correction_id,
                correction.pr_number,
                rule.text,
                rule.reason,
                rule.scope,
                rule.error_type.value,
                rule.forbidden,
                repo,
                rule.text,
            ),
        )

    # -- Rules ----------------------------------------------------------

    def active_rules(self, repo_url: str) -> tuple[Rule, ...]:
        """Every approved rule. The ones repeated most come first, then the newest."""
        return self._rules(
            "repo = %s AND status = 'active' ORDER BY repeats DESC, rule_id DESC",
            (_repo_key(repo_url),),
        )

    def unanswered_rules(self, repo_url: str) -> tuple[Rule, ...]:
        """Proposed rules that no working link exists for."""
        return self._rules(
            """repo = %s AND status = 'proposed' AND times_sent < %s
               AND NOT EXISTS (SELECT 1 FROM decision_tokens t
                               WHERE t.kind = 'rule' AND t.subject = rule_id::text
                                 AND t.used_at IS NULL AND t.expires_at > NOW())
               ORDER BY rule_id""",
            (_repo_key(repo_url), MAX_TIMES_SENT),
        )

    def list_rules(self, limit: int, offset: int = 0) -> tuple[Rule, ...]:
        return self._rules("TRUE ORDER BY rule_id DESC LIMIT %s OFFSET %s", (limit, offset))

    def get_rule(self, rule_id: int) -> Rule | None:
        return next(iter(self._rules("rule_id = %s", (rule_id,))), None)

    def get_plan(self, plan_id: int) -> LessonPlan | None:
        """The plan that a link is about, if it can still be used."""
        return read_plan(self._store, plan_id)

    def _rules(self, condition: str, values: tuple[object, ...]) -> tuple[Rule, ...]:
        # nosec B608 -- *condition* is a literal of this class; every value is a parameter.
        sql = f"SELECT {_RULE_COLUMNS} FROM lesson_rules WHERE {condition}"  # nosec B608
        with self._store._cursor_tx() as cur:
            cur.execute(sql, values)
            return tuple(Rule.model_validate(dict(row)) for row in cur.fetchall())

    def mark_sent(self, rule_ids: Sequence[int]) -> None:
        with self._store._cursor_tx() as cur:
            cur.execute(
                "UPDATE lesson_rules SET times_sent = times_sent + 1 WHERE rule_id = ANY(%s)",
                (list(rule_ids),),
            )

    def retire_rule(self, rule_id: int) -> bool:
        """Stop using an approved rule. False if it is not active."""
        with self._store._cursor_tx() as cur:
            cur.execute(
                """UPDATE lesson_rules SET status = 'retired', decided_at = NOW()
                   WHERE rule_id = %s AND status = 'active'""",
                (rule_id,),
            )
            return bool(cur.rowcount == 1)

    # -- Decision links -------------------------------------------------

    def issue_tokens(
        self, kind: str, subject: str, actions: Sequence[str], days: int
    ) -> dict[str, str]:
        """A new token for each action. Only their hashes are stored."""
        tokens = {action: secrets.token_urlsafe(32) for action in actions}
        with self._store._cursor_tx() as cur:
            for action, token in tokens.items():
                cur.execute(
                    """INSERT INTO decision_tokens (token_hash, kind, subject, action, expires_at)
                       VALUES (%s, %s, %s, %s, NOW() + make_interval(days => %s))""",
                    (hash_token(token), kind, subject, action, days),
                )
        return tokens

    def withdraw_tokens(self, kind: str, subjects: Sequence[str]) -> None:
        """Remove unused tokens that never reached the owner."""
        with self._store._cursor_tx() as cur:
            cur.execute(
                """DELETE FROM decision_tokens
                   WHERE kind = %s AND subject = ANY(%s) AND used_at IS NULL""",
                (kind, list(subjects)),
            )

    def open_decision(self, token: str) -> Decision | None:
        """What the link would decide, or None if it no longer works. Changes nothing."""
        with self._store._cursor_tx() as cur:
            cur.execute(
                """SELECT kind, subject, action FROM decision_tokens
                   WHERE token_hash = %s AND used_at IS NULL AND expires_at > NOW()""",
                (hash_token(token),),
            )
            row = cur.fetchone()
        return Decision.model_validate(dict(row)) if row else None

    def decide(self, token: str, note: str = "") -> Decision | None:
        """Use the link once and carry out its decision, or return None and change nothing.

        *note* is what the owner wrote with it. An effect that raises leaves the link open.

        Every link of the subject is locked first and used up together, so approve and
        reject clicked at the same time cannot both take effect.
        """
        hashed = hash_token(token)
        with self._store._cursor_tx() as cur:
            cur.execute(
                """SELECT token_hash, kind, subject, action,
                          used_at IS NULL AND expires_at > NOW() AS is_open
                   FROM decision_tokens
                   WHERE (kind, subject) IN (SELECT kind, subject FROM decision_tokens
                                             WHERE token_hash = %s)
                   ORDER BY token_id FOR UPDATE""",
                (hashed,),
            )
            row = next((r for r in cur.fetchall() if r["token_hash"] == hashed), None)
            if row is None or not row["is_open"]:
                return None
            decision = Decision(kind=row["kind"], subject=row["subject"], action=row["action"])
            effect = _EFFECTS.get(decision.kind)
            if effect is None or not effect(cur, decision.subject, decision.action, note):
                return None
            cur.execute(
                """UPDATE decision_tokens SET used_at = NOW()
                   WHERE kind = %s AND subject = %s AND used_at IS NULL""",
                (decision.kind, decision.subject),
            )
        log.info("decision.made", kind=decision.kind, subject=decision.subject)
        return decision

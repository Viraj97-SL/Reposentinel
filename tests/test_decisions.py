"""Decision links, rules and corrections in a real Postgres (SPEC-006, FR-1, FR-4, FR-7).

Skipped where no database is configured.
"""

from __future__ import annotations

import os
import threading
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest

from reposentinel.lessons.corrections import CellChange, Correction, CorrectionStatus
from reposentinel.lessons.rules import MAX_CHARS, DraftedRule, ErrorType, Rule
from reposentinel.services.lesson_memory import (
    MAX_DRAFT_TRIES,
    MAX_TIMES_SENT,
    Decision,
    LessonMemory,
)
from reposentinel.services.state_store import StateStore, hash_token

URL = os.environ.get("TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL is not set")
BOT = "b" * 40
CHANGE = CellChange(kind="code", before="old", after="new")


@pytest.fixture()
def store() -> Iterator[StateStore]:
    item = StateStore(URL)
    item.connect()
    item.initialise_schema()
    yield item
    item.close()


@pytest.fixture()
def memory(store: StateStore) -> LessonMemory:
    return LessonMemory(store)


@pytest.fixture()
def repo() -> str:
    return f"https://github.com/o/{uuid.uuid4().hex}"


def merged(store: StateStore, repo: str, number: int = 7, commit: str | None = BOT) -> str:
    run_id = str(uuid.uuid4())
    store.create_run(run_id, {"workflow": "v2", "repo_url": f"{repo}.git"})
    order = {"path": "a/01_x.ipynb"}
    record = {"status": "ready", "pr_number": number, "work_order": order, "bot_commit": commit}
    store.save_lesson_run(run_id, record)
    store.set_lesson_pr_outcome(repo, number, "merged")
    return run_id


def corrected(*changes: CellChange) -> Correction:
    return Correction(
        status=CorrectionStatus.CORRECTED,
        merge_commit="c" * 40,
        merged_at=datetime(2026, 12, 20, tzinfo=UTC),
        changes=changes or (CHANGE,),
    )


def propose(store: StateStore, repo: str, *texts: str, number: int = 7) -> tuple[Rule, ...]:
    """Take one merged lesson through storage, and propose a rule for each text."""
    memory = LessonMemory(store)
    merged(store, repo, number)
    [lesson] = memory.merged_lessons(repo, 5)
    memory.save_correction(repo, lesson, corrected())
    [stored] = memory.undrafted(repo, 5)
    rules = [
        DraftedRule(text=t, reason="It was wrong.", scope="all", error_type="style") for t in texts
    ]
    memory.finish_drafting(repo, stored, rules, ())
    return memory.unanswered_rules(repo)


def links(memory: LessonMemory, rule: Rule, days: int = 14) -> dict[str, str]:
    return memory.issue_tokens("rule", str(rule.id), ("approve", "reject"), days)


def status(memory: LessonMemory, rule: Rule) -> str:
    found = memory.get_rule(rule.id)
    assert found is not None
    return found.status


# -- Links -------------------------------------------------------------------


def test_opening_changes_nothing_and_confirming_works_once(
    store: StateStore, memory: LessonMemory, repo: str
) -> None:
    """FR-4, AC-4."""
    [rule] = propose(store, repo, "Explain every metric.")
    tokens = links(memory, rule)
    expected = Decision(kind="rule", subject=str(rule.id), action="approve")
    assert memory.open_decision(tokens["approve"]) == expected
    assert status(memory, rule) == "proposed" and memory.active_rules(repo) == ()
    assert memory.decide(tokens["approve"]) == expected
    assert [r.text for r in memory.active_rules(repo)] == ["Explain every metric."]
    # Used up, and so is the other link of the same rule.
    for token in tokens.values():
        assert memory.open_decision(token) is None and memory.decide(token) is None
    assert status(memory, rule) == "active"


def test_rejected_rule_is_never_used(store: StateStore, memory: LessonMemory, repo: str) -> None:
    """FR-4."""
    [rule] = propose(store, repo, "Explain every metric.")
    assert memory.decide(links(memory, rule)["reject"])
    assert status(memory, rule) == "rejected" and memory.active_rules(repo) == ()


def test_expired_unknown_and_foreign_links_do_nothing(
    store: StateStore, memory: LessonMemory, repo: str
) -> None:
    """FR-4, NFR-1."""
    [rule] = propose(store, repo, "Explain every metric.")
    dead = [links(memory, rule, days=-1)["approve"], "guess", ""]
    dead += memory.issue_tokens("plan", "1", ("reject",), 14).values()
    dead += memory.issue_tokens("rule", str(rule.id), ("activate",), 14).values()
    dead += [hash_token(links(memory, rule)["approve"])]
    for token in dead:
        assert memory.decide(token) is None
    assert status(memory, rule) == "proposed"


def test_only_the_hash_of_a_token_is_stored(
    store: StateStore, memory: LessonMemory, repo: str
) -> None:
    """NFR-1."""
    [rule] = propose(store, repo, "Explain every metric.")
    token = links(memory, rule)["approve"]
    with store._cursor_tx() as cur:
        cur.execute("SELECT * FROM decision_tokens WHERE token_hash = %s", (hash_token(token),))
        row = cur.fetchone()
    assert row is not None and token not in str(dict(row))


def test_approve_and_reject_at_the_same_time(
    store: StateStore, memory: LessonMemory, repo: str
) -> None:
    """FR-4, AC-4: exactly one of them counts."""
    [rule] = propose(store, repo, "Explain every metric.")
    results: list[Any] = []
    start = threading.Barrier(2)

    def click(token: str) -> None:
        own = StateStore(URL)
        own.connect()
        start.wait()
        results.append(LessonMemory(own).decide(token))
        own.close()

    threads = [threading.Thread(target=click, args=(t,)) for t in links(memory, rule).values()]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    [decision] = [r for r in results if r is not None]
    assert len(results) == 2
    assert status(memory, rule) == {"approve": "active", "reject": "rejected"}[decision.action]


# -- Rules -------------------------------------------------------------------


def test_drafting_leaves_every_rule_inactive(
    store: StateStore, memory: LessonMemory, repo: str
) -> None:
    """FR-3, AC-3, NFR-1."""
    rules = propose(store, repo, "Explain every metric.", "Show the units.")
    assert [r.status for r in rules] == ["proposed"] * 2 and memory.active_rules(repo) == ()
    assert rules[0].pr_number == 7


@pytest.mark.parametrize("kind", list(ErrorType))
def test_the_longest_allowed_rule_of_every_type_fits_its_columns(
    store: StateStore, memory: LessonMemory, repo: str, kind: ErrorType
) -> None:
    """FR-3: one that does not fit would lose the whole correction."""
    merged(store, repo)
    memory.save_correction(repo, memory.merged_lessons(repo, 5)[0], corrected())
    rule = DraftedRule(
        text="é" * MAX_CHARS,
        reason="é" * MAX_CHARS,
        scope="03_AI_Engineer/intermediate/",
        error_type=kind,
        forbidden="x y" + "é" * 77,
    )
    memory.finish_drafting(repo, memory.undrafted(repo, 5)[0], [rule], ())
    [stored] = memory.unanswered_rules(repo)
    assert stored.error_type is kind and stored.text == rule.text


def test_unanswered_rules_are_sent_at_most_twice(
    store: StateStore, memory: LessonMemory, repo: str
) -> None:
    """FR-4."""
    [rule] = propose(store, repo, "Explain every metric.")
    links(memory, rule)
    assert memory.unanswered_rules(repo) == ()
    memory.withdraw_tokens("rule", [str(rule.id)])
    assert memory.unanswered_rules(repo) == (rule,)
    for _ in range(MAX_TIMES_SENT):
        memory.mark_sent([rule.id])
    assert memory.unanswered_rules(repo) == ()


def test_repeats_are_counted_once_for_each_correction(
    store: StateStore, memory: LessonMemory, repo: str
) -> None:
    """FR-7, AC-7."""
    first, second = propose(store, repo, "Explain every metric.", "Show the units.")
    for rule in (first, second):
        memory.decide(links(memory, rule)["approve"])
    merged(store, repo, 8)
    [lesson] = memory.merged_lessons(repo, 5)
    memory.save_correction(repo, lesson, corrected())
    [stored] = memory.undrafted(repo, 5)
    for _ in range(2):
        memory.finish_drafting(repo, stored, (), [first.id, first.id])
    assert [(r.id, r.repeats) for r in memory.active_rules(repo)] == [(first.id, 1), (second.id, 0)]


def test_a_rule_is_not_proposed_twice(store: StateStore, memory: LessonMemory, repo: str) -> None:
    """FR-4: also after a rejection. A retired one may come back."""
    [rule] = propose(store, repo, "Explain every metric.")
    memory.decide(links(memory, rule)["reject"])
    assert propose(store, repo, "explain every METRIC.", number=8) == ()


def test_retired_rule_is_no_longer_used(store: StateStore, memory: LessonMemory, repo: str) -> None:
    """FR-7."""
    [rule] = propose(store, repo, "Explain every metric.")
    assert not memory.retire_rule(rule.id)
    memory.decide(links(memory, rule)["approve"])
    assert memory.retire_rule(rule.id) and not memory.retire_rule(rule.id)
    assert memory.active_rules(repo) == () and memory.list_rules(1)[0].status == "retired"
    assert len(propose(store, repo, "Explain every metric.", number=8)) == 1


def test_rules_of_another_repository_are_not_used(
    store: StateStore, memory: LessonMemory, repo: str
) -> None:
    """FR-5."""
    [rule] = propose(store, repo, "Explain every metric.")
    memory.decide(links(memory, rule)["approve"])
    assert memory.active_rules(f"{repo}-other") == ()
    assert len(memory.active_rules(f"{repo}.git/")) == 1


# -- Corrections -------------------------------------------------------------


def test_correction_is_stored_once_with_both_versions(
    store: StateStore, memory: LessonMemory, repo: str
) -> None:
    """FR-1, AC-1."""
    merged(store, repo)
    [lesson] = memory.merged_lessons(repo, 5)
    assert (lesson.pr_number, lesson.path, lesson.bot_commit) == (7, "a/01_x.ipynb", BOT)
    for _ in range(2):
        memory.save_correction(repo, lesson, corrected())
    assert memory.merged_lessons(repo, 5) == []
    [stored] = memory.undrafted(repo, 5)
    assert stored.changes == (CHANGE,) and stored.pr_number == 7


def test_unchanged_and_skipped_lessons_wait_for_no_rules(
    store: StateStore, memory: LessonMemory, repo: str
) -> None:
    """FR-1, FR-2."""
    for number, state in ((7, CorrectionStatus.UNCHANGED), (8, CorrectionStatus.SKIPPED)):
        merged(store, repo, number)
        [lesson] = memory.merged_lessons(repo, 5)
        memory.save_correction(repo, lesson, Correction(status=state, reason="why"))
    assert memory.merged_lessons(repo, 5) == [] and memory.undrafted(repo, 5) == []


def test_lessons_without_a_stored_commit_are_left_out(
    store: StateStore, memory: LessonMemory, repo: str
) -> None:
    """FR-1: merged before this change. An empty commit is not the same as none."""
    merged(store, repo, 6, commit=None)
    merged(store, repo, 7, commit="")
    assert [item.pr_number for item in memory.merged_lessons(repo, 5)] == [7]


def test_unreadable_lessons_go_to_the_back(
    store: StateStore, memory: LessonMemory, repo: str
) -> None:
    """FR-8: they must not hide the others for good."""
    merged(store, repo, 7)
    merged(store, repo, 8)
    assert memory.merged_lessons(repo, 1)[0].pr_number == 7
    memory.note_failed_read(repo, 7)
    assert memory.merged_lessons(repo, 1)[0].pr_number == 8


def test_drafting_stops_after_some_tries_and_adds_up_its_tokens(
    store: StateStore, memory: LessonMemory, repo: str
) -> None:
    """NFR-2."""
    merged(store, repo)
    [lesson] = memory.merged_lessons(repo, 5)
    memory.save_correction(repo, lesson, corrected())
    for number in range(MAX_DRAFT_TRIES):
        [stored] = memory.undrafted(repo, 5)
        assert stored.total_tokens == number * 100
        memory.start_drafting(stored.correction_id)
        memory.add_tokens(stored.correction_id, 100)
    assert memory.undrafted(repo, 5) == []


def test_corrections_and_rules_outlive_the_run(
    store: StateStore, memory: LessonMemory, repo: str
) -> None:
    """Section 8: a run's logs are deleted after 90 days."""
    [rule] = propose(store, repo, "Explain every metric.")
    memory.decide(links(memory, rule)["approve"])
    with store._cursor_tx() as cur:
        cur.execute(
            "DELETE FROM pipeline_runs WHERE config_snapshot->>'repo_url' = %s", (f"{repo}.git",)
        )
        assert cur.rowcount == 1
    assert len(memory.active_rules(repo)) == 1

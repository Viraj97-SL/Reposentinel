# PLAN-005: Correct lessons and lasting memory
| Field | Value |
|---|---|
| Status | In progress |
| Specs | SPEC-005, SPEC-006 |
| Decisions | ADR-0005 (claim review and claim tests), ADR-0006 (rules need approval), written with their tasks |

## Tasks
Each task starts with failing tests, on its own branch. Tasks of one wave touch different files as far as possible.

**Wave 1**
- [x] T1 Benchmark set and command (SPEC-005 FR-1, FR-2): `docs/evals/lessons/`, `evals/lesson_benchmark.py`
- [x] T2 Official sources (FR-3 to FR-6): `config/official_docs.yaml`, `curriculum/`, `lessons/sources.py`, `lessons/researcher.py`
- [x] T3 Every open pull request (FR-7): `lessons/draft_pr.py`
- [x] T4 Stored model calls, and `report` by default (FR-8, FR-9): `lessons/llm.py`, `services/`, `agents/lesson_run.py`, `config/settings.py`

**Wave 2**
- [x] T5 Claim review behind a switch (FR-10 to FR-12): `lessons/claim_review.py`
- [x] T6 Corrections, rules and decision links (SPEC-006 FR-1 to FR-8): `lessons/corrections.py`, `lessons/rules.py`, `services/`, `api.py`
- [x] T7 Re-check queue (SPEC-006 FR-9, FR-10): `lessons/recheck.py`

**Wave 3**
- [x] T8 Claim tests (SPEC-005 FR-13, FR-14): `lessons/claim_tests.py`, `lessons/runner.py`, `target_repo/`
- [x] T9 "Check these first" (FR-15): `lessons/draft_pr.py`
- [x] T10 Wednesday plan (SPEC-006 FR-11 to FR-13): `lessons/lesson_plan.py`, `curriculum/refusals.py`, `services/lesson_plans.py`, `agents/plan_run.py`

**Close**
- [x] T11 Code and security review, threat model, README, full checks
- [x] T12 Run the benchmark for both reviewers: `scores` stays, see SPEC-005 section 12
- [x] T13 Claim review as advice (SPEC-005 FR-16): `lessons/claim_advice.py`, `lessons/check_first.py`

## New dependencies
None.

## Risks
| Risk | Response |
|---|---|
| The new reviewer is worse | Off by default until the benchmark says otherwise |
| Official pages stop too many runs | The reason names the technology; the list is one file to edit |
| A poisoned rule | Only corrections by people with write access, and the owner's click |
| Large change deploys at once | Switches for each risky part; additive tables; reviewed in one pull request for each spec |

## Rollback
Switches in SPEC-005 section 12 and SPEC-006 section 12, or revert the pull request.

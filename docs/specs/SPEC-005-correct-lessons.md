# SPEC-005: Correct lessons
| Field | Value |
|---|---|
| Status | Approved (scope chosen by the owner on 2026-12-24 from the improvement report, items 1 to 8) |
| Owner | Viraj |
| Created / Updated | 2026-12-24 |
| Related | SPEC-001, SPEC-004, SPEC-006, ADR-0005, PLAN-005 |

## 1. Problem
The reviewer gave 5 of 5 on every score to all nine bot pull requests of 2026-12-23. All six new lessons that were merged still needed corrections by hand:
- 6 of 6 claimed more than their code showed.
- 5 of 6 had wrong or outdated facts. 45 of the 48 sources of the new lessons were papers; the MCP lesson never read the MCP specification.
- 5 of 6 had code that ran but behaved wrongly.
- PR 38 duplicated a lesson in PR 30, which a person had opened. The bot only looks at its own pull requests.
- The planted-error test (12 of 12) proves little: the reviewer also rejected the three correct samples.

## 2. Goals and success metrics
- G1: The reviewer is measured on real lessons, by error type, before it is changed.
- G2: Every lesson about a technology cites an official page for it.
- G3: No pull request is closed because an open one already covers its topic.
- G4: Any verdict can be replayed from the database.
- G5: Claim checks catch more labelled errors than the present reviewer, and false alarms are reported.
- G6: Claim tests find at least half of the labelled behaviour errors in PRs 34, 35 and 36.
- G7: At least half of later corrections were on the list the pull request gave the reader.

## 3. Non-goals
- A second model or a jury, smaller lessons, exercise grading, prerequisite links (report items 9 to 13).
- Automatic merging. Blocking a lesson because of a claim test (advice only, for now).

## 4. Users and stories
- As the maintainer, I want to know which claims to check first, so that my review time goes where errors are.
- As a learner, I want lessons that match the current official documentation.

**Glossary.** *Claim*: one statement a lesson makes that can be true or false. *Official page*: a page on a host that the owner listed for a technology. *Claim test*: hidden code that tries to break a claim. *Mutation*: a deliberate break of the line said to prove a claim; a good check must then fail.

## 5. Functional requirements
| ID | Requirement | Priority |
|---|---|---|
| FR-1 | The repository MUST hold each of the six merged new lessons (PRs 31, 33, 34, 35, 36, 39) twice, as generated and as corrected, with every known error labelled by type and place | P0 |
| FR-2 | One command MUST run a reviewer on that set and write a report: errors caught by type, corrected lessons wrongly rejected, tokens and cost, as counts and not percentages. Two lessons are held out and reported apart | P0 |
| FR-3 | A work order MUST name the technologies it teaches. Code MUST add any listed technology that the title names | P0 |
| FR-4 | Technologies and their official hosts MUST live in `config/official_docs.yaml`, reviewed by the owner. A lesson MUST read at least one official page for each of its technologies, or stop. An unlisted technology is a rejected work order | P0 |
| FR-5 | The notes MUST record each official page with its technology, the current package version where there is one, and the date | P0 |
| FR-6 | At most half of the sources MAY be papers, unless the lesson teaches no technology. A source without a supported claim MUST NOT be listed | P0 |
| FR-7 | Paths and new lessons in every open pull request MUST count as taken. From a fork, only paths count, and never enough to stop all work | P0 |
| FR-8 | Every model call of a lesson run MUST be stored: step, prompt, input, answer or failure, model, code version, tokens and cost. A rejected draft MUST be kept | P0 |
| FR-9 | Broken lessons SHOULD be repaired before new ones are made. `OUTDATED_LESSONS` defaults to `report` | P1 |
| FR-10 | A claim review MUST first list the claims without judging them, then judge each one against only its cells and sources: `yes`, `no` or `unclear`. It MUST also ask whether each quote supports its claim | P0 |
| FR-11 | In a claim review, code decides: a central claim judged `no` blocks; `unclear` goes to the reader; the scores of 1 to 5 do not decide | P0 |
| FR-12 | `LESSON_REVIEWER` MUST select `scores` (default) or `claims`. The default changes only after a benchmark report | P0 |
| FR-13 | For at most five central claims about the lesson's code, the system MUST write claim tests from the claim and the names in the code, and a mutation. They run in the existing job without secrets | P1 |
| FR-14 | Claim test results are advice: they appear in the pull request and MUST NOT block or repair a lesson. A test that also fails on nothing, or cannot run, is reported as invalid | P1 |
| FR-15 | The pull request MUST open with "Check these first": at most five claims with cell and source, what is simulated, what was not tested, and the closest lessons. It MUST say that the list is not complete | P0 |
| FR-16 | When the `scores` reviewer decides, the claim review MUST look at the finished lesson once more, after its notebook ran (`CLAIM_ADVICE`, on by default). Its doubts are advice: they open "Check these first" with the judge's reason, and MUST NOT stop, change or repair the lesson. Up to ten more doubts MAY follow the five of FR-15. Text that speaks to the reviewer comes first, and the number of claims that were not checked is shown | P0 |

## 6. Acceptance criteria
- AC-1 (FR-1): Given the set, When it is loaded, Then all six pairs parse, differ, and every label names a lesson, a type and a place that exists in the generated version.
- AC-2 (FR-2): Given a fake reviewer that rejects everything, When the benchmark runs, Then the report shows six of six corrected lessons wrongly rejected.
- AC-3 (FR-2): Given no API key, When the command starts, Then it stops with that reason and writes no report.
- AC-4 (FR-3, FR-4): Given a work order titled with MCP that lists no technology, When it is checked, Then MCP is added and its specification is read first.
- AC-5 (FR-4): Given no official page can be read, When research runs, Then the lesson stops and names the technology.
- AC-6 (FR-4): Given a page on a host that only looks like an official one, Then it does not count.
- AC-7 (FR-5): Given a finished lesson, When its record is read, Then each technology has a page, a date and a version or "unknown".
- AC-8 (FR-6): Given ten good papers and three official pages, When sources are chosen, Then papers are at most half. A source without a claim is not in the pull request.
- AC-9 (FR-7): Given a person's open pull request with a computer vision lesson, When the bot chooses, Then that topic counts as covered and its file number as used.
- AC-10 (FR-7): Given a fork's pull request that adds a lesson, Then its text never reaches a prompt.
- AC-11 (FR-8): Given a rejected lesson, When its run is read from the database, Then the prompt, input and answer of each review call and the draft are there, with secrets removed.
- AC-12 (FR-8): Given storing a call fails, Then the lesson goes on and the run is marked degraded.
- AC-13 (FR-9): Given no setting, When a run ends, Then the email lists outdated code and nothing is repaired for it.
- AC-14 (FR-10): Given a list of claims, When each is judged, Then the judge sees only the cells and sources of its group.
- AC-15 (FR-11): Given one central claim judged `no`, Then the lesson is rejected, whatever the scores. Given only `unclear`, Then it passes and the claims are listed for the reader.
- AC-16 (FR-12): Given no setting, Then the present reviewer runs unchanged.
- AC-17 (FR-13): Given a claim whose proof line is broken on purpose, When its check still passes, Then the claim is reported as not proven.
- AC-18 (FR-13): Given an old runner script in the learning repo, When a lesson runs, Then its result is still read, and the tests are reported as not run.
- AC-19 (FR-14): Given failing claim tests, Then the pull request is still marked ready and shows them.
- AC-20 (FR-15): Given a ready lesson, Then the first section of its pull request is the list, with no working link, mention or HTML from untrusted text.
- AC-21 (FR-16): Given a passed lesson whose claim review judges central claims `no`, Then the pull request is marked ready, nothing is rewritten, and the doubts come first with their reasons.
- AC-22 (FR-16, NFR-1, NFR-3): Given the claim review fails, or has no tokens or time left, Then the pull request is still marked ready, says how many or that all claims were not checked, keeps the verdicts it has, and the run is degraded.
- AC-23 (FR-16): Given `LESSON_REVIEWER=claims`, `CLAIM_ADVICE=off` or a failed notebook, Then no second look is asked for.

## 7. Non-functional requirements
| ID | Category | Requirement |
|---|---|---|
| NFR-1 | Cost | A run stays within 400,000 tokens and 45 minutes. The claim review groups claims and stops adding checks before it could pass the limit |
| NFR-2 | Security | Stored prompts, lessons, claims and test results are untrusted text. Claim tests never run on Railway and never beside a secret |
| NFR-3 | Reliability | No silent fallbacks: a check that did not run is reported as not run |
| NFR-4 | Privacy | Secrets are removed before anything is stored |

## 8. Interfaces and data
- `docs/evals/lessons/`: the six pairs and `labels.yaml`. Command: `python -m reposentinel.evals.lesson_benchmark`.
- `config/official_docs.yaml`: name, aliases, hosts, pages, optional PyPI package, date checked.
- `WorkOrder.technologies`; `ResearchNotes.official`.
- Table `lesson_calls`, one row for each model call, 90 days, removed with its run. Table `lesson_drafts`, one row for each rejected version of a lesson, kept the same way: no single call holds a whole draft.
- `run-lessons.yml` scripts: claim tests arrive in the pull request's description, and results use schema version 2. Added to the learning repo by its maintainer in a separate pull request.
- Settings: `LESSON_REVIEWER`, `CLAIM_ADVICE`, `CLAIM_TESTS`, `OUTDATED_LESSONS` (new default).

## 9. Edge cases and failure modes
- An abandoned pull request blocks a topic: the run's log names the pull request.
- A lesson with no code has no claim tests.
- An official site cannot be read by Tavily: the lesson stops; the owner adds another page.
- The description of a pull request is edited by a person: tests that no longer parse are reported as not run.
- "Corrected" lessons may still hold errors: the corrections were made with an AI assistant, not by an independent expert.

## 10. Assumptions
- Six lessons are too few to prove a rate. Results are reported as counts.
- The benchmark needs a Gemini key and is run by the owner, on their own machine, not in CI.

## 11. Open questions
None that block the work.

## 12. Rollout and rollback
1. Merge with `LESSON_REVIEWER=scores`. Official sources, open pull requests, stored calls and the new description apply at once.
2. Run the benchmark for both reviewers. Switch to `claims` if it catches more and does not reject more corrected lessons.
3. Add the new runner scripts to the learning repo, then set `CLAIM_TESTS=on`.

Rollback: set `LESSON_REVIEWER=scores`, `CLAIM_ADVICE=off`, `CLAIM_TESTS=off`, `OUTDATED_LESSONS=off`. The database only gains tables.

**Benchmark of 2026-12-24** ([scores](../evals/reports/2026-12-24-1406-lessons-scores.md), [claims](../evals/reports/2026-12-24-1406-lessons-claims.md)): `claims` caught 23 of 81 errors and `scores` 5 of 81, but `claims` also rejected 4 of 6 corrected lessons and `scores` 2 of 6. By the rule in step 2, `scores` stays the default and decides, and `claims` advises (FR-16).

## 13. Traceability
| Requirement | Acceptance criteria | Tests | Status |
|---|---|---|---|
| FR-1, FR-2 | AC-1 to AC-3 | `test_lesson_benchmark.py` | Done; the benchmark itself is run by the owner (T12) |
| FR-3 to FR-6 | AC-4 to AC-8 | `test_official_docs.py`, `test_researcher.py`, `test_architect.py` | Built |
| FR-7 | AC-9, AC-10 | `test_draft_pr.py`, `test_lesson_workflow.py` | Built |
| FR-8 | AC-11, AC-12 | `test_lesson_calls.py`, `test_lesson_storage.py` | Built |
| FR-9 | AC-13 | `test_lesson_repairs.py` | Built |
| FR-10 to FR-12 | AC-14 to AC-16 | `test_claim_review.py` | Built |
| FR-13, FR-14 | AC-17 to AC-19 | `test_claim_tests.py`, `test_claim_tests_script.py`, `test_run_lessons_script.py` | Built |
| FR-15 | AC-20 | `test_check_first.py`, `test_draft_pr.py` | Built |
| FR-16 | AC-21 to AC-23 | `test_claim_advice.py`, `test_check_first.py`, `test_lesson_health.py` | Built |

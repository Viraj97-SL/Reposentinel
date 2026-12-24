# SPEC-006: Lasting memory
| Field | Value |
|---|---|
| Status | Approved (scope chosen by the owner on 2026-12-24 from the improvement report) |
| Owner | Viraj |
| Created / Updated | 2026-12-24 |
| Related | SPEC-001 (FR-15), SPEC-004, SPEC-005, ADR-0006, PLAN-005 |

## 1. Problem
The bot forgets what matters most. A person corrects its lessons before merging, and the next lesson repeats the mistake. It never looks again at a lesson it has written, unless a hand-written rule matches. The owner first sees a topic when the whole lesson is done: PR 32 and PR 38 were closed for their topic.

## 2. Goals and success metrics
- G1: A mistake covered by an approved rule does not come back. Measured as repeats for each rule.
- G2: Fewer outdated findings each month.
- G3: No pull request is closed because its topic was wrong.

## 3. Non-goals
- Rules that apply without the owner's approval. Rules learned from web pages.
- A vector database or a memory product. An agent that runs all the time.

## 4. Users and stories
- As the maintainer, I want to approve a short rule once instead of making the same correction every week.
- As the maintainer, I want to stop or narrow a topic on Wednesday, before the lesson is written.

**Glossary.** *Correction*: the difference between the bot's last commit and the merged lesson. *Rule*: one short instruction with a scope, a reason and the pull request it came from. *Plan*: the topic, objectives, official pages and closest lessons proposed for the next lesson.

## 5. Functional requirements
| ID | Requirement | Priority |
|---|---|---|
| FR-1 | The bot's last commit of each lesson MUST be stored. After a merge, the next run MUST store the correction | P0 |
| FR-2 | Corrections MUST come only from merged pull requests in the learning repo, merged by an account with write access | P0 |
| FR-3 | From a correction, a model MAY draft at most three rules: text, scope, reason, error type. Its input is only the correction, never research sources or web text. Code checks length, links and form | P0 |
| FR-4 | A rule MUST NOT be used before the owner approves it. One email lists new rules, each with links to approve or reject. A link needs a confirming click, works once and expires | P0 |
| FR-5 | Approved rules that fit a lesson MUST be given to the author and the reviewer, at most ten, and stored with the run | P0 |
| FR-6 | Where a rule can be a text check (a name or phrase that must not appear), it SHOULD be stored as one, and code enforces it | P1 |
| FR-7 | Each new correction MUST be compared with the approved rules of its error type, and repeats counted for each rule. The owner can retire a rule | P1 |
| FR-8 | If a corrected merge stores nothing, the run MUST be marked degraded and the reason stored | P0 |
| FR-9 | Merged lessons MUST be listed for a re-check by age, and earlier if a technology's version has moved to a new major release since the lesson was written | P1 |
| FR-10 | `LESSON_RECHECK` MUST select `off`, `report` (default) or `fix`. In `fix`, one lesson may take the weekly slot, at most once in four weeks | P1 |
| FR-11 | On Wednesday, after the key check, the job MUST choose the next lesson, store it as a plan and email it with links to reject or narrow it | P1 |
| FR-12 | On Sunday the plan MUST be used if it still fits the repository. If it was rejected, that topic is not proposed for eight weeks. If it was narrowed, the owner's note goes to the architect. If there was no answer, the run goes on | P1 |
| FR-13 | A failed plan MUST NOT hide the result of the key check, and never stops Sunday's run | P0 |

## 6. Acceptance criteria
- AC-1 (FR-1): Given a merged lesson that a person changed, When the next run starts, Then the changed cells, before and after, are stored with the pull request. An unchanged merge stores "no correction".
- AC-2 (FR-2): Given a merger without write access, or a pull request from a fork, Then nothing is stored from it.
- AC-3 (FR-3): Given a correction that holds an instruction to the model or a link, When rules are drafted, Then no rule has a link or is longer than 300 characters, and none is active.
- AC-4 (FR-4): Given a drafted rule, When a link is only opened, Then nothing changes. When it is confirmed, Then the rule is active and the link is used up.
- AC-5 (FR-5): Given two approved rules, one for another scope, When a lesson is written, Then only the fitting one is in the prompts, and its id is stored.
- AC-6 (FR-6): Given an approved check for a phrase, When a draft holds it, Then code rejects the draft and names the rule.
- AC-7 (FR-7): Given a new correction that an approved rule covers, Then that rule's repeat count rises by one.
- AC-8 (FR-8): Given a changed merge whose commit cannot be read, Then the run is degraded and names the pull request, and it is tried again.
- AC-9 (FR-9): Given a lesson written for version 1 and version 2 is current, Then it is listed before older lessons, with both versions.
- AC-10 (FR-10): Given `report`, Then the email lists lessons to re-check and none is edited.
- AC-11 (FR-10): Given `fix` and a re-check 10 days ago, Then the slot goes to a new lesson.
- AC-12 (FR-11): Given a working Wednesday, Then one email holds the plan, and no pull request, branch or commit is made.
- AC-13 (FR-12): Given no answer, When Sunday starts, Then the plan is used without choosing again. Given the topic was taken meanwhile, Then a new one is chosen.
- AC-14 (FR-12): Given a rejected plan, When Sunday chooses, Then the topic is refused by code, not only by the prompt.
- AC-15 (FR-13): Given the model fails on Wednesday, Then the key check is still stored and reported, and Sunday works.

## 7. Non-functional requirements
| ID | Category | Requirement |
|---|---|---|
| NFR-1 | Security | Only a confirmed link or the bearer token can activate a rule. Web research can never create, change or activate one |
| NFR-2 | Cost | Rules cost at most 20,000 tokens for each merged lesson. A plan costs at most 80,000 |
| NFR-3 | Reliability | Memory failures never stop a lesson, and are visible in the run's health |
| NFR-4 | Privacy | No names or email addresses of people are stored with corrections |

## 8. Interfaces and data
- Storage: the PostgreSQL database that already runs on Railway. No new service.
- Tables: `lesson_corrections`, `lesson_rules`, `lesson_plans`, `decision_tokens`. `lesson_runs` gains the bot's last commit.
- `lesson_checks` holds, for each merged lesson, when it was last checked and for which releases. `lesson_runs` cannot: its rows go after 90 days.
- Corrections, rules and plans are kept when a run's logs are deleted after 90 days.
- API: `GET` and `POST /decide` for the links; `GET /rules` and `POST /rules/{id}/retire` with the bearer token.
- Settings: `LESSON_RECHECK`, `LESSON_PLAN` (`on` by default). Plans need `WORKFLOW_VERSION=v2` and `MEMORY_ENABLED=true`.
- A plan is `proposed`, `narrowed`, `rejected`, `used`, `dropped` (it no longer fits) or `replaced`. At most one plan for each repository waits.
- The planning run has its own row in `/runs`, with the workflow `lesson-plan`. `/health` ignores it, as it ignores the key check.
- The slot on Sunday goes to, in this order: a saved unfinished lesson, a repair, a re-check, the plan, a new choice.

## 9. Edge cases and failure modes
- The API service is down: links do not work, rules stay unapproved, and Sunday goes on.
- Lessons merged before this change have no stored commit: they are skipped, not reported as failures.
- A person merges the branch with other changes: only the lesson file is compared.
- Sunday's slot goes to other work: the plan waits for the next Sunday. A new Wednesday replaces it, unless the owner narrowed it: then it is kept while it can be used (12 days), and an email says so and names the limit.
- The owner answers while Sunday's run is choosing: the answer counts until the moment the run marks the plan as used.
- The narrowed plan cannot be made into a valid lesson: it is dropped, a new lesson is chosen, and the lesson email gives the reason. If the model or the duplicate check fails instead, the plan and its note are kept.
- The plan email cannot be sent: Sunday uses the plan as if there was no answer, and the planning run is degraded.
- A rule contradicts an official source: the source wins, and the prompt says so.
- The rejected topics cannot be read: the lesson goes on without them, and the run's health says so (NFR-3).
- The narrowed plan becomes another lesson or moves to another home: it is dropped like one that does not fit.
- The reviewer's answer about the approved rules cannot be used: the lesson stops, like after any review that failed.
- A re-check finds nothing to change (`LESSON_RECHECK=fix`): the edit format needs at least one change, so the lesson still gets one. `report` is not affected.

## 10. Assumptions
- The email address that receives the links belongs to the owner.
- About 50 lessons a year: plain rows are enough.
- FR-9, age: a lesson is listed 180 days after it was written, edited or re-checked. Documentation also changes without a major release.
- FR-9, releases: a higher first number counts at once. Below 1.0 a higher second number counts too, but only after 90 days, since some packages have one every two weeks.
- FR-9, edits: a changed file is noticed by its content in the next run, and counts from that day.
- FR-10: any re-check of the last 28 days keeps the slot closed, whatever came of it. The same lesson waits 84 days. A re-check that a failed run left behind is continued as in SPEC-002.
- FR-11: a plan is made when `RUN_MODE=auto` starts on a Wednesday. `RUN_MODE=check` only checks the keys, so a check by hand costs no plan and replaces none. A plan is also tried when a key check failed, because the broken key may be an optional one. The exit code of the job is the key check's alone.
- FR-11, `LESSON_PLAN=on` by default: a failed plan is harmless, because Sunday then chooses as before.
- FR-11: Wednesday sends the model a shorter repository map than Sunday (40,000 characters, not 60,000), so that a second try and the duplicate check fit the limit of 80,000 tokens. Headings are left out first, and whole lessons only if the titles alone are too long. Both duplicate checks read the repository itself, not this map.
- FR-12, "still fits": the stored order passes the same placement check against today's repository and open pull requests, and is still a new lesson, or still an edit of the same one. The number of a new file may change. The model's duplicate check is not repeated, so a lesson that was added since Wednesday under quite different words is not noticed.
- FR-12: a plan can be used, and its links work, for 12 days: two Sundays.
- FR-12, the same topic: a proposal is refused if (a) it is the same lesson file, whatever its number; (b) the titles are equal, or at least 80% of the subject words of the shorter title are in the other one; or (c) the rejected title has at least three subject words, and all of them are in the title and objectives of the proposal. Subject words are those of the duplicate check of SPEC-001 FR-4: lower case, singular, without general words such as "guide" or "advanced". Limits: the same subject in entirely other words is refused only by the prompt. A rejected title with one subject word ("Agents") also refuses every narrower lesson with that word.
- FR-12: a rejection also stops a saved unfinished lesson on that topic. It does not stop repairs of outdated code and re-checks, because they correct a merged lesson and are no new topic.
- FR-12: the eight weeks count from the owner's answer. With `LESSON_PLAN=off` they are not applied.
- FR-12: the owner's note has at most 400 characters. A longer one is refused, not cut.

## 11. Open questions
None that block the work.

## 12. Rollout and rollback
All tables are new, so an older version ignores them. Turn off with `LESSON_RECHECK=off` and `LESSON_PLAN=off`; retire rules through the API.

## 13. Traceability
| Requirement | Acceptance criteria | Tests | Status |
|---|---|---|---|
| FR-1 to FR-3, FR-8 | AC-1 to AC-3, AC-8 | `test_corrections.py`, `test_lesson_rules.py`, `test_decisions.py` | Built |
| FR-4 | AC-4 | `test_decisions.py`, `test_api.py`, `test_lesson_rules.py`, `test_corrections.py` | Built |
| FR-5 to FR-7 | AC-5 to AC-7 | `test_lesson_rules.py`, `test_corrections.py`, `test_decisions.py` | Built |
| FR-9, FR-10 | AC-9 to AC-11 | `test_recheck.py` | Built |
| FR-11 to FR-13 | AC-12 to AC-15 | `test_lesson_plan.py`, `test_plan_run.py`, `test_plan_storage.py`, `test_api.py` | Built |

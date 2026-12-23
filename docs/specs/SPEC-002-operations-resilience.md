# SPEC-002: Operations resilience
| Field | Value |
|---|---|
| Status | Approved |
| Owner | Viraj |
| Created / Updated | 2026-12-23 |
| Related | ADR-0003 (GitHub App, written with the plan) |

## 1. Problem
Expired or rejected keys stopped the pipeline for weeks, and were only noticed on Sundays or not at all. Runs that fail late start again from nothing.

## 2. Goals and success metrics
- G1: A dead key is reported within 4 days, before the next Sunday run.
- G2: GitHub access no longer depends on a personal token that expires.
- G3: A run that fails while publishing can continue without repeating model calls.

## 3. Non-goals
- Link checking: the learning repo already does this weekly. It was disabled and has been switched back on.
- Monitoring other Railway projects.

## 4. Users and stories
- As the maintainer, I want to hear about a dead key midweek so that Sunday's run works.

## 5. Functional requirements
| ID | Requirement (MUST/SHOULD/MAY) | Priority |
|---|---|---|
| FR-1 | A midweek job MUST check GitHub, Gemini, Tavily, YouTube, SMTP and the database without writing content | P0 |
| FR-2 | It MUST email only when something fails or a token expires within 14 days | P0 |
| FR-3 | GitHub access MUST support a GitHub App, with the personal token as fallback | P1 |
| FR-4 | The lesson workflow SHOULD save progress after each step and continue after a failure | P1 |

## 6. Acceptance criteria
- AC-1 (FR-1): Given a rejected Gemini key, When the midweek job runs, Then the report names Gemini and no content is written.
- AC-2 (FR-2): Given all keys work, When the job runs, Then no email is sent and the result is stored.
- AC-3 (FR-3): Given App credentials, When the pipeline connects, Then it uses short-lived App tokens limited to the learning repo.
- AC-4 (FR-3): Given no App credentials, When the pipeline connects, Then the personal token is used.
- AC-5 (FR-4): Given publishing failed, When the run is continued, Then earlier model calls are not repeated and only one PR exists.
- AC-6 (NFR-1): Given any failure, When it is reported, Then no key value appears in the email or logs.
- AC-7 (NFR-2): Given the email server is down, When a check fails, Then the job exits with an error that Railway shows.

## 7. Non-functional requirements
| ID | Category | Requirement |
|---|---|---|
| NFR-1 | Security / privacy | Key values never appear in reports |
| NFR-2 | Reliability | A failed check never passes silently |

## 8. Interfaces and data
- Railway schedule changes from `0 8 * * 0` to `0 8 * * 0,3`. Wednesday runs only the checks.
- App credentials: app ID and private key (the installation is looked up), stored on Railway.
- Saved progress: Postgres. Used for 15 days, so that research is still current, and removed with its run after 90.

## 9. Edge cases and failure modes
- SMTP is what failed: the job exits with an error, so Railway shows the failure.
- A provider has a short outage: retry before reporting.

## 10. Assumptions
- Wednesday gives enough time to replace a key before Sunday.

## 11. Open questions
None.

## 12. Rollout and rollback
After SPEC-001 M1. Remove the App credentials to return to the personal token; restore the old schedule to stop midweek checks.

## 13. Traceability
"Built" means the tests pass.

| Requirement | Acceptance criteria | Tests | Status |
|---|---|---|---|
| FR-1, FR-2 | AC-1, AC-2 | `test_key_check.py` | Built |
| FR-3 | AC-3, AC-4 | `test_github_app_auth.py` | Built |
| FR-4 | AC-5 | `test_lesson_resume.py`, `test_lesson_storage.py` | Built |
| NFR-1, NFR-2 | AC-6, AC-7 | `test_key_check.py` | Built |

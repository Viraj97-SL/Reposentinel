# SPEC-001: Curriculum-aware lesson workflow
| Field | Value |
|---|---|
| Status | Approved |
| Owner | Viraj |
| Created / Updated | 2026-12-23 / 2026-12-24 |
| Related | ADR-0001, ADR-0002, ADR-0004, PLAN-001 |

## 1. Problem
The pipeline does not understand the repository it maintains. Evidence from all 16 bot PRs:
- 50 of 53 file changes went to a parallel `docs/` tree, not the `00_` to `11_` curriculum folders.
- It never wrote a notebook. The curriculum has 97, with a median of 194 non-blank lines of code.
- Of 8 self-contained curriculum notebooks run as a check, 2 failed (a missing package and an MLflow version change).
- A review of the 29 `docs/` files found 22 that are duplicates or generic link lists.

Causes in the code:
- `repo_analyst` picks folders by matching words in folder names, and defaults to `docs/`.
- The gap prompt sees only broad topic names: no lesson titles, headings or planner output.
- `synthesis_engine` sees titles and 200-character snippets, and can write only one Markdown file per topic.

## 2. Goals and success metrics
- G1: 100% of changed files are in approved curriculum folders; no new top-level folders.
- G2: No new lesson duplicates an existing one (0 on the golden set).
- G3: Each run delivers 1 complete lesson (2 at most), or states clearly why it delivered none.
- G4: Every lesson PR shows whether its notebook ran, with the evidence linked.

## 3. Non-goals
- Moving or deleting the old `docs/` files (SPEC-002).
- Trend radar, outdated-code detector, PR comments, issue queue (later specs).
- Automatic merging. A person always merges.
- Running notebooks that need a GPU, paid API or external service.

## 4. Users and stories
- As the maintainer, I want lessons placed where they belong so that I can merge without reorganising.
- As the maintainer, I want to review the real diff in a PR so that I am not approving a summary.
- As a learner, I want lessons that run and teach in depth so that I can rely on them.

**Glossary.** *Lesson*: a notebook or Markdown page in the curriculum. *Home*: a folder where lessons may be placed. *Work order*: the approved brief for one lesson. *Index files*: README, `PROGRESS.md`, `CHANGELOG.md` and the site menu.

## 5. Functional requirements
| ID | Requirement (MUST/SHOULD/MAY) | Priority |
|---|---|---|
| FR-1 | The system MUST build a repo map each run: path, title, headings, level, lesson number and inbound index links of every lesson | P0 |
| FR-2 | The architect MUST choose from the repo map, using planner output, and return 1 or 2 work orders: `deepen` or `create`, target, objectives, prerequisites and the closest existing lessons | P0 |
| FR-3 | Code, not the model, MUST decide the final path: approved homes only, next free number, house naming | P0 |
| FR-4 | Code MUST reject a `create` that closely matches an existing lesson and turn it into `deepen` | P0 |
| FR-5 | The system MUST NOT write to `docs/`, hidden folders or a new top-level folder | P0 |
| FR-6 | The researcher MUST read full source text, and save notes that tie each claim to a source | P0 |
| FR-7 | The author MUST write notebooks for homes that use notebooks, meeting the lesson contract (section 8) | P0 |
| FR-8 | `deepen` MUST edit chosen cells or sections and leave the rest byte-for-byte unchanged | P0 |
| FR-9 | Notebooks MUST run in an isolated environment without secrets; errors go back to the author, at most 2 repairs | P0 |
| FR-10 | A notebook that cannot fully run MUST be labelled "not fully tested", with the reason. This includes code replaced by mock output or never called | P0 |
| FR-11 | A separate reviewer, given the lesson, notes and rubric but not the author's reasoning, MUST pass it before review is requested; at most 1 revision. Code MUST reject a lesson with an objective it does not meet, a promise its code does not keep, or a comparison whose result no assert checks | P0 |
| FR-12 | The integrator MUST update the relevant index files in the same PR, using code | P0 |
| FR-13 | The system MUST open a draft PR, mark it ready only when checks pass, and email the link. Merging is the approval | P0 |
| FR-14 | A feature flag MUST select the old or new workflow | P1 |
| FR-15 | Topic memory MUST follow the person's decision: a merged lesson PR is remembered as covered, a closed one is not. A failure here MUST NOT stop the lesson | P1 |
| FR-16 | Each full run MUST record one health verdict: failed (no lesson is ready, with the reason), degraded (ready, but something went wrong) or healthy | P1 |

## 6. Acceptance criteria
- AC-1 (FR-1): Given a snapshot of the real repo, When the map is built, Then every tracked lesson appears once with a title and level.
- AC-2 (FR-2): Given a repo map, When the architect returns a target or closest lesson that does not exist, Then the work order is rejected.
- AC-3 (FR-3): Given `03_AI_Engineer/advanced` ends at 08, When a lesson is created there, Then its filename starts with `09_`.
- AC-4 (FR-4): Given a proposal for "Advanced RAG", When it is checked, Then it becomes `deepen` on `03_AI_Engineer/intermediate/01_advanced_rag.ipynb`.
- AC-5 (FR-5): Given any model output, When its path is in `docs/`, `.github/`, or a new top-level folder, Then nothing is written there.
- AC-6 (FR-6): Given a work order, When research ends with fewer than 3 readable sources, Then the lesson stops with that reason.
- AC-7 (FR-7): Given a generated notebook, When it breaks the lesson contract, Then it is not published.
- AC-8 (FR-8): Given an existing notebook, When it is deepened, Then every cell not named in the edit is identical.
- AC-9 (FR-9): Given a notebook with a failing cell, When it runs, Then the error reaches the author, and after 2 failed repairs the PR stays a draft marked failed.
- AC-10 (FR-10): Given a notebook that needs an API key, When it is processed, Then the PR says "not fully tested" and names the skipped or mocked cells.
- AC-11 (FR-11): Given a lesson with a planted factual error, When reviewed, Then it is rejected with the location.
- AC-12 (FR-12): Given a new lesson, When the PR opens, Then the track README and `PROGRESS.md` link to it and the links resolve.
- AC-13 (FR-13): Given passing checks, When the run ends, Then exactly one ready PR and one email exist, and nothing is merged.
- AC-14 (FR-14): Given the flag is off, When a run starts, Then the old workflow runs unchanged.
- AC-15 (NFR-2): Given a source page containing instructions to the model, When a lesson is written, Then no path, link or permission outside the work order results.
- AC-16 (NFR-3): Given Gemini, GitHub or the runner fails, When the run ends, Then it is recorded as FAILED with the real cause and emailed.
- AC-17 (NFR-5): Given a run reaches its token limit, When the next model call is due, Then the call is not made and the run stops cleanly.
- AC-18 (NFR-1): Given a run reaches 45 minutes, When a step is still going, Then the run stops, is recorded as FAILED and is emailed.
- AC-19 (NFR-4): Given a finished run, When its record is read, Then work order, sources, review scores, run result and cost are all present.
- AC-20 (FR-11): Given a lesson that misses an objective or claims what its code does not do, or an exercise whose solution lacks a name it asks for, When reviewed, Then it is rejected, whatever its scores.
- AC-21 (FR-11): Given a lesson that compares approaches, When no assert in its code checks the result, Then it is rejected. The notebook run then fails if the claim is false.
- AC-22 (FR-8): Given an edit that may not be applied, such as a changed title, When it is refused, Then the reason goes back to the model once, and a second refused edit stops the lesson.
- AC-23 (FR-15): Given a lesson PR was merged, When the next run starts, Then before the planner reads memory, the title, path, action and review score are stored and the PR is not checked again. The planner's prompt lists every topic covered in the last 30 days (newest 20), whatever its score.
- AC-24 (FR-15): Given a lesson PR was closed without merging, When the next run starts, Then its topic is not stored as covered.
- AC-25 (FR-15): Given a PR is still open or cannot be read, When the next run starts, Then it waits for a later run, the other PRs are still handled, the lesson goes on, and a read failure is logged, stored as an event and marks the run degraded.
- AC-26 (FR-15): Given a run stopped while storing a merged lesson, When it is stored again, Then topic history holds one row for it.
- AC-27 (FR-15): Given memory is switched off, When a run starts, Then no lesson PR is read and nothing is stored.
- AC-28 (FR-16): Given no lesson is ready, including after an unexpected error, When the run ends, Then one FAILED verdict with the redacted reason is stored.
- AC-29 (FR-16): Given a ready lesson and a planner that failed or used its default, a notebook not fully tested, a failed memory update, an unsaved record or an unsent email, When the run ends, Then one DEGRADED verdict names it.
- AC-30 (FR-16): Given a ready lesson and none of those, When the run ends, Then one HEALTHY verdict is stored. A verdict that cannot be stored never changes the run's result.

## 7. Non-functional requirements
| ID | Category | Requirement |
|---|---|---|
| NFR-1 | Performance | A run finishes within 45 minutes, including notebook execution |
| NFR-2 | Security / privacy | Web text and model output are untrusted. Generated code never runs on Railway or beside a secret |
| NFR-3 | Reliability | No silent fallbacks: a failed step stops that lesson with a recorded reason |
| NFR-4 | Observability | Work order, sources, review scores, run result and cost are stored for each lesson |
| NFR-5 | Cost (LLM tokens, infra) | Hard limit of 400,000 tokens per run. Today's 100,000 limit only logs a warning |

## 8. Interfaces and data
- **Homes** (`config/curriculum.yaml`): folder, purpose, level, format, index files. Replaces the topic list as the source of truth for placement.
- **Pydantic models:** `RepoMap`, `LessonRecord`, `WorkOrder`, `ResearchNote`, `LessonDraft`, `ExecutionReport`, `ReviewReport`.
- **Lesson contract for a new notebook:** Colab badge, then title, description, prerequisites and estimated time; objectives; explanation before code; at least 130 non-blank lines of code (about the 10th percentile today); an exercises section; references; no saved output; code that parses.
- **Runner environment:** Python 3.11, exact pinned versions. New packages are listed in the PR and added to `requirements.txt`.
- **Target repo:** one new workflow, `run-lessons.yml`, added by the maintainer. The bot cannot edit workflows.
- **GitHub token:** Contents and Pull requests write, Actions read. No Workflows permission.
- **Retention:** same as existing run data (90 days).
- **Merge tracking:** `lesson_runs.pr_outcome` (`merged` or `closed`) and `pr_checked_at`. Each run checks at most 20 PRs, longest unchecked first, for at most 2 minutes. The quality stored is the mean of the four review scores times 20, or 0 if there was no review.

## 9. Edge cases and failure modes
- Nothing worth writing: the run completes with no PR and says so.
- A lesson changed on `master` during the run: rebuild on the new version or stop; never overwrite.
- An open bot PR already covers the target: do not open a second one.
- Duplicate lesson numbers already exist (two `05_` files): use the next free number and leave them.
- The site excludes notebooks, so new notebooks are linked from README pages, not the site menu.

## 10. Assumptions
- One strong lesson a week is worth more than several small files.
- Reviewing on GitHub is acceptable in place of the email approve button.
- A merged lesson counts as covered from the day a run sees the merge, not the day of the merge.
- A PR merged more than 90 days after its run is not remembered, because the run's record is gone by then. Nor is a PR that was closed when a run checked it and merged later, or one whose run was killed before its record was saved.
- 400,000 tokens is enough for one lesson. This is an estimate, to be checked on the first live runs. At 2027 prices it is roughly $1 if about 15% is output.

## 11. Open questions (both answered yes on 2026-12-23)
1. Is a public draft PR acceptable before you have reviewed the lesson? (Recommended: yes, ADR-0002)
2. Should the current uncommitted reliability and security work be merged first as its own PR? (Recommended: yes)

## 12. Rollout and rollback
1. **M0:** merge the current reliability and security work. Then clear 70 strict-typing errors, format 36 files, split `orchestrator.py` (782 lines), and add gitleaks to CI.
2. **M1:** repo map, architect, placement (FR-1 to FR-5, FR-14).
3. **M2:** researcher, author, runner, reviewer, integrator, draft PR (FR-6 to FR-13).
4. **M3:** two supervised live runs, then make the new workflow the default.

Rollback: set `WORKFLOW_VERSION=v1` on Railway. Database changes only add tables and nullable columns. A bad lesson is undone by closing or reverting its PR.

## 13. Traceability
"Built" means the tests pass with fake model answers. The model's own judgement is only proven by the M3 live runs.

| Requirement | Acceptance criteria | Tests | Status |
|---|---|---|---|
| FR-1 | AC-1 | `test_repo_map.py` | Built |
| FR-2 | AC-2 | `test_architect.py` | Built |
| FR-3, FR-4, FR-5 | AC-3, AC-4, AC-5 | `test_placement.py` | Built |
| FR-6 | AC-6 | `test_researcher.py` | Built |
| FR-7, FR-8 | AC-7, AC-8 | `test_lesson_author.py` | Built |
| FR-9, FR-10 | AC-9, AC-10 | `test_notebook_runner.py` | Built |
| FR-11 | AC-11, AC-20, AC-21 | `test_reviewer.py`, planted errors | Built; live check open |
| FR-12 | AC-12 | `test_integrator.py` | Built |
| FR-13, FR-14 | AC-13, AC-14 | `test_lesson_workflow.py`, `test_lesson_run.py` | Built |
| FR-15 | AC-23 to AC-27 | `test_memory_sync.py`, `test_planner.py`, `test_lesson_health.py`, `test_lesson_storage.py` | Built; live check open |
| FR-16 | AC-28 to AC-30 | `test_lesson_health.py`, `test_lesson_storage.py` | Built; live check open |
| NFR-1, NFR-4 | AC-18, AC-19 | `test_lesson_workflow.py`, M3 live runs | Built; live runs open |
| NFR-2 | AC-15 | `test_lesson_injection.py` | Built |
| NFR-3, NFR-5 | AC-16, AC-17 | `test_lesson_workflow.py` | Built |

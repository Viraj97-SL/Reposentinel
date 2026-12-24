# Changelog
Format: Keep a Changelog. Versioning: SemVer.

## [Unreleased]
### Added
- New lesson workflow, now the default (`WORKFLOW_VERSION=v1` goes back): it picks a lesson from a map of the curriculum, writes a full notebook, runs it on GitHub without secrets and opens one draft PR.
- Midweek key check: on Wednesdays the job tests every key and service, and emails only about problems (`RUN_MODE`).
- GitHub App sign-in, which does not expire. The personal token still works.
- A lesson that fails before its pull request exists is continued once by the next run, without repeating model calls.
- Outdated-code detector (`OUTDATED_LESSONS`, `report` by default): it finds lessons that teach removed APIs or retired models, and can repair a broken one instead of adding a new lesson.
- Duplicate checks: a topic that a lesson already covers becomes an edit of that lesson.
- `lesson_runs` table with the work order, sources, scores, run result and cost of each lesson.
- Topic memory for the lesson workflow: a merged lesson pull request is recorded as covered at the next run; a closed one is not.
- A health verdict (healthy, degraded or failed) for every lesson run.
- Spec-driven project kit: CLAUDE.md, slash commands, spec, ADR, threat model, test strategy and PR templates.
- Failure emails for startup and publishing errors, a Gemini key check, and a GitHub token expiry warning.
- Official documentation: research starts from the pages of 73 listed technologies, and each lesson says which version it was written for. A technology that is not on the list is refused. [SPEC-005]
- Claim reviewer (`LESSON_REVIEWER=claims`, off by default): it lists what a lesson claims and judges each claim with only the cells and the source behind it. [SPEC-005]
- Claim tests (`CLAIM_TESTS`, off by default): hidden tests on GitHub try to break the lesson's main claims about its code. They are advice and never stop a lesson. [SPEC-005]
- "Check these first" at the top of each pull request: the few places where a person should look. [SPEC-005]
- Second look at each claim (`CLAIM_ADVICE`, on by default): after a lesson passed, the claim reviewer checks it once more, and its doubts open "Check these first" with their reasons. They never stop a lesson. [SPEC-005]
- Reviewer benchmark: `python -m reposentinel.evals.lesson_benchmark` measures a reviewer on six real lessons with 81 known errors. It asks a paid model, so it only runs by hand. [SPEC-005]
- Model calls and rejected drafts are stored for 90 days, so a wrong lesson can be explained later. [SPEC-005]
- Rules from corrections: when you change a lesson before merging it, the bot proposes up to three rules by email. An approved rule goes to the author and the reviewer of every lesson it fits. `GET /rules` lists them and `POST /rules/{id}/retire` stops one. [SPEC-006]
- Re-check of merged lessons (`LESSON_RECHECK`, `report` by default): the run email lists lessons that are 180 days old, or whose technologies have a new major release. `fix` gives one of them the weekly slot, at most once in four weeks. [SPEC-006]
- Wednesday plan (`LESSON_PLAN`, on by default): after the key check, a small run picks the next lesson and emails it. You can reject it, which keeps the topic away for eight weeks, or write how to narrow it. Without an answer, Sunday's run writes it if it still fits. [SPEC-006]
### Changed
- The README describes the current lesson workflow. The old one moved to `docs/WORKFLOW_V1.md`.
- CI now also checks formatting, strict typing and leaked secrets.
- `orchestrator.py` split into smaller modules, with no behaviour change.
- The lesson reviewer checks what a lesson promises against its code, and rejects a comparison that no assert proves or an exercise that its solution does not answer.
- Default model is `gemini-3.8-flash`; `gemini-2.5-pro` was retired.
- Monitoring endpoints need `API_AUTH_TOKEN`.
### Fixed
- An edit that is refused, such as a changed lesson title, goes back to the model once instead of ending the run.
- A rejected lesson can be revised: the overview may be corrected, answers with line breaks are read, and the next run revises it instead of only asking the reviewer again.
- Research keeps real quotes from pages with links or escaped characters inside a sentence.
- A lesson waiting in any open pull request is not written a second time, whoever opened it.
- An edit no longer joins the lines of lists that it did not change.
- A stray control character in a code cell no longer crashes the review.
- Topic memory works with every reviewer, and a failed memory update shows in the run's health.
- Truncated or failed model output can no longer overwrite existing files.
- QA checks that could not run no longer count as passed.
### Security
- Approval links need a confirming click, and tokens are hashed and single-use.
- Generated Markdown is limited to known links and safe paths.
- Vulnerable dependencies upgraded; container runs as a non-root user.
### Removed

# Changelog
Format: Keep a Changelog. Versioning: SemVer.

## [Unreleased]
### Added
- New lesson workflow, now the default (`WORKFLOW_VERSION=v1` goes back): it picks a lesson from a map of the curriculum, writes a full notebook, runs it on GitHub without secrets and opens one draft PR.
- Midweek key check: on Wednesdays the job tests every key and service, and emails only about problems (`RUN_MODE`).
- GitHub App sign-in, which does not expire. The personal token still works.
- A lesson that fails before its pull request exists is continued once by the next run, without repeating model calls.
- Outdated-code detector, off by default (`OUTDATED_LESSONS`): it finds lessons that teach removed APIs or retired models, and can repair a broken one instead of adding a new lesson.
- Duplicate checks: a topic that a lesson already covers becomes an edit of that lesson.
- `lesson_runs` table with the work order, sources, scores, run result and cost of each lesson.
- Topic memory for the lesson workflow: a merged lesson pull request is recorded as covered at the next run; a closed one is not.
- A health verdict (healthy, degraded or failed) for every lesson run.
- Spec-driven project kit: CLAUDE.md, slash commands, spec, ADR, threat model, test strategy and PR templates.
- Failure emails for startup and publishing errors, a Gemini key check, and a GitHub token expiry warning.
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
- A lesson waiting in an open pull request is not written a second time.
- Truncated or failed model output can no longer overwrite existing files.
- QA checks that could not run no longer count as passed.
### Security
- Approval links need a confirming click, and tokens are hashed and single-use.
- Generated Markdown is limited to known links and safe paths.
- Vulnerable dependencies upgraded; container runs as a non-root user.
### Removed

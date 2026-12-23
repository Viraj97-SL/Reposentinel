# Learnings Log
Newest first. Recurring learnings get promoted to rules in CLAUDE.md.

## 2026-12-23: The first live notebook run found what offline tests missed
- Context: first run of `run-lessons.yml` on GitHub (SPEC-001, T2.8)
- What happened: a correct lab was reported as failed
- Root cause: a skipped API call left an object empty, and the next cell still used it
- Lesson: try a new check on real content before trusting its verdict
- Action taken: `key_gate.py` skips cells that use such objects; regression test added. The same run exposed real bugs in four existing notebooks
- Tags: #testing #infra

## 2026-12-23: The bot never understood the target repo's structure
- Context: reviewing all bot PRs before SPEC-001
- What happened: 50 of 53 file changes landed in a parallel `docs/` tree
- Root cause: folders were matched on words in their names, and the model never saw the lessons
- Lesson: check output against the real target repo, not only against unit tests
- Action taken: SPEC-001, ADR-0001
- Tags: #llm #data

## 2026-12-22: Two dead credentials looked like a quality failure
- Context: diagnosing failed weekly runs
- What happened: runs reported "QA score 0.0", or crashed with no email
- Root cause: expired GitHub token and rejected Gemini key; errors were replaced by defaults
- Lesson: check credentials at startup and report the original error
- Action taken: startup checks, failure emails and regression tests added
- Tags: #infra #llm

<!-- Entry template
## YYYY-MM-DD: <short title>
- Context: what I was doing (SPEC/task)
- What happened: symptom
- Root cause:
- Lesson:
- Action taken: (code fix, test added, rule added to CLAUDE.md, ADR)
- Tags: #testing #infra #llm #data
-->

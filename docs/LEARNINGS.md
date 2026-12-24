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

## 2026-12-23: Reviews found what fakes could not
- Context: SPEC-001, joining the lesson workflow
- What happened: 900 tests passed while the model was never told the shape of its answer, and code blocks with unusual fences skipped every safety check
- Root cause: fake models answer correctly whatever they are asked, and the fence check used a pattern instead of a Markdown parser
- Lesson: test the prompt as well as the answer, and use a real parser for anything that decides safety
- Action taken: tests for both; two live runs are required before v2 becomes the default
- Tags: #testing #llm #security

## 2026-12-23: A model reviewer gave 5/5 to lessons that were wrong
- Context: SPEC-001, the first supervised live runs
- What happened: lessons promised Celery but used lists, listed methods they did not handle, and taught a "compaction" that used 12 times more tokens than none. All scored 5/5 and their notebooks ran without errors
- Root cause: a model reads what code intends, not what it does, and a notebook that runs proves nothing about its claims
- Lesson: ask for evidence that code can check (a quoted line, an assert, a name), and measure the reviewer on real lessons as well as on short planted errors
- Action taken: AC-20 and AC-21; report in `docs/evals/reports/2026-12-23-reviewer.md`
- Tags: #llm #testing

## 2026-12-24: Features built apart broke where they met
- Context: SPEC-005 and SPEC-006, built by several agents in parallel
- What happened: each part passed its own tests, but the claim reviewer gave no scores, so topic memory rejected its lessons and the pull request showed "None". The claim reviewer also did not know the approved rules
- Root cause: the parts agreed on types, not on which fields may be empty
- Lesson: after each merge, run the full suite and follow one lesson through every part that reads its result
- Action taken: scores are optional where they are read, with tests for both reviewers
- Tags: #testing #process

## 2026-12-24: Masking a secret twice broke the text around it
- Context: SPEC-005, "Check these first"
- What happened: text was masked, escaped and masked again; the second pass removed a closing backtick, so untrusted text could leave its code span
- Root cause: masking was assumed to change nothing on text that is already masked
- Lesson: a function that is applied twice needs a test that the second time changes nothing
- Action taken: fixed in `lessons/draft_pr.py`, with a property test
- Tags: #security

<!-- Entry template
## YYYY-MM-DD: <short title>
- Context: what I was doing (SPEC/task)
- What happened: symptom
- Root cause:
- Lesson:
- Action taken: (code fix, test added, rule added to CLAUDE.md, ADR)
- Tags: #testing #infra #llm #data
-->

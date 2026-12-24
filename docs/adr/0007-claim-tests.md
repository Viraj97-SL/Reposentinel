# ADR-0007: Test a lesson's claims with hidden tests in the existing Actions job
- Status: Proposed
- Date: 2026-12-24
- Deciders: Viraj
- Related: SPEC-005 (FR-13, FR-14, NFR-1, NFR-2, AC-17, AC-18, AC-19), ADR-0002, ADR-0005

## Context
Lessons ran without errors and were still wrong: approvals that could be bypassed, `"ip" in text` matching "description", a benchmark that measured nothing. A reviewer that reads code misses such cases; a test that tries them does not. Generated code may only run in the learning repo's Actions job (ADR-0002), and a run has 400,000 tokens and 45 minutes.

`run-lessons.yml` uses `pull_request` without `types`, so it starts on `opened`, `synchronize` and `reopened`, not on `edited`. The event file holds the description as it was at that moment, and a re-run gets the same file again. A changed description therefore reaches a run only if it is changed **before** the next commit.

## Options considered
### Option A: Commit the tests to the pull request's branch
Pros: no transport to build. Cons: they are no longer hidden, a person has to remove them before merging, and the bot may only write lesson folders. Cost: none. Risk: tests end up in the learning repo.
### Option B: A second workflow, started by the bot
Pros: clean input. Cons: needs the Actions write permission, a second job and more waiting. Cost: more Actions minutes. Risk: a stronger token.
### Option C: A hidden block in the description, read from the event file
Pros: no new permission, file, job or trigger. Cons: limited size; the description has to be updated before a repair is committed. Cost: one model call. Risk: anybody can write a description.

## Decision
We choose Option C, because it needs no new permission and works with the present trigger.

- **Writing.** One model call sees at most five confirmed central claims, and names and signatures, never bodies, values or docstrings. Code drops tests that do not parse, check nothing, use unknown names or are unsafe. After a repair the same tests are fitted to the new code, without another call.
- **Breaking.** Code, not the model, breaks the proof line: a condition is turned round, a limit is moved, a call is left out. If the line is an assert, what it checks is broken, because an assert turned round always fails. If the test and the lesson's own asserts all still pass, the claim is **not proven**. A line that cannot be broken in a way that runs is not proven either.
- **Transport.** Compressed JSON in base64 inside an HTML comment: at most 24,000 characters, 100,000 unpacked. It names the notebook, its SHA-256 and the time to stop. The final description no longer has it.
- **Running.** `claim_tests.py` starts only after the lesson has passed **and its result was uploaded**. Every test, and every broken version, gets a fresh process, a fresh copy of the repository, resource limits and at most 90 seconds; all together get 5 minutes. They stop before the job's limit and before the bot's deadline.
- **Results.** A second artifact holds the same result file as schema version 2, with `claim_tests` added. The first artifact stays version 1 and is the only source for the lesson's result. So an old runner works with a new bot, and a new runner with an old bot.
- **Advice.** The results are a section of the pull request. They never block, repair or fail a lesson.
- `CLAIM_TESTS` is `off` by default and needs `LESSON_REVIEWER=claims`.

### Why the description gives an attacker nothing new
Whoever opens a pull request already decides what runs in this job: the notebook is code. The job has no secrets and a read-only token, and claim tests run in the same job with the same rights. One difference matters: a person who approves a first run from a fork reads the diff, not a hidden comment. So the script accepts a block only if the branch is in the learning repo itself and starts with `reposentinel/`, which needs write access. The block is never part of a command or a workflow expression; its size, encoding, shape and hash are checked before anything runs.

## Consequences
- Positive: a claim is confronted with a case that breaks it, and an empty check is noticed.
- Negative / accepted trade-offs:
  - Quality is unmeasured: only fake models have written tests. A wrong test can call a true claim broken, which is one reason why the results are only advice.
  - "Held" means one test and one break, not proof for every input.
  - The tests share a machine and a user with the job. Code that sets out to stop the runner itself could still make the job fail, exactly as a notebook can. Ordinary code cannot change the uploaded result, but hostile code with control of the machine could replace it, as a notebook can already forge its own.
  - The job takes up to 5 minutes longer. Lessons that load slowly get fewer tests.
  - Cells run without Jupyter for claim tests. A lesson that needs more of it than magics, `display` and top-level `await` is reported as not run.
- Rollback: `CLAIM_TESTS=off`. The new runner files can stay.
- Follow-ups and revisit trigger: measure false alarms on real lessons before turning it on for good. Choose another transport if tests often do not fit.

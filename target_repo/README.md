# Files for the learning repository

RepoSentinel cannot edit workflows. A maintainer of `AI-ML-DS-Learning-Hub` adds these once.

## Install

1. Copy `.github/workflows/run-lessons.yml` and the three files in
   `.github/scripts/` into the learning repo, keeping the paths.
2. Merge them to `master` in their own pull request. The workflow runs the scripts from the
   **base branch**, so it works for pull requests opened after this merge.
3. In Settings > Actions > General, keep "Read repository contents" as the default workflow
   permission, and require approval for workflows from first-time contributors.
4. Do not add secrets for this workflow.

## Update an existing installation

For claim tests (RepoSentinel SPEC-005, ADR-0007), which are optional:

1. Copy these three files again, in one pull request, and merge it to `master`:
   - `.github/workflows/run-lessons.yml` (changed)
   - `.github/scripts/run_lessons.py` (changed)
   - `.github/scripts/claim_tests.py` (new)

   `key_gate.py` has not changed.
2. Pull requests that were opened before this merge go on without claim tests: their runs use the
   scripts of their old base commit.
3. Then set `CLAIM_TESTS=on` and `LESSON_REVIEWER=claims` for RepoSentinel.

The order of the bot and this update does not matter. With the old files, lessons work
as before and the claim tests are shown as "not run". No setting, secret or permission changes.
To go back, set `CLAIM_TESTS=off`; the new files can stay.

## What it does

On a pull request that changes a `.ipynb` file it runs each notebook whose cells changed
(5 minutes each, 18 minutes in total), writes a job summary and uploads
`lesson-run-results/results.json`.

| Result | Meaning | Job |
|---|---|---|
| passed | Every cell ran | green |
| not fully tested | Code needing an API key was skipped or never called | green |
| failed | A cell raised an error | red |
| timed out | A time limit was reached | red |

A green job does not mean every line ran: read the summary.

If a pull request of the bot brings claim tests, they run after a lesson has passed, for up to
5 minutes, and are uploaded as `claim-test-results/results.json` (schema version 2). They cannot
turn the job red. Blocks in pull requests from forks or other branches are ignored.

## Limits

- Calls needing a key are found by reading the code (known client classes) and from
  missing-key errors at run time. An unknown client that hides its own errors can pass.
- Notebooks and their packages are untrusted code on a throwaway runner with a read-only
  token. They share that runner with the script, so a hostile notebook could forge the
  results. RepoSentinel rejects results that disagree with the job's conclusion, but a
  review of the diff is still required.
- Only the root `requirements.txt` is read, for version ranges of imported packages.
- GPU notebooks are not supported.

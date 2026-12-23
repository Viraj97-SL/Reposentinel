# ADR-0002: Run notebooks in GitHub Actions on a draft PR
- Status: Proposed
- Date: 2026-12-23
- Deciders: Viraj
- Related: SPEC-001 (FR-9, FR-10, FR-13)

## Context
Lessons must be proven to run, but the code is written by a model that has read untrusted web pages. Railway holds every production secret. Most past runs were never approved by email.

## Options considered
### Option A: Run on Railway in a subprocess
Pros: fastest and simplest. Cons: generated code runs beside the database, GitHub and Gemini credentials. Cost: none extra. Risk: unacceptable.
### Option B: Hosted sandbox such as E2B or Modal
Pros: strong isolation, quick repairs, nothing public until it passes. Cons: new vendor, key and bill. Cost: usage-based. Risk: another service that can expire or fail.
### Option C: GitHub Actions in the learning repo, on a draft PR
Pros: a fresh machine each time, no new vendor, logs beside the diff, and the same check protects human PRs. Cons: slower, and unreviewed drafts are public. Cost: standard runners are free for public repositories. Risk: the workflow must be locked down.

## Decision
We choose Option C. The workflow uses the `pull_request` event, a read-only token, no secrets, a time limit and pinned actions. The bot cannot edit workflow files. The draft PR replaces email approval, and merging is the approval.

## Consequences
- Positive: you review a real diff with run evidence, and a missed email no longer wastes the run.
- Negative / accepted trade-offs: failed drafts are visible in public. GPU and paid-API notebooks are only partly tested.
- Follow-ups and revisit trigger: move to Option B if repairs regularly exceed the 45-minute run limit, or public drafts become a problem. Remove the email approval endpoints once the new workflow is the default.

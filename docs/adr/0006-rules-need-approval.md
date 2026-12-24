# ADR-0006: Rules learned from corrections need the owner's approval
- Status: Accepted
- Date: 2026-12-24
- Deciders: Viraj
- Related: SPEC-006 (FR-1 to FR-8, NFR-1, NFR-2), ADR-0004

## Context
A person corrects the bot's lessons before merging them, and the next lesson repeats the mistake. A model can turn a correction into a short rule. Such a rule steers every later lesson, so a wrong or planted one does lasting damage. The text it comes from is a merged pull request, which can hold anything.

## Options considered
### Option A: Apply drafted rules at once
Pros: no work for the owner. Cons: one bad draft, or an instruction hidden in a lesson, changes all later lessons without anybody noticing. Risk: high.
### Option B: The owner approves each rule through a link in an email
Pros: a person reads the exact text before it is used; the flow is already known from `/approve`. Cons: rules wait for an answer; a new public endpoint and token table. Cost: small.
### Option C: Rules in a file, changed by pull request
Pros: history and review in git. Cons: more work for each rule, repeats are hard to count, and the bot would need to write to its own repository. Risk: wider permissions.

## Decision
We choose Option B. A model proposes, code checks the form, and only a confirmed link makes a rule active. The bearer token can list and retire rules.

- The drafting model sees only the correction. Counting repeats is a second call, because it needs the approved rules.
- The text of a rule is stored once and never edited. The email, the confirmation page and the prompts all use it.
- A rule reaches a prompt only through the `rules` parameter of `write_lesson` and of the reviewer. Without rules the prompts are the same as before, byte for byte.
- A name or phrase that must not appear is stored as a text check, but only if the person really removed it. Code enforces it.
- Tokens hold a kind, a subject and an action, so that lesson plans can use the same links.

## Consequences
- Positive: no rule is used that nobody read, and each one can be traced to a pull request and retired.
- Negative / accepted trade-offs:
  - An unanswered rule is not used. It is sent twice, and after that it only shows in `GET /rules`.
  - Whoever can read the owner's mailbox can approve a rule.
  - Drafting has its own small model client (`lessons/rule_model.py`), because the lesson client reserves more tokens for thinking than a lesson's rules may cost in total.
- Follow-ups and revisit trigger: reconsider if more than ten approved rules often fit one lesson, or if most drafted rules are rejected.

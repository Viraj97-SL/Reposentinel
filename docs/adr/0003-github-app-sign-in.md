# ADR-0003: Sign in to GitHub as an App, with the personal token as fallback
- Status: Accepted
- Date: 2026-12-23
- Deciders: Viraj
- Related: SPEC-002 (FR-3)

## Context
An expired personal token stopped the pipeline three times in 2026. Tokens that never expire are a larger risk if leaked.

## Options considered
### Option A: Keep the personal token, with warnings
Pros: nothing to set up. Cons: still expires, and acts as the maintainer. Risk: a missed warning stops the pipeline again.
### Option B: GitHub App installed on the learning repo only
Pros: tokens last one hour and renew themselves; access is limited to one repo; pull requests are clearly from a bot. Cons: one-time setup, and a private key to protect.

## Decision
We choose Option B, and keep the personal token as a fallback while the App is not set up. The App gets Contents and Pull requests (write) and Actions (read), and nothing else.

## Consequences
- Positive: no expiry date to miss, and a leaked token is useful for an hour at most.
- Negative / accepted trade-offs: the private key does not expire, so a leak must be handled by revoking it.
- Revisit trigger: remove the personal token once the App has worked for a month.

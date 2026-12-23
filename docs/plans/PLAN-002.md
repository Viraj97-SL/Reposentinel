# PLAN-002: Operations resilience
| Field | Value |
|---|---|
| Status | Approved |
| Spec | SPEC-002 (Approved 2026-12-23) |
| Decisions | ADR-0003 |

## Approach
Three separate changes, each its own pull request, in order of value.

## Tasks
- [x] T1 Midweek key check (FR-1, FR-2, NFR-1, NFR-2): `services/key_check.py`, `RUN_MODE`, then the Railway schedule
- [x] T2 GitHub App sign-in with the personal token as fallback (FR-3): `services/github_client.py`, `settings`, `preflight`
- [x] T3 Continue a lesson after a failure (FR-4): saved progress in Postgres, used for 15 days

## Data and API changes
- `RUN_MODE`: `auto` (default: checks on Wednesday, a full run on other days), `run` or `check`.
- T2: `GITHUB_APP_ID`, `GITHUB_APP_PRIVATE_KEY`. The installation ID in the spec is looked up instead, so there is one less value to copy.
- T3: one new table. Nothing existing changes.

## Risks
| Risk | Response |
|---|---|
| The check itself fails quietly | Any failed check, or an unsent email, exits with an error that Railway shows |
| A short outage causes a false alarm | Three attempts before reporting |
| A manual start on a Wednesday only checks | `RUN_MODE=run` forces a full run |

## Test plan
See the traceability table in SPEC-002. No new packages.

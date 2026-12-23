# Test Strategy

## Levels
| Level | Scope | Tools | Runs |
|---|---|---|---|
| Unit | Repo map, placement, notebook edits, parsers | pytest, hypothesis (to be added) | every commit |
| Integration | Postgres and approval flow | pytest, Postgres container (to be added) | every PR |
| Contract | Model output and API schemas | pydantic | every PR |
| End-to-end | Full run with simulated Gemini and GitHub | pytest | every PR |
| Evals (AI) | Architect, author and reviewer quality | golden set + scorers | every PR touching prompts/models |

## Gates
- Coverage 85% overall (this repo's existing gate, above the template's 80%), 90% on changed lines
- Zero failing tests; flaky tests quarantined with an issue within 24h
- ruff, format, mypy --strict, bandit, pip-audit and gitleaks clean. Strict typing, formatting and gitleaks join CI in M0

## Test data
Synthetic fixtures; no production PII. A pinned snapshot of the public learning repo's file list, titles and headings drives the repo map and placement tests.

## AI evaluation
- Golden set: docs/evals/golden.jsonl (input, expected, rubric), versioned. To be created in M1
- Placement: correct home on at least 95% of cases, and 0 duplicate lessons
- Reviewer: catches at least 90% of planted errors, and rejects no more than 10% of good lessons
- Groundedness: at least 90% of factual claims supported by saved notes
- No more than 2% regression vs main
- Red-team set: injected instructions in web pages, hostile links, path escapes, secret-reading notebook code
- Reports saved to docs/evals/reports/YYYY-MM-DD.md

Thresholds are starting targets, to be reset after the first measured baseline.

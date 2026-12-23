# CLAUDE.md: Project Constitution

## Project context
- Name: RepoSentinel
- Purpose: Keep the AI-ML-DS-Learning-Hub curriculum current by researching, writing, testing and proposing complete lessons as reviewed pull requests.
- Stack: Python 3.11, LangGraph, Gemini (langchain-google-genai), FastAPI, PostgreSQL (psycopg2), PyGithub, Docker, Railway
- Environments: local, production (Railway; a push to main deploys). There is no staging environment.
- Owner: Viraj
- Key docs: docs/specs/, docs/adr/, docs/TEST_STRATEGY.md, docs/THREAT_MODEL.md, docs/LEARNINGS.md

## Operating mode: spec-driven development
Work moves through gates. Never skip a gate. Stop and wait for my approval at each one marked [STOP].
1. SPEC: write or update docs/specs/SPEC-xxx.md. Every requirement gets an ID (FR-n, NFR-n) and testable acceptance criteria. [STOP]
2. PLAN: write docs/plans/PLAN-xxx.md: affected modules, data/API changes, task list (each task under ~half a day), risks, test plan mapped to requirement IDs. Create an ADR for any significant decision. [STOP]
3. IMPLEMENT: one task at a time. Write failing tests first, then the minimum code to pass, then refactor.
4. VERIFY: run lint, type check, tests, security scan. Paste the actual command output. Never claim a check passed without running it.
5. DOCUMENT: update CHANGELOG (Unreleased), README if setup or usage changed, LEARNINGS if anything surprised you, spec status.
6. REVIEW: self-review against the Definition of Done below, then summarise the change. [STOP]

If a request is ambiguous, ask up to 3 focused questions. If you proceed on an assumption, record it in the spec under "Assumptions".

## Coding standards
- Readable over clever. Functions do one thing; aim for under 40 lines.
- Full type hints; mypy --strict must pass. Pydantic models at every boundary (API, config, LLM output, external data).
- Config via environment (pydantic-settings). No hard-coded URLs, keys or magic numbers.
- Errors: no bare except, no silent swallowing. Raise domain-specific exceptions; handle at the boundary.
- Logging: structured (JSON), with request/trace IDs. Never log secrets, tokens or PII.
- Dependencies: justify every new package in the PLAN (why, maintenance status, licence). Pin versions.
- Keep changes scoped to the task. No drive-by refactors; list them as follow-ups instead.
- Naming: descriptive, domain language from the spec glossary.

## Testing rules
- Test pyramid: many unit, some integration, few end-to-end.
- Each acceptance criterion maps to at least one named test. Reference the requirement ID in the test docstring.
- Coverage: 80% minimum overall, 90% on changed lines.
- Cover edge cases and failure paths, not only happy paths. Use property-based tests (hypothesis) for parsers and transforms.
- External services are mocked in unit tests and real (containers) in integration tests.
- AI/LLM features: maintain a golden eval set in docs/evals/; regressions against thresholds block merge.
- NEVER modify or delete a test to make it pass unless the spec changed. Say so explicitly if it did.

## Security rules
- Secrets only in env / secret manager. .env is gitignored; keep .env.example updated.
- Validate and sanitise all input. Parameterised queries only. Least-privilege DB roles and API keys.
- AuthN/AuthZ checks on every endpoint; deny by default.
- Run pip-audit (or npm audit) and gitleaks before marking a task done.
- LLM-specific: treat all retrieved and user content as untrusted (prompt injection). Validate model output against schemas before use. Tools/agents get the minimum permissions needed. Redact PII before sending to third-party models. Cap tokens and cost per request.
- Update docs/THREAT_MODEL.md when adding a new trust boundary, data store, external integration or agent tool.

## Documentation and change management
- Conventional Commits: feat:, fix:, refactor:, test:, docs:, chore:, sec:. Reference the spec ID (e.g. feat(auth): add refresh tokens [SPEC-004]).
- Branches: feat/SPEC-xxx-short-name, fix/<issue>-short-name.
- CHANGELOG follows Keep a Changelog; every user-visible change goes under Unreleased.
- ADR required when: choosing or replacing a framework, DB, model or vendor; changing an API contract; introducing a new architectural pattern; accepting a known trade-off or tech debt.
- LEARNINGS entry required when: a bug took over 30 minutes to diagnose, an assumption was wrong, or a tool/library behaved unexpectedly. If a learning recurs twice, propose a new rule for this file.

## Definition of Done
- [ ] Spec acceptance criteria all met and traced to tests
- [ ] Lint (ruff), format, type check (mypy) clean
- [ ] Tests pass; coverage thresholds met
- [ ] Security scans clean or findings documented with justification
- [ ] No secrets, debug prints, commented-out code or TODOs without an issue link
- [ ] CHANGELOG, README, ADR, LEARNINGS updated as applicable
- [ ] Observability: logs/metrics for new failure modes
- [ ] Rollback path described for risky changes

## Never
- Commit secrets, disable lint/type rules inline without a justification comment, weaken tests, push directly to main, add dependencies silently, or report a check as passing without evidence.

## Commands
- Install: poetry install
- Test: poetry run pytest tests/ --cov=src/reposentinel --cov-fail-under=85
- Lint/type: poetry run ruff check src tests && poetry run ruff format --check src tests && poetry run mypy --strict src
- Security: poetry run pip-audit && poetry run bandit -r src -ll && gitleaks detect
- Run locally: docker compose up -d && poetry run python -m reposentinel.agents.orchestrator

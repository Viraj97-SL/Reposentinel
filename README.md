# RepoSentinel

[![CI](https://github.com/Viraj97-SL/Reposentinel/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Viraj97-SL/Reposentinel/actions/workflows/ci.yml)
![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![Gemini](https://img.shields.io/badge/LLM-Gemini-4285F4?logo=googlegemini&logoColor=white)
![LangChain](https://img.shields.io/badge/LangChain-LangGraph-1C3C3C?logo=langchain&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-4169E1?logo=postgresql&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-2496ED?logo=docker&logoColor=white)
![Railway](https://img.shields.io/badge/Deployed_on-Railway-0B0D0E?logo=railway&logoColor=white)

**An agentic AI system that writes, reviews and tests lessons for a learning repository.** RepoSentinel keeps a learning repository current. Once a week it picks a topic, researches it, writes one complete lesson, tests the notebook and opens **one pull request**. A person reads the lesson and merges it. Nothing is merged automatically.

It maintains the [AI/ML/DS Learning Hub](https://github.com/Viraj97-SL/AI-ML-DS-Learning-Hub).

| | |
|---|---|
| **Sunday 08:00 UTC** | Full run: one lesson, one pull request, one email |
| **Wednesday 08:00 UTC** | Checks that every key and service works, and emails only about problems. Then it plans the next lesson and emails you the plan, so that you can reject or narrow it |
| **Cost** | About $0.22 to $0.42 for a new lesson written in one run ([report](docs/evals/reports/2026-12-23-reviewer.md)), and about $0.10 more for the second look at its claims (`CLAIM_ADVICE`) |
| **Limits** | 45 minutes and 400,000 tokens per run |

> **Read every lesson before you merge it.** The automatic reviewer catches many mistakes, but in supervised runs it also gave full marks to lessons with factual errors.

## Contents

- [How a run works](#how-a-run-works)
- [The agents](#the-agents)
- [Technology](#technology)
- [Evidence](#evidence)
- [What keeps lessons correct and safe](#what-keeps-lessons-correct-and-safe)
- [When something goes wrong](#when-something-goes-wrong)
- [Outdated lessons](#outdated-lessons)
- [Setup](#setup)
- [Configuration](#configuration)
- [Deployment (Railway)](#deployment-railway)
- [Monitoring API](#monitoring-api)
- [Project structure](#project-structure)
- [Tests and CI](#tests-and-ci)
- [Documentation](#documentation)

## How a run works

```mermaid
flowchart TD
    A[Read the learning repo] --> B[Choose one lesson]
    B --> C[Research full sources]
    C --> D[Write or edit the lesson]
    D --> E{Reviewer}
    E -- rejected, one revision --> D
    E -- passed --> F[Open a draft pull request]
    F --> G{Run the notebook on GitHub}
    G -- failed, up to two repairs --> D
    G -- passed --> J[Look at each claim once more, as advice]
    J --> H[Mark the pull request ready and send one email]
    H --> I[A person reads and merges it]
```

1. **Read:** maps every existing lesson, its outline and the index pages that link to it.
2. **Choose:** the model proposes a lesson and code checks it. If a lesson already covers the topic, the run improves that lesson instead of adding a second one. Code also picks the folder and file name, from the approved folders in [`curriculum.yaml`](src/reposentinel/config/curriculum.yaml).
3. **Research:** reads full sources found through Tavily and arXiv, and keeps only claims whose quote appears word for word in a source.
4. **Write:** a new notebook, or edits to chosen cells. Every cell that is not named in an edit stays identical.
5. **Review:** a separate model call scores the lesson, and code decides whether it passes.
6. **Publish:** one commit on a draft pull request, with the lesson and its entries in the index pages.
7. **Test:** the learning repo runs the notebook on GitHub Actions without any secrets.
8. **Look again:** a second reviewer judges each claim of the finished lesson. Its doubts open "Check these first" in the pull request, and never stop the lesson.

## The agents

All roles use the same Gemini model, but in separate calls, each with one narrow job and a typed answer. **The model proposes, and code decides** where a file goes, which edits are allowed and whether a lesson passes.

| Role | Job | What code checks |
|---|---|---|
| **Planner** | Suggests focus areas for the week | Falls back to a default plan if the answer is unusable |
| **Architect** | Proposes the lesson, its goals and its folder | Folder, file name, and duplicates of existing lessons |
| **Researcher** | Extracts claims from full sources | Each quote must appear word for word in the source |
| **Author** | Writes the notebook, or edits chosen cells | Structure, links, addresses in code and protected cells |
| **Reviewer** | Scores accuracy, teaching and sources | Decides on pass or fail from the scores and issues |
| **Auditor** | Compares the lesson's promises with its code | Every line it quotes as proof must exist in the code |

**Memory** is kept in PostgreSQL:

- **Unfinished work:** a lesson that stops halfway is saved, and the next run continues it.
- **Lesson records:** sources, review scores, notebook result and cost of each lesson. Repairs tried in the last 28 days are not repeated.
- **Topic history:** when you merge a lesson pull request, the next run records the topic, and the planner reads it. A closed pull request is not recorded. Duplicates are also avoided by reading the learning repository itself.

## Technology

| Area | What is used |
|---|---|
| **Language** | Python 3.11+, `asyncio`, strict type hints |
| **LLM** | Google Gemini (`gemini-3.8-flash`) through LangChain, with JSON answers validated by Pydantic |
| **Orchestration** | The weekly lesson run is a typed Python workflow with checks between the steps. LangGraph runs the [earlier pipeline](docs/WORKFLOW_V1.md), which is kept for rollback |
| **Research** | Tavily (web search) and arXiv (papers) |
| **Data and memory** | PostgreSQL with `psycopg2` |
| **GitHub** | PyGithub for commits and pull requests, GitHub Actions to run the notebooks |
| **API** | FastAPI and Uvicorn, with bearer-token access |
| **Email** | SMTP |
| **Deployment** | Docker (non-root), Railway with a cron schedule |
| **Logging** | `structlog`: JSON logs with a run ID and secrets removed |
| **Testing** | pytest and Hypothesis (property-based tests) |
| **Code quality and security** | ruff, `mypy --strict`, bandit, pip-audit, gitleaks, Dependabot |

**Techniques:** multi-role LLM workflows, structured output, quote-checked research, LLM evaluation with planted errors, prompt-injection defence, token and cost limits, human approval, and recovery after a failure.

## Evidence

Measured on 23 December 2026:

| What | Result |
|---|---|
| Automated tests | 1,149 passed, 95% coverage. CI requires at least 85% |
| Reviewer on planted errors | 12 of 12 short samples with a planted error rejected ([report](docs/evals/reports/2026-12-23-reviewer.md)) |
| Placement and duplicate check | 30 of 30 on the regression set, but 20 of 24 on other titles ([report](docs/evals/reports/2026-12-23.md)) |
| Lessons in the learning hub | 6 new lessons and 1 repaired lesson merged, for example [reinforcement learning](https://github.com/Viraj97-SL/AI-ML-DS-Learning-Hub/pull/39) and [MCP](https://github.com/Viraj97-SL/AI-ML-DS-Learning-Hub/pull/33) |

To compare the two lesson reviewers on six real lessons with 81 known errors, run this with `GEMINI_API_KEY` set. It uses at most 1,800,000 tokens for each reviewer. On 24 December 2026, `claims` caught 23 errors for $1.30 but turned down 4 of 6 corrected lessons; `scores` caught 5 for $0.69 and turned down 2 ([claims](docs/evals/reports/2026-12-24-1406-lessons-claims.md), [scores](docs/evals/reports/2026-12-24-1406-lessons-scores.md)). So `scores` decides and `claims` only advises:

```bash
python -m reposentinel.evals.lesson_benchmark --reviewer scores
python -m reposentinel.evals.lesson_benchmark --reviewer claims
```

**What these numbers do not show:** all six new lessons needed corrections by hand before they were merged, some of them large. The reviewer finds planted errors better than the subtle ones in real lessons. That is why a person has the final say.

## What keeps lessons correct and safe

- **Promises are checked.** A lesson is rejected if it misses an objective, claims something its code does not do, or compares approaches without an assert that proves the result.
- **Sources are untrusted.** Web pages and model answers are marked as untrusted in every prompt. Links that are not in the research notes are removed, and unknown addresses in code are refused.
- **Writing is limited.** Lessons can go only into approved folders. The title and Colab badge of an existing lesson cannot be changed, and `.github/` cannot be touched.
- **Untested code is named.** If cells need an API key, the pull request says "not fully tested" and lists them.
- **Secrets are redacted** from logs, database errors, emails and pull requests.

The threats and the remaining gaps are listed in the [threat model](docs/THREAT_MODEL.md).

## When something goes wrong

| Problem | What happens |
|---|---|
| A key or service is dead at the start | The run stops, is recorded as failed and sends an email |
| The model makes an edit that is not allowed | The reason goes back to the model once. A second refused edit stops the lesson |
| The reviewer rejects the lesson | One revision, then the lesson is dropped |
| The notebook fails | Up to two repairs, then the pull request stays a draft marked as failed |
| The run stops before a pull request exists | The next full run continues it once, without repeating the finished steps |
| The time or token limit is reached | The next model call is not made, and the run stops cleanly |

Every failed run sends one email with the reason. If GitHub Actions is unavailable, the notebook cannot be tested, so its pull request stays a draft.

## Outdated lessons

RepoSentinel can also find lessons that teach removed functions or retired models. By default it only reports them:

| `OUTDATED_LESSONS` | Effect |
|---|---|
| `off` | No check |
| `report` (default) | Lists what it finds in the run email |
| `fix` | Also repairs a broken lesson in the weekly slot, instead of writing a new one |

The rules are in [`outdated.yaml`](src/reposentinel/config/outdated.yaml), each with its source and the day it was checked. Design: [SPEC-004](docs/specs/SPEC-004-outdated-lessons.md).

## Lessons that get old

Each merged lesson is remembered with the versions it was written for. The run email lists a lesson when it is 180 days old, or when one of its technologies has a new major release. `LESSON_RECHECK=fix` gives one of them the weekly slot, at most once in four weeks; `off` stops the check.

## The plan before the lesson

After the key check on Wednesday, a small run (at most 80,000 tokens and 15 minutes) picks the next lesson and emails you the plan with two links. **Reject** keeps the topic away for eight weeks. **Narrow** lets you write which part you want. Without an answer, Sunday's run writes the lesson, as long as the plan still fits the repository. `LESSON_PLAN=off` stops this.

## Learning from your corrections

When you change a lesson before you merge it, the next run compares both versions and may propose up to three rules. You get one email with a link to approve or reject each rule. Nothing is used before you approve it. An approved rule goes to the author and the reviewer of every lesson it fits.

The links open the API service, so it must be running and `API_BASE_URL` must point to it. Design: [SPEC-006](docs/specs/SPEC-006-lasting-memory.md).

## Setup

You need Python 3.11 or newer, Poetry, and Docker for the local database and test mailbox.

```bash
git clone https://github.com/Viraj97-SL/Reposentinel.git
cd Reposentinel
poetry install
cp .env.example .env          # then fill in your keys
docker compose up -d          # PostgreSQL and MailHog
poetry run python -m reposentinel.agents.orchestrator
```

> A local run is a real run: it opens a pull request on the repository in `GITHUB_REPO_URL`.

The learning repository needs one workflow and three scripts, which run the notebooks. Copy them once from [`target_repo/`](target_repo/README.md).

## Configuration

Settings come from environment variables, or from `.env` locally. [`.env.example`](.env.example) lists all of them. These matter most:

| Variable | Purpose |
|---|---|
| `GITHUB_REPO_URL`, `TARGET_BRANCH` | The learning repository and its default branch |
| `GITHUB_PAT` | Fine-grained token for the learning repo only: Contents and Pull requests (read and write), Actions (read) |
| `GITHUB_APP_ID`, `GITHUB_APP_PRIVATE_KEY` | A GitHub App with the same permissions. It replaces the token and does not expire |
| `GEMINI_API_KEY`, `MODEL_NAME` | The model. Default: `gemini-3.8-flash` |
| `TAVILY_API_KEY` | Web search |
| `YOUTUBE_API_KEY` | Used only by the old workflow, but still tested on Wednesdays |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `RECIPIENT_EMAIL` | Email |
| `DATABASE_URL` | PostgreSQL |
| `RUN_MODE` | `auto` checks keys on Wednesdays and runs fully on other days. `run` or `check` always does that one |
| `LESSON_TOKEN_LIMIT` | Hard token limit per run. Default: 400,000 |
| `GLOBAL_TIMEOUT_MINUTES` | Time limit per run. Default: 45 |
| `OUTDATED_LESSONS` | See [Outdated lessons](#outdated-lessons) |
| `LESSON_RECHECK` | See [Lessons that get old](#lessons-that-get-old) |
| `LESSON_PLAN` | `on` plans the next lesson on Wednesdays, when `RUN_MODE=auto`. Needs `MEMORY_ENABLED`; the reject and narrow links need the API service and `API_BASE_URL`. Default: `on` |
| `LESSON_REVIEWER` | `scores` (default) gives marks for the whole lesson. `claims` checks what it says claim by claim |
| `CLAIM_ADVICE` | `on` (default) checks each claim of a finished lesson and lists the doubts in the pull request, as advice. Only with `LESSON_REVIEWER=scores`. About $0.10 a lesson |
| `CLAIM_TESTS` | `on` adds hidden tests that try to break the lesson's claims about its code. Needs `LESSON_REVIEWER=claims` and the current files of [`target_repo/`](target_repo/README.md). Default: `off` |
| `API_BASE_URL` | Address of the API service, used in the links of emails |
| `WORKFLOW_VERSION` | `v2` is the workflow on this page. `v1` goes back to the [old one](docs/WORKFLOW_V1.md) |
| `API_AUTH_TOKEN` | Bearer token for the monitoring API. Without it, the protected endpoints return 503 |

## Deployment (Railway)

1. Create a Railway project from this repository and add a PostgreSQL service.
2. Set the variables above on the service, with `DATABASE_URL` pointing to that database.
3. Set the start command to `python -m reposentinel.agents.orchestrator` and the cron schedule to `0 8 * * 0,3`.
4. For the monitoring API and the links in emails, add a second service from the same repository that starts `python -m uvicorn reposentinel.api:app --host 0.0.0.0 --port 8080`.

A push to `main` deploys to production. The tables are created on the first start. The job runs once and exits, and it is not restarted after a failure.

**Rollback:** set `WORKFLOW_VERSION=v1`, or revert the commit.

## Monitoring API

| Endpoint | Shows |
|---|---|
| `GET /health` | Whether the database answers, and the status of the last run. Public |
| `GET /runs`, `GET /runs/{run_id}` | Runs with their status and errors |
| `GET /runs/{run_id}/health` | `healthy`, `degraded` or `failed`, with the reasons |
| `GET /knowledge` | Topics recorded as covered |
| `GET /rules` | Rules learned from corrections, and how often each was repeated |
| `POST /rules/{id}/retire` | Stops using a rule |

These need `Authorization: Bearer $API_AUTH_TOKEN`, except `/health`. `/decide` is public and answers only to the secret links in emails. The other endpoints (`/metrics` and `/approve`) serve the [old workflow](docs/WORKFLOW_V1.md#monitoring-api).

The sources, review scores, notebook result and cost of each lesson are in the `lesson_runs` table. Every model call (`lesson_calls`) and every rejected version (`lesson_drafts`) is kept for 90 days, with secrets removed. The API does not show them yet.

## Project structure

```
src/reposentinel/
├── agents/
│   ├── orchestrator.py    Entry point: startup checks, then a lesson run, or a key check and a plan
│   ├── lesson_run.py      Connects the lesson workflow to the real services
│   ├── planner.py         Suggests focus areas for the choice of topic
│   └── ...                Agents of the old workflow
├── curriculum/            What the learning repo teaches, and where a lesson may go
├── lessons/               Research, writing, review, notebook run and pull request
├── evals/                 The reviewer benchmark, run by hand
├── services/              GitHub, Gemini, email, database, startup and key checks
├── utils/                 Link and content safety, redaction, logging
├── config/                Settings, approved folders, outdated-code rules
└── api.py                 Monitoring API
target_repo/               Files that the learning repository needs
docs/                      Specs, decisions, threat model, evaluations
tests/                     Tests
```

## Tests and CI

```bash
poetry run pytest tests/ --cov=src/reposentinel --cov-fail-under=85
poetry run ruff check src tests && poetry run ruff format --check src tests
poetry run mypy --strict src
poetry run bandit -r src -ll && poetry run pip-audit
```

CI runs the same checks and a secret scan on every pull request and every push to `main`.

## Documentation

| Document | Content |
|---|---|
| [CHANGELOG](CHANGELOG.md) | What changed |
| [CLAUDE.md](CLAUDE.md) | The development rules: every change starts from a spec |
| [Specs](docs/specs/) | Requirements: [lessons](docs/specs/SPEC-001-curriculum-aware-lessons.md), [operations](docs/specs/SPEC-002-operations-resilience.md), [outdated code](docs/specs/SPEC-004-outdated-lessons.md) |
| [Decisions](docs/adr/) | Why things are built this way |
| [Threat model](docs/THREAT_MODEL.md) | Security risks and what covers them |
| [Learnings](docs/LEARNINGS.md) | What went wrong, and what we changed |
| [Old workflow (v1)](docs/WORKFLOW_V1.md) | The earlier pipeline, kept for rollback |

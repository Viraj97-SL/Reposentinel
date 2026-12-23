# RepoSentinel

An autonomous multi-agent system that keeps a GitHub learning-resources repository fresh, well-organised, and continuously improving. Each run generates a strategic plan from prior memory, analyses the target repo, discovers new high-quality content, updates existing files in-place, validates quality, requests human approval by email, opens a Pull Request, and analyses its own performance — all without manual intervention.

> **Known gaps (as of 2026-08).** Two pieces described below as active feedback loops are currently wired but not consumed — read this before debugging from the rest of this document:
> - `PlannerAgent`'s run plan (focus areas, skip list, source weights) is generated every run but never read by `RepoAnalystAgent` or `ContentScoutAgent`. It costs an LLM call and currently influences nothing.
> - `MLScorer` is constructed and loaded from the DB every run but `adjust_score()` has no callers — it does not affect source allocation or relevance scoring despite the section below.
>
> Both are next on the upgrade plan (wire each one, or remove it — no subsystem should be both running and inert). Token/cost accounting, run-health/degradation detection, and a CI gate landed in the last pass and are real — see [Cost & Token Tracking](#cost--token-tracking) and [Run Health & Degradation Detection](#run-health--degradation-detection) below.

---

## Table of Contents

- [How It Works](#how-it-works)
- [Pipeline State Machine](#pipeline-state-machine)
- [Agents](#agents)
- [Persistent Memory & Self-Improvement](#persistent-memory--self-improvement)
- [Cost & Token Tracking](#cost--token-tracking)
- [Run Health & Degradation Detection](#run-health--degradation-detection)
- [Monitoring API](#monitoring-api)
- [Project Structure](#project-structure)
- [Tech Stack](#tech-stack)
- [Configuration](#configuration)
- [Local Setup](#local-setup)
- [CI](#ci)
- [Deployment (Railway)](#deployment-railway)
- [Topic Taxonomy](#topic-taxonomy)
- [Quality Gate](#quality-gate)
- [v3 Changes](#v3-changes)
- [v3.1 Changes (2026-08)](#v31-changes-2026-08)

---

## How It Works

RepoSentinel runs as a one-shot pipeline. Each run:

1. **Loads memory** — reads prior topic coverage, quality scores, source statistics, and semantic topic history from the DB so the run starts with full context from all previous runs.
2. **Plans** — `PlannerAgent` analyses prior memory with an LLM to produce a strategic run plan: which topics to focus on, which to skip (recently covered at high quality), and how to weight each search source. (Currently generated but not yet consumed downstream — see "Known gaps" above.)
3. **Analyses** the target GitHub repository against a curated DS/ML/AI topic taxonomy to identify content gaps and stale material.
4. **Scouts** the web — Tavily search, arXiv papers, YouTube tutorials, and GitHub repositories — for fresh content. Source allocation is weighted by `source_quality` history (`MLScorer` is loaded but not yet wired into scoring).
5. **Synthesises** discovered content into Markdown files, running all files concurrently. For files that already exist, the LLM receives the current file content and merges new resources into it in-place rather than creating a new file.
6. **Validates** the generated files through a 5-check quality gate (formatting, link validity, code syntax, duplication, completeness).
7. **Requests approval** by sending a summary email (including real per-run token usage and cost) and waiting for a human approve/reject response.
8. **Publishes** the approved files by creating a new branch and opening a Pull Request on the target repository.
9. **Updates memory** — writes topic coverage, source quality, and per-agent timing back to the DB.
10. **Analyses performance** — `PostRunAnalystAgent` runs unconditionally after every completed or failed run, producing a performance summary, insights, recommendations, and anomaly flags stored in the DB.
11. **Records run health** — every run (successful, failed, or degraded) gets a `healthy`/`degraded`/`failed` verdict written to `run_health`, and a separate email fires if a run finished without an error or QA failure but still under-performed (a source returning zero results, an LLM response silently falling back to a default, etc.). See [Run Health & Degradation Detection](#run-health--degradation-detection).

---

## Lesson workflow (v2, the default)

Each full run makes one complete lesson. `WORKFLOW_VERSION=v1` goes back to the older steps, which
the rest of this page describes.

1. Read the learning repo and map every existing lesson.
2. Choose one lesson, and turn it into an edit if the topic is already covered.
3. Read full sources (Tavily and arXiv) and keep only claims found word for word in them.
4. Write the lesson, then have a separate reviewer check it. Code rejects a lesson with an objective
   it misses, a promise its code does not keep or a comparison that no assert proves.
5. Open one draft pull request with the lesson and its index entries.
6. Run the notebook on GitHub Actions without secrets, and repair it up to twice.
7. Mark the pull request ready and send one email. Merging it is the approval, so read it first: the
   reviewer still misses things ([report](docs/evals/reports/2026-12-23-reviewer.md)).

`OUTDATED_LESSONS=report` lists lessons that teach removed or retired names in the run email.
`fix` also gives a broken lesson the weekly slot. The rules are in `config/outdated.yaml`, each with
its source and the day it was checked ([SPEC-004](docs/specs/SPEC-004-outdated-lessons.md)).

`LESSON_TOKEN_LIMIT` caps each run. The learning repo needs the files in `target_repo/`.
Design: [SPEC-001](docs/specs/SPEC-001-curriculum-aware-lessons.md).

## Pipeline State Machine

```
INITIALIZED
    │
    ▼
LOAD_MEMORY ─────────────────────────────────── Prior knowledge + semantic topics from DB
    │
    ▼
PLANNING   ──────────────────────────────────── PlannerAgent
    │                                            LLM-generated run strategy
    │                                            (focus areas, skip list, source weights)
    ▼
ANALYZING  ──────────────────────────────────── RepoAnalystAgent
    │                                            Gap analysis vs taxonomy
    │                                            (parallel freshness scoring)
    ▼
SCOUTING   ──────────────────────────────────── ContentScoutAgent
    │                                            Tavily · arXiv · YouTube · GitHub
    │                                            (source_quality-weighted allocation;
    │                                             MLScorer is loaded but not yet wired in)
    ▼
SYNTHESIZING ────────────────────────────────── SynthesisEngineAgent
    │                                            In-place updates + new files
    │                                            (parallel per-file synthesis)
    ▼
VALIDATING ──────────────────────────────────── QAValidatorAgent
    │                                            5-check quality gate
    ├── PASS (score ≥ threshold) ──────────────► AWAITING_APPROVAL
    │                                                │
    ├── FAIL + retries remaining ──────────────► SYNTHESIZING (retry)
    │
    └── FAIL + no retries left ────────────────► FAILED ──────────┐
                                                 AWAITING_APPROVAL │
                                                     │             │
                                            ┌────────┴────────┐   │
                                        APPROVED           REJECTED/TIMEOUT
                                            │
                                            ▼
                                        PUBLISHING ─────────── PublisherAgent
                                            │                   Branch + PR
                                            ▼
                                        UPDATE_MEMORY ────────  MemoryUpdateAgent
                                            │                   Write learnings to DB
                                            ▼
                                        POST_ANALYZING ───────  PostRunAnalystAgent  ◄──┘
                                            │                   Performance insights
                                            ▼                   (runs on failure too)
                                        COMPLETED
```

---

## Agents

| Agent | Role |
|---|---|
| **PlannerAgent** | *(new in v3)* Opens every run by querying prior memory and calling the LLM to produce a strategic plan: topic focus areas, a skip list of recently well-covered topics, per-source weighting, and a rationale. Falls back gracefully to a balanced default if the LLM call fails. |
| **RepoAnalystAgent** | Walks the repo tree, scores content freshness in parallel via `asyncio.gather`, maps files against the taxonomy, and loads prior knowledge from the DB to prioritise genuinely missing or low-quality topics. Reports real token/cost usage and a parse-failure count on its output. |
| **ContentScoutAgent** | Runs parallel searches across Tavily, arXiv, YouTube, and GitHub. Allocates result slots using `source_quality` history (`MLScorer` is loaded but not yet wired into scoring — see "Known gaps" at the top of this document). Filters blocked/paywalled domains, deduplicates, and scores relevance with the LLM. Reports real token/cost usage and a parse-failure count on its output. |
| **SynthesisEngineAgent** | Converts discovered items into Markdown files concurrently. For existing files, reads the current content from GitHub and sends it to the LLM with a merge prompt (using a higher token budget) rather than always creating new files. |
| **QAValidatorAgent** | Runs 5 checks per file (see [Quality Gate](#quality-gate)). Auto-fixes minor formatting issues. Produces a 0–100 composite score and a PASS/FAIL decision. |
| **PublisherAgent** | Creates a timestamped branch, commits all approved files, and opens a Pull Request with a structured description and change manifest. |
| **MemoryUpdateAgent** | Post-publish agent that writes topic coverage, source quality statistics, and per-agent timing back to PostgreSQL so future runs start smarter. |
| **PostRunAnalystAgent** | *(new in v3)* Runs unconditionally after every completed or failed run. Uses the LLM to analyse quality scores, real token/cost usage, agent timings, and the original run plan to produce a performance summary, actionable insights, recommendations, and anomaly flags. Also triggers `run_health` scoring and, when a run finished degraded, a notification email — see [Run Health & Degradation Detection](#run-health--degradation-detection). |

---

## Persistent Memory & Self-Improvement

RepoSentinel maintains persistent DB tables across runs:

| Table | What it stores |
|---|---|
| `repo_knowledge` | Per-topic: last covered date, best quality score, file paths. Used to skip recently-covered high-quality topics and prioritise weak ones. |
| `topic_history` | Append-only log of every topic touched per run, with action and quality score. Also drives `get_all_semantic_topics()` for richer context in the planning stage. |
| `source_quality` | Running EMA of relevance scores per source (Tavily, arXiv, YouTube, GitHub). Drives adaptive slot allocation — better sources get more result slots over time. |
| `run_metrics` | Per-run KPIs: quality score, files created/updated, topics covered, real total tokens and `cost_usd`, per-agent timing. Surfaced via the `/metrics` API. |
| `agent_outputs` | Raw output JSON for every agent per run, including per-agent `total_tokens` and `cost_usd`. Used to restore state when resuming approved runs. |
| `run_health` | One row per run: `healthy`/`degraded`/`failed` verdict plus the specific signals that produced it. See [Run Health & Degradation Detection](#run-health--degradation-detection). |

**MLScorer**: constructed and `load_from_db()`'d at startup (reads `source_quality` and `topic_history` into in-memory weights), but `adjust_score()` currently has no callers — it does not yet adjust `ContentScoutAgent`'s relevance scoring. Wiring it (or removing it) is next on the upgrade plan; see "Known gaps" at the top of this document.

This creates a compound feedback loop today for everything except MLScorer and the run plan: each run's results improve the next run's gap analysis, source-quality-weighted allocation, and in-place update decisions.

---

## Cost & Token Tracking

Every agent's `AgentOutput` carries real `prompt_tokens` / `completion_tokens` / `total_tokens` / `cost_usd`, extracted from the LLM response's `usage_metadata` (`services/llm_factory.extract_usage`). Cost is estimated against a small per-model USD-per-1M-token table (`MODEL_PRICING` in `llm_factory.py`) — an unrecognized model (including this repo's own configured default at the time pricing was last updated) logs one warning and reports `cost_usd = 0.0` rather than fabricating a number. Update `MODEL_PRICING` when you change `MODEL_NAME`.

Usage is summed correctly across agents that make more than one LLM call per run — `ContentScoutAgent`'s batched relevance scoring and `SynthesisEngineAgent`'s concurrently-gathered per-file synthesis both accumulate rather than overwrite.

`settings.token_budget_per_run` (default 100,000) is checked after every agent output is saved. Going over budget logs a warning (`orchestrator.budget_exceeded`) — it does not abort the run. This is deliberately soft until real-world numbers have been observed for a few weeks.

---

## Run Health & Degradation Detection

A pipeline run can finish without raising an exception and without failing QA, while still having quietly under-performed — a search source returning zero results, an LLM response silently falling back to a default. `services/run_health.evaluate()` turns the signals the pipeline already captures into an explicit verdict, written once per run to the `run_health` table by `PostRunAnalystAgent`:

| Verdict | Meaning |
|---|---|
| `healthy` | No signals fired. |
| `degraded` | The run completed without an error or QA failure, but one or more thresholds below were tripped. |
| `failed` | `state["error"]` was set or `status == "FAILED"` — short-circuits every other check. |

Signals checked (each is independently named and logged, not just summed into one number):

| Signal | Fires when |
|---|---|
| `source_zero_results` | Any content source (Tavily/arXiv/YouTube/GitHub) returned 0 results for the whole run — one signal per affected source. |
| `low_discovered_items` | Fewer than `MIN_DISCOVERED_ITEMS` (1) items survived filtering. |
| `low_generated_files` | Fewer than `MIN_GENERATED_FILES` (1) files were synthesised. |
| `llm_parse_failures` | The sum of `llm_parse_failures` across `PlannerAgent`, `RepoAnalystAgent`, `ContentScoutAgent`, and `PostRunAnalystAgent` exceeds `MAX_LLM_PARSE_FAILURES` (0) — i.e. any LLM response silently fell back to a default this run. |

Thresholds are module-level constants in `run_health.py`, shipped deliberately loose and warn-only: they're meant to be calibrated against real runs, not treated as production-ready cutoffs on day one.

A `degraded` verdict triggers `EmailGateway.send_degraded_notification()` — a separate email from the normal approval request, sent specifically because a run that "succeeded" can otherwise look identical to one that quietly returned nothing useful. Health is recorded even when `MEMORY_ENABLED=false`, since it's a diagnostic of the run itself, not a cross-run learning signal.

---

## Monitoring API

The FastAPI service (`api.py`) exposes monitoring endpoints alongside the approval webhook. Everything except `/health` and `/approve` needs `Authorization: Bearer $API_AUTH_TOKEN`:

| Endpoint | Description |
|---|---|
| `GET /health` | Liveness check — verifies DB connectivity and returns the last run's status. |
| `GET /metrics?limit=20` | KPIs for the last N completed runs (quality score, file counts, per-agent timing). |
| `GET /runs?limit=20` | Paginated list of pipeline runs with status, including a `health_verdict` per row (batched lookup, not N+1). |
| `GET /runs/{run_id}` | Full detail for a single run including all per-agent outputs. |
| `GET /runs/{run_id}/health` | The run's `healthy`/`degraded`/`failed` verdict plus the specific signals that produced it. 404 if no health record exists yet for that run. |
| `GET /knowledge` | Current topic knowledge state — all topics with quality scores, coverage dates, and source quality breakdown. |
| `GET /approve?token=…&action=approve` | Confirmation page only; changes nothing, so mail scanners cannot approve a run. |
| `POST /approve` | Records the decision (single use) and starts publishing. |

---

## Project Structure

```
reposentinel/
├── .github/workflows/
│   └── ci.yml                   # ruff + mypy + bandit + pytest --cov, on push/PR
├── src/reposentinel/
│   ├── agents/
│   │   ├── orchestrator.py      # LangGraph StateGraph — main DAG (v3)
│   │   ├── planner.py           # Strategic run planner (v3; output not yet consumed downstream)
│   │   ├── repo_analyst.py      # Gap analysis + parallel freshness scoring
│   │   ├── content_scout.py     # Multi-source discovery
│   │   ├── synthesis_engine.py  # Parallel LLM synthesis + in-place updates
│   │   ├── qa_validator.py      # 5-check quality gate
│   │   ├── publisher.py         # Branch + PR via GitHub API
│   │   ├── memory_update.py     # Post-publish memory persistence
│   │   ├── post_run_analyst.py  # Post-run performance analysis + run_health recording (v3)
│   │   └── base.py              # BaseAgent interface (+ set_state_store)
│   ├── config/
│   │   ├── settings.py          # Pydantic-settings (all env vars)
│   │   └── taxonomy.yaml        # DS/ML/AI topic tree (editable)
│   ├── schemas/
│   │   └── core.py              # All Pydantic models and enums
│   ├── services/
│   │   ├── github_client.py     # PyGithub wrapper
│   │   ├── state_store.py       # PostgreSQL run state + schema DDL
│   │   ├── memory_store.py      # Persistent cross-run memory
│   │   ├── ml_scorer.py         # Adaptive relevance scorer (constructed, not yet wired into scoring)
│   │   ├── llm_factory.py       # Centralized LLM construction + token/cost extraction
│   │   ├── run_health.py        # Degradation detection — healthy/degraded/failed verdicts
│   │   ├── preflight.py         # Fail-fast config validation + live GitHub auth check
│   │   └── email_gateway.py     # SMTP send + approval polling + degraded-run notifications
│   ├── api.py                   # FastAPI — approval webhook + monitoring endpoints
│   └── utils/
│       └── logging.py           # structlog JSON logging
├── tests/                       # pytest unit tests (all LLM/HTTP mocked)
├── Dockerfile                   # Multi-stage build
├── railway.toml                 # Railway deployment config
├── pyproject.toml               # Poetry dependencies
├── .env.example                 # Template for local environment variables
└── .env                         # Local environment variables (not committed)
```

---

## Tech Stack

| Layer | Technology |
|---|---|
| Language | Python 3.11+ |
| Agent framework | LangGraph 0.2.x, LangChain 0.3.x |
| LLM | Google Gemini (default `gemini-3.8-flash`, configurable) via `langchain-google-genai` |
| Web search | Tavily Python SDK |
| Academic papers | arXiv REST API |
| Video content | YouTube Data API v3 |
| Code repositories | GitHub Search API (PyGithub) |
| Data validation | Pydantic v2, pydantic-settings |
| Database | PostgreSQL (Railway) — psycopg2-binary |
| Email | SMTP (Gmail / any provider) |
| Logging | structlog (JSON to stdout) |
| Containerisation | Docker (multi-stage, python:3.11-slim) |
| Deployment | Railway (manual trigger or cron via dashboard) |
| CI / linting | GitHub Actions (`.github/workflows/ci.yml`) — ruff, mypy, bandit, pytest --cov (85% floor), on every push/PR |

---

## Configuration

All settings are loaded from environment variables (or a `.env` file locally). Copy `.env` and fill in your values:

```bash
# Pipeline
RUN_MODE=auto                # Wednesday: only check that every key works; other days: full run
GLOBAL_TIMEOUT_MINUTES=45
MAX_RETRIES=2
QUALITY_THRESHOLD=75         # 0–100, files scoring below this trigger a retry

# Target repository
GITHUB_REPO_URL=https://github.com/your-org/your-learning-repo
TARGET_BRANCH=main
GITHUB_PAT=github_pat_...    # Fine-grained, target repo only: Contents + Pull requests (read/write)
GITHUB_APP_ID=               # Better than a token, which expires: a GitHub App on the target repo only
GITHUB_APP_PRIVATE_KEY=      # Used instead of GITHUB_PAT when both are set

# Content search
TAVILY_API_KEY=tvly-...
YOUTUBE_API_KEY=AIza...
MAX_RESULTS_PER_SOURCE=5
MAX_TOPICS_PER_RUN=5         # files worked on per run
RELEVANCE_THRESHOLD=0.7      # 0.0–1.0, items below this are discarded

# Email / approval
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USER=you@gmail.com
SMTP_PASSWORD=your_app_password
RECIPIENT_EMAIL=approver@example.com
API_BASE_URL=https://your-api.up.railway.app   # used for the links in the approval email
API_AUTH_TOKEN=...           # bearer token for the monitoring endpoints; unset = they return 503
APPROVAL_TTL_HOURS=72        # Pipeline moves to REJECTED after this window

# LLM
PROVIDER=gemini
MODEL_NAME=gemini-3.8-flash  # default; gemini-2.5-* is retired (Dec 2026)
GEMINI_API_KEY=...
TEMPERATURE=0.0
MAX_TOKENS_PER_CALL=4096
TOKEN_BUDGET_PER_RUN=100000   # soft budget; logs a warning if exceeded, does not abort the run

# Database
DATABASE_URL=postgresql://user:pass@host:5432/reposentinel

# Memory & self-improvement
MEMORY_ENABLED=true          # set to false to disable cross-run learning
SYNTHESIS_MAX_TOKENS=8192    # token budget for in-place merge prompts
LOG_RETENTION_DAYS=90        # delete completed/failed run records older than this
SEARCH_RETENTION_DAYS=30     # delete stale content inventory cache older than this
```

---

## Local Setup

**Prerequisites:** Python 3.11+, Poetry, PostgreSQL (or Docker), MailHog (optional, for local email testing).

```bash
# 1. Clone and install dependencies
git clone https://github.com/your-org/reposentinel.git
cd reposentinel
poetry install

# 2. Copy and fill in environment variables
cp .env.example .env   # edit with your API keys

# 3. (Optional) Start local services with Docker Compose
docker-compose up -d   # starts PostgreSQL + MailHog

# 4. Run the pipeline once
python -m reposentinel.agents.orchestrator
```

**Run tests:**
```bash
poetry run pytest --cov=src/reposentinel
```

**Lint and type-check:**
```bash
poetry run ruff check src/
poetry run mypy src/
```

---

## CI

`.github/workflows/ci.yml` runs on every push and pull request to `main`: `ruff check`, `mypy`, `bandit -ll`, then `pytest --cov=src/reposentinel --cov-fail-under=85`. A coverage report is uploaded as a build artifact.

```bash
# Reproduce the full CI gate locally before pushing
poetry run ruff check src/ tests/
poetry run mypy src/
poetry run bandit -r src/ -ll
poetry run pytest tests/ --cov=src/reposentinel --cov-fail-under=85
```

Every Wednesday the job only checks the credentials: that GitHub would accept a branch and a pull request, that Gemini answers, that Tavily has credits left, and that YouTube, email and the database work. It emails only about problems. The Railway schedule must be `0 8 * * 0,3` for this to start.

---

## Deployment (Railway)

RepoSentinel is deployed on [Railway](https://railway.app) as a one-shot service.

### Steps

1. **Fork / push** this repo to GitHub.
2. Create a new **Railway project** and link the GitHub repo.
3. Add a **PostgreSQL** service to the project (Railway provides one click).
4. Set all environment variables from the [Configuration](#configuration) section in the Railway service's **Variables** tab. Set `DATABASE_URL` to the Railway Postgres connection string.
5. Deploy — Railway builds the Docker image automatically.
6. To **trigger a run**: go to the service in Railway dashboard → **Deployments** → **Deploy** (or configure a Cron Job schedule in the Railway dashboard settings).

The container runs the pipeline once and exits. `restartPolicyType = "NEVER"` in `railway.toml` ensures it does not restart automatically.

**DB tables** are created automatically on first run (via `initialise_schema()` at startup). The API service also creates them on boot, so hitting any `/health` or `/knowledge` endpoint before a pipeline run is safe.

---

## Topic Taxonomy

The gap analysis is driven by `src/reposentinel/config/taxonomy.yaml`. The current taxonomy covers **12 topic areas** with 60+ subtopics:

| # | Topic Area |
|---|---|
| 1 | Python for Data Science (NumPy, Pandas, Matplotlib, etc.) |
| 2 | Statistics & Mathematics |
| 3 | Machine Learning (Supervised, Unsupervised, Ensemble, etc.) |
| 4 | Deep Learning (CNNs, Transformers, PyTorch, TensorFlow) |
| 5 | Natural Language Processing (BERT, LLMs, RAG, etc.) |
| 6 | Computer Vision (Object Detection, GANs, ViT) |
| 7 | Generative AI & Foundation Models (LangChain, Agents, VectorDBs) |
| 8 | MLOps & Production ML (MLflow, FastAPI, Docker, CI/CD) |
| 9 | Data Engineering (Spark, Airflow, Kafka, dbt) |
| 10 | Reinforcement Learning (DQN, Policy Gradients, RLHF) |
| 11 | AI Ethics & Responsible AI (Fairness, SHAP, Governance) |
| 12 | Specialised Domains (Time Series, RecSys, Graph NNs) |

To add or remove topics, edit `taxonomy.yaml` — no code changes required.

---

## Quality Gate

Every generated file passes through five checks before the pipeline requests human approval:

| Check | Weight | What it validates |
|---|---|---|
| **Formatting** | 10 | Trailing newline, no excessive blank lines, H1 heading present |
| **Link validity** | 25 | All Markdown links respond with HTTP 2xx/3xx (403/429 bot-blocks are not penalised) |
| **Code syntax** | 25 | Python code blocks inside Markdown parse without `SyntaxError` |
| **Duplication** | 20 | Word-overlap with existing repo content is below 85% |
| **Completeness** | 20 | LLM estimates whether the planned topics are covered (target ≥ 70%) |

The composite score (0–100) must reach `QUALITY_THRESHOLD` (default 75) to proceed. If it fails, the pipeline retries synthesis up to `MAX_RETRIES` times before moving to `FAILED`.

---

## v3 Changes

### New Agents
- **`PlannerAgent`** — added as the first pipeline stage after `load_memory`. Queries prior knowledge and uses the LLM to generate a strategic run plan (focus areas, skip list, source weights). Gracefully falls back to a balanced default if the LLM call fails.
- **`PostRunAnalystAgent`** — added as the final stage, running after both successful and failed runs. Produces a structured performance report (outcome, efficiency, insights, recommendations, anomalies) stored in `agent_outputs`.

### New Service
- **`MLScorer`** — loaded at startup via `load_from_db()`. Reads historical `source_quality` and `topic_history` to build weighted scoring factors. Injected into `ContentScoutAgent` via `set_ml_scorer()` to adjust raw relevance scores before filtering.

### Pipeline State Changes
- New `PipelineState` fields: `run_plan`, `post_run_analysis`, `total_tokens`
- `total_tokens` was *intended* to be accumulated across every agent node from this point, but `AgentOutput` had no backing field for it — every read was silently `0` until v3.1 (below) actually added the field.
- `PipelineStatus` gained two new values: `PLANNING` and `POST_ANALYZING`

### Infrastructure
- `state_store.save_agent_output()` now stores `total_tokens` per agent output
- `state_store.sum_tokens_for_run(run_id)` — sums token usage for a run from DB (used when resuming approved runs)
- `state_store.cleanup_old_records(log_retention_days, search_retention_days)` — called at startup to prune stale run records and content inventory cache
- `memory_store.get_all_semantic_topics()` — aggregates `topic_history` by topic for richer planning context
- `memory_store.initialise_schema()` — no-op stub; schema is fully managed by `StateStore`
- `BaseAgent.set_state_store()` — concrete method added to the base class; lets the orchestrator wire DB access into any agent post-construction
- New settings: `LOG_RETENTION_DAYS` (default 90) and `SEARCH_RETENTION_DAYS` (default 30)

---

## Development process

Work is spec-driven: see [CLAUDE.md](CLAUDE.md) for the rules, [docs/specs/](docs/specs/) for requirements and [docs/adr/](docs/adr/) for decisions.
The next version is described in [SPEC-001](docs/specs/SPEC-001-curriculum-aware-lessons.md).

---

## v3.2 Changes (2026-12)

Response to the August–December 2026 failures.

### Reliability
- Startup failures (dead PAT, dead Gemini key, database asleep) now create a `FAILED` run, send an email and exit non-zero. Before, they crashed before any of that existed.
- `preflight.check_llm()` makes one tiny real call before the run; `github_token_warning()` emails when the PAT has 14 days or less left.
- Thinking tokens no longer truncate answers: `build_chat_llm()` adds headroom on top of the size the caller asks for.
- A failed node goes straight to `handle_failure` with its real error instead of cascading into "QA score 0.0".
- An existing file is never replaced by fallback, truncated or heavily shrunken text. Skipped files are listed in the approval email.
- Approved runs keep their change manifest and end as `COMPLETED`/`FAILED`; a failed publish is recorded on that run and emailed.

### Security
- Approval needs a click on a confirmation page (POST). Tokens are hashed at rest, tied to one action and usable once.
- Generated Markdown may only link to discovered sources or links the file already had. `utils/markdown_guard.py` checks this with a real Markdown parser.
- Only non-hidden `.md` paths can be published, so output can never touch `.github/workflows`.
- The link checker refuses private addresses on every redirect hop. (It resolves the name separately from the request, so DNS rebinding remains a theoretical gap.)
- Secrets are redacted from logs, database errors and emails.
- Non-root container, read-only CI token, SHA-pinned actions, `pip-audit` in CI, Dependabot.

---

## v3.1 Changes (2026-08)

A pass focused on a recurring theme in this system's incident history: individual failures (a dead API key, a swallowed exception, a truncated LLM response) were always caught and logged as warnings, and the run "succeeded" regardless — so nothing surfaced until someone happened to read raw logs weeks later. v3.1 makes cost and health real and visible instead of silently zero, and adds a CI gate so a regression can't sit unnoticed the way a stale test previously did for months.

### Real cost/token accounting
- `AgentOutput` gains `prompt_tokens`, `completion_tokens`, `total_tokens`, `cost_usd` — the fields `total_tokens` needed since v3 but never had.
- `services/llm_factory.extract_usage()` / `estimate_cost()` — centralised, null-safe usage extraction and cost estimation against a `MODEL_PRICING` table. See [Cost & Token Tracking](#cost--token-tracking).
- `run_metrics` and `agent_outputs` both gain a `cost_usd` column.
- `settings.token_budget_per_run` is now actually checked (warn-only) after every agent output is saved.

### Run health & degradation detection
- New `services/run_health.py` and `run_health` DB table. See [Run Health & Degradation Detection](#run-health--degradation-detection).
- `RepoAnalystOutput` and `ContentScoutOutput` gain a real `llm_parse_failures` field; `PlannerAgent` and `PostRunAnalystAgent` (which build loose dicts rather than a validated schema) set the equivalent key directly. All four previously had at least one silent LLM-response-parsing fallback with no log line and no counter — `content_scout._score_relevance`'s "no regex match" path and `planner._parse_plan` / `post_run_analyst._parse_analysis`'s bare `json.loads()` failures never logged anything at all before this pass.
- `EmailGateway.send_degraded_notification()` and two new API endpoints (`GET /runs/{run_id}/health`, `health_verdict` on `GET /runs`).

### CI
- `.github/workflows/ci.yml`: ruff, mypy, bandit, and `pytest --cov --cov-fail-under=85` on every push/PR. See [CI](#ci).
- Fixed ~470 pre-existing ruff findings (mostly `typing.Dict`/`List`/`Optional` → builtin generics) and 7 mypy errors, one of which was a real bug: `isinstance(result, Exception)` after `asyncio.gather(..., return_exceptions=True)` doesn't catch `asyncio.CancelledError` (inherits `BaseException`, not `Exception`), so a cancelled synthesis sub-task could crash instead of being logged and skipped.
- Swapped `content_scout`'s arXiv XML parsing from stdlib `xml.etree.ElementTree` to `defusedxml` — stdlib's parser is vulnerable to entity-expansion attacks on any network response, regardless of how trusted the source looks.
- `github_client.search_repositories()` no longer slices PyGithub's `PaginatedList` directly (`results[:max_results]`); that pattern could raise a bare `IndexError` — not a `GithubException` — when fewer results existed than requested, silently zeroing every GitHub search result for months without it ever being caught by the method's own exception handler.

### Not yet done
- `PlannerAgent`'s run plan and `MLScorer` are both still unwired — see "Known gaps" at the top of this document.
- No scheduled canary job probing external credentials ahead of the Sunday run (deliberately deferred; `check_github_auth()` in `preflight.py` still fails fast on a bad GitHub PAT at startup).

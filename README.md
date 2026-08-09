# RepoSentinel

An autonomous multi-agent system that keeps a GitHub learning-resources repository fresh, well-organised, and continuously improving. Each run generates a strategic plan from prior memory, analyses the target repo, discovers new high-quality content, updates existing files in-place, validates quality, requests human approval by email, opens a Pull Request, and analyses its own performance — all without manual intervention.

> **Known gaps (as of 2026-08).** Several pieces described below as active feedback loops are currently wired but not consumed — read this before debugging from the rest of this document:
> - `PlannerAgent`'s run plan (focus areas, skip list, source weights) is generated every run but never read by `RepoAnalystAgent` or `ContentScoutAgent`. It costs an LLM call and currently influences nothing.
> - `MLScorer` is constructed and loaded from the DB every run but `adjust_score()` has no callers — it does not affect source allocation or relevance scoring despite the section below.
> - `AgentOutput` has no `total_tokens` field yet, so every "total tokens" figure in emails, `run_metrics`, and `post_run_analyst`'s efficiency rating is currently always `0`.
> - The default LLM model is `gemini-3.5-flash` (see `config/settings.py`), not `gemini-2.5-pro` as an earlier version of this README stated.
>
> These are the first items on the current upgrade plan (real token/cost accounting, then a decision to wire or remove each dead subsystem). Until that lands, treat this README as describing the intended architecture, not necessarily the live behavior of every subsystem.

---

## Table of Contents

- [How It Works](#how-it-works)
- [Pipeline State Machine](#pipeline-state-machine)
- [Agents](#agents)
- [Persistent Memory & Self-Improvement](#persistent-memory--self-improvement)
- [Monitoring API](#monitoring-api)
- [Project Structure](#project-structure)
- [Tech Stack](#tech-stack)
- [Configuration](#configuration)
- [Local Setup](#local-setup)
- [Deployment (Railway)](#deployment-railway)
- [Topic Taxonomy](#topic-taxonomy)
- [Quality Gate](#quality-gate)
- [v3 Changes](#v3-changes)

---

## How It Works

RepoSentinel runs as a one-shot pipeline. Each run:

1. **Loads memory** — reads prior topic coverage, quality scores, source statistics, and semantic topic history from the DB so the run starts with full context from all previous runs.
2. **Plans** — `PlannerAgent` analyses prior memory with an LLM to produce a strategic run plan: which topics to focus on, which to skip (recently covered at high quality), and how to weight each search source.
3. **Analyses** the target GitHub repository against a curated DS/ML/AI topic taxonomy to identify content gaps and stale material. The run plan's focus areas and skip list guide prioritisation.
4. **Scouts** the web — Tavily search, arXiv papers, YouTube tutorials, and GitHub repositories — for fresh content. Source allocation is weighted by historical relevance scores and adjusted by the `MLScorer`, which learns from each run.
5. **Synthesises** discovered content into Markdown files, running all files concurrently. For files that already exist, the LLM receives the current file content and merges new resources into it in-place rather than creating a new file.
6. **Validates** the generated files through a 5-check quality gate (formatting, link validity, code syntax, duplication, completeness).
7. **Requests approval** by sending a summary email (now includes total token usage) and waiting for a human approve/reject response.
8. **Publishes** the approved files by creating a new branch and opening a Pull Request on the target repository.
9. **Updates memory** — writes topic coverage, source quality, and per-agent timing back to the DB.
10. **Analyses performance** — `PostRunAnalystAgent` runs unconditionally after every completed or failed run, producing a performance summary, insights, recommendations, and anomaly flags stored in the DB.

---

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
    │                                            (MLScorer-adjusted allocation)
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
| **RepoAnalystAgent** | Walks the repo tree, scores content freshness in parallel via `asyncio.gather`, maps files against the taxonomy, and loads prior knowledge from the DB to prioritise genuinely missing or low-quality topics. Receives the run plan to align gap analysis with the current strategy. |
| **ContentScoutAgent** | Runs parallel searches across Tavily, arXiv, YouTube, and GitHub. Allocates result slots using the `MLScorer`-adjusted source weights from the run plan. Filters blocked/paywalled domains, deduplicates, and scores relevance with the LLM. |
| **SynthesisEngineAgent** | Converts discovered items into Markdown files concurrently. For existing files, reads the current content from GitHub and sends it to the LLM with a merge prompt (using a higher token budget) rather than always creating new files. |
| **QAValidatorAgent** | Runs 5 checks per file (see [Quality Gate](#quality-gate)). Auto-fixes minor formatting issues. Produces a 0–100 composite score and a PASS/FAIL decision. |
| **PublisherAgent** | Creates a timestamped branch, commits all approved files, and opens a Pull Request with a structured description and change manifest. |
| **MemoryUpdateAgent** | Post-publish agent that writes topic coverage, source quality statistics, and per-agent timing back to PostgreSQL so future runs start smarter. |
| **PostRunAnalystAgent** | *(new in v3)* Runs unconditionally after every completed or failed run. Uses the LLM to analyse quality scores, token usage, agent timings, and the original run plan to produce a performance summary, actionable insights, recommendations, and anomaly flags. |

---

## Persistent Memory & Self-Improvement

RepoSentinel maintains persistent DB tables across runs:

| Table | What it stores |
|---|---|
| `repo_knowledge` | Per-topic: last covered date, best quality score, file paths. Used to skip recently-covered high-quality topics and prioritise weak ones. |
| `topic_history` | Append-only log of every topic touched per run, with action and quality score. Also drives `get_all_semantic_topics()` for richer context in the planning stage. |
| `source_quality` | Running EMA of relevance scores per source (Tavily, arXiv, YouTube, GitHub). Drives adaptive slot allocation — better sources get more result slots over time. |
| `run_metrics` | Per-run KPIs: quality score, files created/updated, topics covered, total tokens, per-agent timing. Surfaced via the `/metrics` API. |
| `agent_outputs` | Raw output JSON for every agent per run, now including per-agent `total_tokens`. Used to restore state when resuming approved runs. |

**MLScorer** (v3): At startup, `MLScorer.load_from_db()` reads `source_quality` and `topic_history` to build lightweight in-memory weights. `ContentScoutAgent` uses these to adjust raw relevance scores before filtering, making source selection increasingly accurate over time without any external ML dependencies.

This creates a compound feedback loop: each run's results improve the next run's strategic plan, gap analysis, source allocation, and in-place update decisions.

---

## Monitoring API

The FastAPI service (`api.py`) exposes monitoring endpoints alongside the approval webhook:

| Endpoint | Description |
|---|---|
| `GET /health` | Liveness check — verifies DB connectivity and returns the last run's status. |
| `GET /metrics?limit=20` | KPIs for the last N completed runs (quality score, file counts, per-agent timing). |
| `GET /runs?limit=20` | Paginated list of pipeline runs with status. |
| `GET /runs/{run_id}` | Full detail for a single run including all per-agent outputs. |
| `GET /knowledge` | Current topic knowledge state — all topics with quality scores, coverage dates, and source quality breakdown. |
| `GET /approve?token=…&action=approve` | Human approval webhook (existing). |

---

## Project Structure

```
reposentinel/
├── src/reposentinel/
│   ├── agents/
│   │   ├── orchestrator.py      # LangGraph StateGraph — main DAG (v3)
│   │   ├── planner.py           # Strategic run planner (v3)
│   │   ├── repo_analyst.py      # Gap analysis + parallel freshness scoring
│   │   ├── content_scout.py     # Multi-source discovery + MLScorer integration
│   │   ├── synthesis_engine.py  # Parallel LLM synthesis + in-place updates
│   │   ├── qa_validator.py      # 5-check quality gate
│   │   ├── publisher.py         # Branch + PR via GitHub API
│   │   ├── memory_update.py     # Post-publish memory persistence
│   │   ├── post_run_analyst.py  # Post-run performance analysis (v3)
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
│   │   ├── ml_scorer.py         # Adaptive relevance scorer (v3)
│   │   └── email_gateway.py     # SMTP send + approval polling
│   ├── api.py                   # FastAPI — approval webhook + monitoring endpoints
│   └── utils/
│       └── logging.py           # structlog JSON logging
├── tests/                       # pytest unit tests (all LLM/HTTP mocked)
├── Dockerfile                   # Multi-stage build
├── railway.toml                 # Railway deployment config
├── pyproject.toml               # Poetry dependencies
└── .env                         # Local environment variables (not committed)
```

---

## Tech Stack

| Layer | Technology |
|---|---|
| Language | Python 3.11+ |
| Agent framework | LangGraph 0.2.x, LangChain 0.3.x |
| LLM | Google Gemini (default `gemini-3.5-flash`, configurable) via `langchain-google-genai` |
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
| CI / linting | ruff, mypy, bandit, pre-commit |

---

## Configuration

All settings are loaded from environment variables (or a `.env` file locally). Copy `.env` and fill in your values:

```bash
# Pipeline
GLOBAL_TIMEOUT_MINUTES=45
MAX_RETRIES=2
QUALITY_THRESHOLD=75         # 0–100, files scoring below this trigger a retry

# Target repository
GITHUB_REPO_URL=https://github.com/your-org/your-learning-repo
TARGET_BRANCH=main
GITHUB_PAT=ghp_...           # Personal Access Token with repo write scope

# Content search
TAVILY_API_KEY=tvly-...
YOUTUBE_API_KEY=AIza...
MAX_RESULTS_PER_SOURCE=5
RELEVANCE_THRESHOLD=0.7      # 0.0–1.0, items below this are discarded

# Email / approval
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USER=you@gmail.com
SMTP_PASSWORD=your_app_password
RECIPIENT_EMAIL=approver@example.com
APPROVAL_TTL_HOURS=72        # Pipeline moves to REJECTED after this window

# LLM
PROVIDER=gemini
MODEL_NAME=gemini-3.5-flash  # default; gemini-2.5-pro only supports dynamic
                              # thinking (thinking_budget must stay unset for
                              # it — see services/llm_factory.py)
GEMINI_API_KEY=AIza...
TEMPERATURE=0.0
MAX_TOKENS_PER_CALL=4096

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
- `total_tokens` is accumulated across every agent node and included in approval emails and the post-run analysis
- `PipelineStatus` gained two new values: `PLANNING` and `POST_ANALYZING`

### Infrastructure
- `state_store.save_agent_output()` now stores `total_tokens` per agent output
- `state_store.sum_tokens_for_run(run_id)` — sums token usage for a run from DB (used when resuming approved runs)
- `state_store.cleanup_old_records(log_retention_days, search_retention_days)` — called at startup to prune stale run records and content inventory cache
- `memory_store.get_all_semantic_topics()` — aggregates `topic_history` by topic for richer planning context
- `memory_store.initialise_schema()` — no-op stub; schema is fully managed by `StateStore`
- `BaseAgent.set_state_store()` — concrete method added to the base class; lets the orchestrator wire DB access into any agent post-construction
- New settings: `LOG_RETENTION_DAYS` (default 90) and `SEARCH_RETENTION_DAYS` (default 30)

import asyncio
import os
from typing import Any

from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.responses import HTMLResponse

from reposentinel.schemas.core import ApprovalStatus
from reposentinel.services.memory_store import MemoryStore
from reposentinel.services.state_store import StateStore

app = FastAPI(title="RepoSentinel API", version="2.0.0")

_db_url = os.environ["DATABASE_URL"]
store = StateStore(_db_url)
memory = MemoryStore(_db_url)


@app.on_event("startup")
def _create_schema() -> None:
    """Ensure all DB tables exist when the API process starts."""
    try:
        store.connect()
        store.initialise_schema()
    finally:
        store.close()


def _run_publish(run_id: str) -> None:
    """Load saved validation data for *run_id* and run only the publisher step."""
    from reposentinel.agents.orchestrator import Orchestrator
    orchestrator = Orchestrator()
    asyncio.run(orchestrator.publish_approved_run(run_id))


# ---------------------------------------------------------------------------
# Approval flow (existing)
# ---------------------------------------------------------------------------

@app.get("/approve", response_class=HTMLResponse)
def approve_pr(token: str, action: str, background_tasks: BackgroundTasks):
    if action not in ["approve", "reject"]:
        raise HTTPException(status_code=400, detail="Invalid action")

    target_status = ApprovalStatus.APPROVED if action == "approve" else ApprovalStatus.REJECTED

    try:
        run_id = store.get_run_id_from_token(token)
        if not run_id:
            raise HTTPException(status_code=404, detail="Token not found or already processed.")

        ok = store.update_approval_token(token, target_status, f"{action.capitalize()} via email link")
        if not ok:
            raise HTTPException(status_code=404, detail="Token expired or already processed.")

        if action == "approve":
            background_tasks.add_task(_run_publish, run_id)

        status_value = "approved" if action == "approve" else "rejected"
        return f"""
        <html>
            <body style="font-family: Arial, sans-serif; text-align: center; padding: 50px;">
                <h1 style="color: {'green' if action == 'approve' else 'red'};">
                    Successfully {status_value.capitalize()}!
                </h1>
                <p>The database has been updated.</p>
                <p><b>RepoSentinel is creating the Pull Request on GitHub right now!</b></p>
            </body>
        </html>
        """
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ---------------------------------------------------------------------------
# Monitoring endpoints (new in v2)
# ---------------------------------------------------------------------------

@app.get("/health")
def health() -> dict[str, Any]:
    """Liveness check: verify DB connectivity and surface last run status."""
    try:
        store.connect()
        recent = store.list_recent_runs(limit=1)
        last_status = recent[0]["status"] if recent else "no_runs"
        return {"status": "ok", "last_run_status": last_status}
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"DB unreachable: {exc}")
    finally:
        store.close()


@app.get("/metrics")
def metrics(limit: int = 20) -> list[dict[str, Any]]:
    """Return KPIs for the last N completed runs (quality score, timing, file counts)."""
    try:
        memory.connect()
        rows = memory.get_historical_quality(limit=limit)
        for row in rows:
            for k, v in row.items():
                if hasattr(v, "isoformat"):
                    row[k] = v.isoformat()
        return rows
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    finally:
        memory.close()


@app.get("/runs")
def list_runs(limit: int = 20, offset: int = 0) -> dict[str, Any]:
    """Paginated list of pipeline runs with status."""
    try:
        store.connect()
        rows = store.list_recent_runs(limit=limit)
        verdicts = store.get_verdicts_for_runs([r["run_id"] for r in rows])
        for row in rows:
            for k, v in row.items():
                if hasattr(v, "isoformat"):
                    row[k] = v.isoformat()
            row["health_verdict"] = verdicts.get(row["run_id"])
        return {"runs": rows, "limit": limit, "offset": offset}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    finally:
        store.close()


@app.get("/runs/{run_id}")
def get_run(run_id: str) -> dict[str, Any]:
    """Full detail for a single run including per-agent outputs."""
    try:
        store.connect()
        run = store.get_run(run_id)
        if not run:
            raise HTTPException(status_code=404, detail=f"Run {run_id} not found")
        for k, v in run.items():
            if hasattr(v, "isoformat"):
                run[k] = v.isoformat()
        agents = ["repo_analyst", "content_scout", "synthesis_engine", "qa_validator", "publisher"]
        agent_outputs: dict[str, Any] = {}
        for agent in agents:
            output = store.get_agent_output(run_id, agent)
            if output is not None:
                agent_outputs[agent] = output
        return {"run": run, "agent_outputs": agent_outputs}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    finally:
        store.close()


@app.get("/runs/{run_id}/health")
def get_run_health(run_id: str) -> dict[str, Any]:
    """Health verdict + signals for a single run -- e.g. a source that
    returned zero results or an LLM response that fell back to a default,
    surfaced explicitly instead of requiring a log dive to notice a run
    that "succeeded" while quietly under-performing.
    """
    try:
        store.connect()
        health = store.get_run_health(run_id)
        if not health:
            raise HTTPException(status_code=404, detail=f"No health record for run {run_id}")
        for k, v in health.items():
            if hasattr(v, "isoformat"):
                health[k] = v.isoformat()
        return health
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    finally:
        store.close()


@app.get("/knowledge")
def get_knowledge() -> dict[str, Any]:
    """Current repo knowledge state: all topics with quality scores and coverage dates."""
    try:
        memory.connect()
        rows = memory.get_all_knowledge()
        for row in rows:
            for k, v in row.items():
                if hasattr(v, "isoformat"):
                    row[k] = v.isoformat()
        source_quality = memory.get_source_quality()
        return {
            "topics": rows,
            "source_quality": source_quality,
            "total_topics": len(rows),
        }
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    finally:
        memory.close()

import asyncio
import os
from fastapi import FastAPI, HTTPException, BackgroundTasks
from fastapi.responses import HTMLResponse
from reposentinel.services.state_store import StateStore
from reposentinel.schemas.core import ApprovalStatus

app = FastAPI(title="RepoSentinel Approval API")

store = StateStore(os.environ["DATABASE_URL"])


def _run_publish(run_id: str) -> None:
    """Load saved validation data for *run_id* and run only the publisher step."""
    from reposentinel.agents.orchestrator import Orchestrator
    orchestrator = Orchestrator()
    asyncio.run(orchestrator.publish_approved_run(run_id))


@app.get("/approve", response_class=HTMLResponse)
def approve_pr(token: str, action: str, background_tasks: BackgroundTasks):
    if action not in ["approve", "reject"]:
        raise HTTPException(status_code=400, detail="Invalid action")

    target_status = ApprovalStatus.APPROVED if action == "approve" else ApprovalStatus.REJECTED

    try:
        # Resolve run_id before updating so we can pass it to the publisher.
        run_id = store.get_run_id_from_token(token)
        if not run_id:
            raise HTTPException(status_code=404, detail="Token not found or already processed.")

        ok = store.update_approval_token(token, target_status, f"{action.capitalize()} via email link")
        if not ok:
            raise HTTPException(status_code=404, detail="Token expired or already processed.")

        if action == "approve":
            # Resume from the saved validation data — no full pipeline re-run.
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
import os
import subprocess
from fastapi import FastAPI, HTTPException, BackgroundTasks
from fastapi.responses import HTMLResponse
from reposentinel.services.state_store import StateStore
from reposentinel.schemas.core import ApprovalStatus

app = FastAPI(title="RepoSentinel Approval API")

store = StateStore(os.environ["DATABASE_URL"])


def trigger_pipeline():
    # This wakes up the AI orchestrator in the background to push the code!
    subprocess.Popen(["python", "-m", "reposentinel.agents.orchestrator"])


@app.get("/approve", response_class=HTMLResponse)
def approve_pr(token: str, action: str, background_tasks: BackgroundTasks):
    if action not in ["approve", "reject"]:
        raise HTTPException(status_code=400, detail="Invalid action")

    target_status = ApprovalStatus.APPROVED if action == "approve" else ApprovalStatus.REJECTED

    try:
        ok = store.update_approval_token(token, target_status, "Approved via email link")

        if not ok:
            raise HTTPException(status_code=404, detail="Token not found, expired, or already processed.")

        # INSTANT PUSH: If approved, run the pipeline right now!
        if action == "approve":
            background_tasks.add_task(trigger_pipeline)

        status_value = "approved" if action == "approve" else "rejected"
        return f"""
        <html>
            <body style="font-family: Arial, sans-serif; text-align: center; padding: 50px;">
                <h1 style="color: {'green' if action == 'approve' else 'red'};">
                    Successfully {status_value.capitalize()}!
                </h1>
                <p>The database has been updated.</p>
                <p><b>RepoSentinel is waking up in the background to push your Pull Request to GitHub right now!</b></p>
            </body>
        </html>
        """
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
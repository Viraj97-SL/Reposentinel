from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from reposentinel.config.settings import Settings
from reposentinel.services.state_store import StateStore
from reposentinel.schemas.core import ApprovalStatus

app = FastAPI(title="RepoSentinel Approval API")

# Let your existing app logic handle the database connection and schema!
settings = Settings()
store = StateStore(settings)


@app.get("/approve", response_class=HTMLResponse)
def approve_pr(token: str, action: str):
    if action not in ["approve", "reject"]:
        raise HTTPException(status_code=400, detail="Invalid action")

    target_status = ApprovalStatus.APPROVED if action == "approve" else ApprovalStatus.REJECTED

    try:
        # Use your built-in store method instead of raw SQL
        ok = store.update_approval_token(token, target_status, "Approved via email link")

        if not ok:
            raise HTTPException(status_code=404, detail="Token not found, expired, or already processed.")

        status_value = "approved" if action == "approve" else "rejected"
        return f"""
        <html>
            <body style="font-family: Arial, sans-serif; text-align: center; padding: 50px;">
                <h1 style="color: {'green' if action == 'approve' else 'red'};">
                    Successfully {status_value.capitalize()}!
                </h1>
                <p>The database has been updated. RepoSentinel will process this on the next run.</p>
            </body>
        </html>
        """
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
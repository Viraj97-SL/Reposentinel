import os
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
import psycopg2

app = FastAPI(title="RepoSentinel Approval API")


def get_db_connection():
    return psycopg2.connect(os.environ["DATABASE_URL"])


@app.get("/approve", response_class=HTMLResponse)
def approve_pr(token: str, action: str):
    if action not in ["approve", "reject"]:
        raise HTTPException(status_code=400, detail="Invalid action")

    status_value = "approved" if action == "approve" else "rejected"

    try:
        conn = get_db_connection()
        cur = conn.cursor()

        # Update the token in the database
        cur.execute(
            "UPDATE approval_tokens SET status = %s WHERE token = %s RETURNING id;",
            (status_value, token)
        )
        updated_row = cur.fetchone()

        conn.commit()
        cur.close()
        conn.close()

        if not updated_row:
            raise HTTPException(status_code=404, detail="Token not found or already processed.")

        # Return a nice success screen to your browser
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
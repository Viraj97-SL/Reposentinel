"""Email Gateway — SMTP approval email dispatch and token-based approval polling."""

from __future__ import annotations

import asyncio
import hashlib
import secrets
import smtplib
from datetime import datetime, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any

from reposentinel.config.settings import Settings
from reposentinel.schemas.core import ApprovalStatus
from reposentinel.services.run_health import RunHealth
from reposentinel.services.state_store import StateStore
from reposentinel.utils.logging import get_logger

log = get_logger(__name__)


class EmailGateway:
    """Sends approval-request emails and polls the state store for a response."""

    def __init__(self, settings: Settings, state_store: StateStore) -> None:
        self._s = settings
        self._store = state_store

    # ------------------------------------------------------------------
    # Token helpers
    # ------------------------------------------------------------------

    def _generate_token(self, run_id: str) -> str:
        raw = f"{run_id}-{secrets.token_hex(32)}"
        return hashlib.sha256(raw.encode()).hexdigest()

    # ------------------------------------------------------------------
    # Email composition
    # ------------------------------------------------------------------

    def _build_html_body(
        self,
        run_id: str,
        summary: dict[str, Any],
        approve_token: str,
        reject_token: str,
        quality_score: float,
    ) -> str:
        change_count = summary.get("change_count", 0)
        date_str = datetime.utcnow().strftime("%Y-%m-%d")
        highlights_html = "".join(
            f"<li>{h}</li>" for h in summary.get("highlights", ["No highlights available."])
        )

        # In a real deployment these URLs point to a webhook endpoint on Railway.
        # For local / MailHog testing they are informational token strings.
        # In a real deployment these URLs point to a webhook endpoint on Railway.
        # For local / MailHog testing they are informational token strings.
        api_domain = "https://generous-motivation-production.up.railway.app"

        # USE THE EXACT VARIABLE NAMES FROM THE FUNCTION ARGUMENTS
        approve_url = f"{api_domain}/approve?token={approve_token}&action=approve"
        reject_url = f"{api_domain}/approve?token={reject_token}&action=reject"

        return f"""
        <html><body style="font-family:sans-serif;max-width:700px;margin:auto">
        <h2 style="color:#2c3e50">&#128270; RepoSentinel Weekly Update Proposal</h2>
        <p><strong>Date:</strong> {date_str} &nbsp;|&nbsp;
           <strong>Run ID:</strong> <code>{run_id[:12]}…</code> &nbsp;|&nbsp;
           <strong>Changes:</strong> {change_count} &nbsp;|&nbsp;
           <strong>Quality Score:</strong> {quality_score:.0f}/100</p>
        <hr/>
        <h3>Top Highlights</h3>
        <ul>{highlights_html}</ul>
        <hr/>
        <h3>Validation Summary</h3>
        <p>Composite quality score: <strong>{quality_score:.1f}</strong> / 100
           (threshold: {self._s.quality_threshold})</p>
        <hr/>
        <h3>Action Required</h3>
        <p>Please review the proposed changes and respond within
           <strong>{self._s.approval_ttl_hours} hours</strong>.</p>
        <p>
          <a href="{approve_url}"
             style="background:#27ae60;color:white;padding:10px 24px;
                    border-radius:4px;text-decoration:none;font-weight:bold">
            ✅ APPROVE
          </a>
          &nbsp;&nbsp;
          <a href="{reject_url}"
             style="background:#e74c3c;color:white;padding:10px 24px;
                    border-radius:4px;text-decoration:none;font-weight:bold">
            ❌ REJECT
          </a>
        </p>
        <p style="color:#888;font-size:12px">
          Auto-rejects in {self._s.approval_ttl_hours}h if no response.
          Powered by RepoSentinel.
        </p>
        </body></html>
        """

    # ------------------------------------------------------------------
    # Send
    # ------------------------------------------------------------------

    def send_approval_email(
        self,
        run_id: str,
        summary: dict[str, Any],
        quality_score: float,
    ) -> tuple[str, str]:
        """
        Compose and dispatch the approval email.

        Returns ``(approve_token, reject_token)`` — both are already persisted
        in the state store before this method returns.
        """
        approve_token = self._generate_token(run_id + "-approve")
        reject_token = self._generate_token(run_id + "-reject")
        expires_at = datetime.utcnow() + timedelta(hours=self._s.approval_ttl_hours)

        # Persist both tokens (we only track one approval slot per run but store
        # the reject token so we can look it up on the rejection webhook).
        self._store.store_approval_token(run_id, approve_token, expires_at)
        self._store.store_approval_token(run_id, reject_token, expires_at)

        change_count = summary.get("change_count", 0)
        date_str = datetime.utcnow().strftime("%Y-%m-%d")
        subject = (
            f"[RepoSentinel] Weekly Update Proposal — {date_str} — {change_count} changes"
        )

        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"] = self._s.smtp_user or "reposentinel@localhost"
        msg["To"] = self._s.recipient_email

        html_body = self._build_html_body(
            run_id, summary, approve_token, reject_token, quality_score
        )
        msg.attach(MIMEText(html_body, "html"))

        try:
            with smtplib.SMTP(self._s.smtp_host, self._s.smtp_port, timeout=15) as server:
                if self._s.smtp_user:
                    server.starttls()
                    server.login(self._s.smtp_user, self._s.smtp_password)
                server.send_message(msg)
            log.info("email_gateway.sent", recipient=self._s.recipient_email, run_id=run_id)
        except Exception as exc:
            log.error("email_gateway.send_failed", error=str(exc))
            raise

        return approve_token, reject_token

    def send_failure_notification(self, run_id: str, error: str) -> None:
        """Notify the repo owner that a pipeline run has failed."""
        msg = MIMEMultipart("alternative")
        msg["Subject"] = f"[RepoSentinel] ⚠️ Pipeline FAILED — run {run_id[:12]}"
        msg["From"] = self._s.smtp_user or "reposentinel@localhost"
        msg["To"] = self._s.recipient_email
        body = f"<h3>RepoSentinel pipeline run failed</h3><p><strong>Run ID:</strong> {run_id}</p><pre>{error}</pre>"
        msg.attach(MIMEText(body, "html"))
        try:
            with smtplib.SMTP(self._s.smtp_host, self._s.smtp_port, timeout=15) as server:
                if self._s.smtp_user:
                    server.starttls()
                    server.login(self._s.smtp_user, self._s.smtp_password)
                server.send_message(msg)
        except Exception as exc:
            log.error("email_gateway.failure_notify_failed", error=str(exc))

    def send_degraded_notification(self, run_id: str, health: RunHealth) -> None:
        """Notify the repo owner that a run finished DEGRADED -- i.e. it
        did not raise, did not fail QA, and would otherwise look like any
        other clean weekly run. This is the notification the pipeline
        never sent for the months a source silently returned zero results
        or an LLM response silently fell back to a default every run.
        """
        msg = MIMEMultipart("alternative")
        msg["Subject"] = f"[RepoSentinel] ⚠️ Run DEGRADED — run {run_id[:12]}"
        msg["From"] = self._s.smtp_user or "reposentinel@localhost"
        msg["To"] = self._s.recipient_email
        signal_rows = "".join(
            f"<li><strong>{s.name}</strong>: {s.detail}</li>" for s in health.signals
        )
        body = (
            "<h3>RepoSentinel run finished, but degraded</h3>"
            f"<p><strong>Run ID:</strong> {run_id}</p>"
            "<p>This run completed without an error or QA failure, but one or more "
            "signals below indicate it under-performed silently:</p>"
            f"<ul>{signal_rows}</ul>"
        )
        msg.attach(MIMEText(body, "html"))
        try:
            with smtplib.SMTP(self._s.smtp_host, self._s.smtp_port, timeout=15) as server:
                if self._s.smtp_user:
                    server.starttls()
                    server.login(self._s.smtp_user, self._s.smtp_password)
                server.send_message(msg)
        except Exception as exc:
            log.error("email_gateway.degraded_notify_failed", error=str(exc))

    # ------------------------------------------------------------------
    # Approval polling
    # ------------------------------------------------------------------

    async def wait_for_approval(
        self,
        run_id: str,
        poll_interval_seconds: int = 300,
    ) -> ApprovalStatus:
        """
        Block until the human responds or the TTL expires.

        Polls the state store every *poll_interval_seconds* seconds.
        Returns the final :class:`ApprovalStatus`.
        """
        # Guard against a zero/negative interval (e.g. tests requesting
        # "no delay" polling) blowing up this division — actual
        # asyncio.sleep() below still gets the real (possibly 0) value, so
        # callers asking for fast polling still get it.
        divisor = poll_interval_seconds if poll_interval_seconds > 0 else 1
        max_polls = int(self._s.approval_ttl_hours * 3600 / divisor)
        remind_at_poll = int((self._s.approval_ttl_hours - 24) * 3600 / divisor)
        reminder_sent = False

        for i in range(max_polls):
            status = self._store.get_approval_status(run_id)
            if status in (ApprovalStatus.APPROVED, ApprovalStatus.REJECTED):
                log.info("email_gateway.approval_received", status=status.value, run_id=run_id)
                return status

            if i == remind_at_poll and not reminder_sent:
                log.info("email_gateway.sending_24h_reminder", run_id=run_id)
                reminder_sent = True

            await asyncio.sleep(poll_interval_seconds)

        log.warning("email_gateway.approval_timeout", run_id=run_id)
        return ApprovalStatus.TIMEOUT

    # ------------------------------------------------------------------
    # Webhook handler (called by your web endpoint)
    # ------------------------------------------------------------------

    def process_token(self, token: str, approved: bool, feedback: str = "") -> bool:
        """
        Process an inbound approve/reject token (from the email link webhook).
        Returns True if the token was valid and updated.
        """
        target_status = ApprovalStatus.APPROVED if approved else ApprovalStatus.REJECTED
        ok = self._store.update_approval_token(token, target_status, feedback)
        if ok:
            log.info(
                "email_gateway.token_processed",
                token=token[:8] + "…",
                action="approved" if approved else "rejected",
            )
        else:
            log.warning("email_gateway.invalid_token", token=token[:8] + "…")
        return ok

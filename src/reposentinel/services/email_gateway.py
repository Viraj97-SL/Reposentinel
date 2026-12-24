"""Email Gateway — SMTP approval email dispatch and token-based approval polling."""

from __future__ import annotations

import asyncio
import re
import secrets
import smtplib
import ssl
from collections.abc import Sequence
from datetime import datetime, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from html import escape
from typing import Any

from reposentinel.config.settings import Settings
from reposentinel.lessons.lesson_plan import LessonPlan
from reposentinel.lessons.rules import Rule
from reposentinel.schemas.core import ApprovalStatus
from reposentinel.services.run_health import RunHealth
from reposentinel.services.state_store import StateStore
from reposentinel.utils.logging import get_logger
from reposentinel.utils.redact import redact

log = get_logger(__name__)


def _no_links(text: str) -> str:
    """Stop mail clients turning addresses in untrusted text into links."""
    return re.sub(r"(?i)://|www\.", lambda m: m.group()[0] + "\u200b" + m.group()[1:], text)


class EmailGateway:
    """Sends approval-request emails and polls the state store for a response."""

    def __init__(self, settings: Settings, state_store: StateStore) -> None:
        self._s = settings
        self._store = state_store

    # ------------------------------------------------------------------
    # Token helpers
    # ------------------------------------------------------------------

    def _generate_token(self) -> str:
        return secrets.token_hex(32)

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
            f"<li>{escape(str(h))}</li>"
            for h in summary.get("highlights", ["No highlights available."])
        )

        files_html = "".join(f"<li><code>{escape(p)}</code></li>" for p in summary.get("files", []))
        sites = ", ".join(escape(s) for s in summary.get("linked_sites", [])) or "none"
        skipped = "".join(f"<li>{escape(redact(s))}</li>" for s in summary.get("skipped", []))
        skipped_html = f"<h3>&#9888; Files skipped</h3><ul>{skipped}</ul>" if skipped else ""

        # The links open a confirmation page; only its button records a decision.
        api_domain = self._s.api_base_url.rstrip("/")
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
        <h3>Files</h3>
        <ul>{files_html}</ul>
        <p><strong>External sites linked:</strong> {sites}</p>
        {skipped_html}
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
          Approving opens a pull request; review its diff before merging.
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
        approve_token = self._generate_token()
        reject_token = self._generate_token()
        expires_at = datetime.utcnow() + timedelta(hours=self._s.approval_ttl_hours)

        self._store.store_approval_token(run_id, approve_token, expires_at, ApprovalStatus.APPROVED)
        self._store.store_approval_token(run_id, reject_token, expires_at, ApprovalStatus.REJECTED)

        change_count = summary.get("change_count", 0)
        date_str = datetime.utcnow().strftime("%Y-%m-%d")
        subject = f"[RepoSentinel] Weekly Update Proposal — {date_str} — {change_count} changes"

        html_body = self._build_html_body(
            run_id, summary, approve_token, reject_token, quality_score
        )
        try:
            self._send_html(subject, html_body)
            log.info("email_gateway.sent", run_id=run_id)
        except Exception as exc:
            log.error("email_gateway.send_failed", error=str(exc))
            raise

        return approve_token, reject_token

    def _send_html(self, subject: str, html_body: str) -> None:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"] = self._s.smtp_user or "reposentinel@localhost"
        msg["To"] = self._s.recipient_email
        msg.attach(MIMEText(html_body, "html"))
        with smtplib.SMTP(self._s.smtp_host, self._s.smtp_port, timeout=15) as server:
            if self._s.smtp_user:
                # Verify the server certificate: a bare starttls() accepts any.
                server.starttls(context=ssl.create_default_context())
                server.login(self._s.smtp_user, self._s.smtp_password)
            server.send_message(msg)

    def send_failure_notification(self, run_id: str, error: str) -> None:
        """Notify the repo owner that a pipeline run has failed."""
        body = (
            "<h3>RepoSentinel pipeline run failed</h3>"
            f"<p><strong>Run ID:</strong> {escape(run_id)}</p>"
            f"<pre>{escape(_no_links(redact(error)))}</pre>"
        )
        try:
            self._send_html(f"[RepoSentinel] ⚠️ Pipeline FAILED — run {run_id[:12]}", body)
        except Exception as exc:
            log.error("email_gateway.failure_notify_failed", error=str(exc))

    def send_lesson_ready(
        self,
        title: str,
        pr_url: str,
        tested: str,
        outdated: Sequence[str] = (),
        plan_note: str = "",
    ) -> bool:
        """Say that a lesson PR is ready. False if the email could not be sent."""
        body = (
            "<h3>A new lesson is ready for your review</h3>"
            f"<p><strong>{escape(_no_links(redact(title)))}</strong></p>"
            f"<p>Notebook run: {escape(tested)}</p>"
            f'<p><a href="{escape(pr_url, quote=True)}">Open the pull request</a></p>'
            "<p>Merging it is the approval. Nothing is merged for you.</p>"
        )
        if plan_note:
            body += f"<p>{escape(_no_links(redact(plan_note)))}</p>"
        if outdated:
            items = "".join(f"<li>{escape(_no_links(redact(line)))}</li>" for line in outdated)
            body += f"<h4>Outdated code found, or lessons to re-check</h4><ul>{items}</ul>"
        subject = " ".join(f"[RepoSentinel] Lesson ready: {_no_links(title)}".split())[:150]
        try:
            self._send_html(subject, body)
        except Exception as exc:
            log.error("email_gateway.lesson_notify_failed", error=str(exc))
            return False
        return True

    def send_new_rules(self, rules: Sequence[tuple[Rule, dict[str, str]]]) -> bool:
        """Ask the owner about each rule, with one token for each action. False if not sent."""
        parts = []
        for rule, tokens in rules:
            lines = "".join(
                f"<li><strong>{escape(name)}:</strong> {escape(value)}</li>"
                for name, value in rule.shown()
            )
            parts.append(f"<ul>{lines}</ul><p>{self._links(tokens)}</p><hr/>")
        body = (
            "<h3>New rules from your corrections</h3>"
            "<p>A model proposed these after you changed a lesson. An approved rule is given, "
            "exactly as it stands here, to the author and the reviewer of every lesson it "
            "applies to. Without an answer it is not used.</p>"
            f"<hr/>{''.join(parts)}"
            "<p>Each link opens a page that asks you to confirm.</p>"
        )
        try:
            self._send_html(f"[RepoSentinel] {len(parts)} new rules to approve or reject", body)
        except Exception as exc:
            log.error("email_gateway.rules_notify_failed", error=str(exc))
            return False
        return True

    def _links(self, tokens: dict[str, str]) -> str:
        """One decision link for each action."""
        base = f"{self._s.api_base_url.rstrip('/')}/decide?token="
        return " &nbsp; ".join(
            f'<a href="{escape(base + token, quote=True)}">{escape(action.capitalize())}</a>'
            for action, token in tokens.items()
        )

    def send_plan(self, plan: LessonPlan, tokens: dict[str, str]) -> bool:
        """Show the next lesson while it can still be stopped. False if not sent."""
        lines = "".join(
            f"<li><strong>{escape(name)}:</strong> {escape(_no_links(redact(value)))}</li>"
            for name, value in plan.shown()
        )
        body = (
            "<h3>The next lesson</h3>"
            "<p>Sunday's run writes this lesson, unless an unfinished lesson, a repair or a "
            "re-check comes first. Without an answer it goes on.</p>"
            f"<ul>{lines}</ul><p>{self._links(tokens)}</p>"
            "<p>Reject: this topic is not proposed for eight weeks, and Sunday's run chooses "
            "another. Narrow: you write which part you want. One answer counts, and each link "
            "opens a page that asks you to confirm.</p>"
        )
        title = _no_links(redact(plan.placed.order.title))
        subject = " ".join(f"[RepoSentinel] Plan for Sunday: {title}".split())[:150]
        try:
            self._send_html(subject, body)
        except Exception as exc:
            log.error("email_gateway.plan_notify_failed", error=str(exc))
            return False
        return True

    def send_warning(self, title: str, lines: list[str]) -> bool:
        """Advance notice of something that will break a future run. False if not sent."""
        items = "".join(f"<li>{escape(_no_links(redact(line)))}</li>" for line in lines)
        try:
            self._send_html(
                f"[RepoSentinel] ⚠️ {title}", f"<h3>{escape(title)}</h3><ul>{items}</ul>"
            )
        except Exception as exc:
            log.error("email_gateway.warning_notify_failed", error=str(exc))
            return False
        return True

    def send_degraded_notification(self, run_id: str, health: RunHealth) -> None:
        """Notify the repo owner that a run finished DEGRADED -- i.e. it
        did not raise, did not fail QA, and would otherwise look like any
        other clean weekly run. This is the notification the pipeline
        never sent for the months a source silently returned zero results
        or an LLM response silently fell back to a default every run.
        """
        signal_rows = "".join(
            f"<li><strong>{escape(s.name)}</strong>: {escape(redact(s.detail))}</li>"
            for s in health.signals
        )
        body = (
            "<h3>RepoSentinel run finished, but degraded</h3>"
            f"<p><strong>Run ID:</strong> {escape(run_id)}</p>"
            "<p>This run completed without an error or QA failure, but one or more "
            "signals below indicate it under-performed silently:</p>"
            f"<ul>{signal_rows}</ul>"
        )
        try:
            self._send_html(f"[RepoSentinel] ⚠️ Run DEGRADED — run {run_id[:12]}", body)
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
        ok = self._store.consume_approval_token(token, target_status, feedback) is not None
        if ok:
            log.info(
                "email_gateway.token_processed",
                action="approved" if approved else "rejected",
            )
        else:
            log.warning("email_gateway.invalid_token")
        return ok

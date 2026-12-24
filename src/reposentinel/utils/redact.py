"""Secret redaction for anything that leaves the process: logs, DB, email.

Exceptions are the usual leak path. ``httpx.HTTPStatusError``, for example,
embeds the full request URL -- query-string API keys included -- in its
message, and that message then flows into logs, ``pipeline_runs.error_log``
and failure emails.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

_MASK = "[REDACTED]"

_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Provider-specific key shapes
    (re.compile(r"github_pat_\w{20,}"), _MASK),
    (re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"), _MASK),
    (re.compile(r"AIza[\w-]{20,}"), _MASK),
    (re.compile(r"\bAQ\.[\w-]{20,}"), _MASK),
    (re.compile(r"tvly-[\w-]{10,}"), _MASK),
    (re.compile(r"\bsk-[\w-]{20,}"), _MASK),
    # Credentials in connection strings: scheme://user:password@host
    # ("\b" keeps one long word from being searched again from each of its letters.)
    (re.compile(r"(\b\w+://[^\s:/@]*:)\S{1,1000}(@)"), rf"\1{_MASK}\2"),
    # Secret-looking query parameters
    (re.compile(r"(?i)([?&](?:key|api_key|token|access_token)=)[^&\s'\"]+"), rf"\1{_MASK}"),
    (re.compile(r"(?i)\b((?:password|passwd|secret)=)[^\s&'\"]+"), rf"\1{_MASK}"),
    (re.compile(r"(?i)(bearer\s+)[\w.~+/=-]{12,}"), rf"\1{_MASK}"),
)


_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,}")
_MIN_SECRET_LENGTH = 8
_known_secrets: tuple[str, ...] = ()


def register_secrets(values: Iterable[str]) -> None:
    """Mask these exact values too: an SMTP password has no telltale shape."""
    global _known_secrets
    _known_secrets = tuple(
        sorted({v for v in values if len(v) >= _MIN_SECRET_LENGTH}, key=len, reverse=True)
    )


def redact(text: str) -> str:
    """Return *text* with anything that looks like a credential masked."""
    for secret in _known_secrets:
        text = text.replace(secret, _MASK)
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def mask_emails(text: str) -> str:
    """Email addresses are not stored or sent to a model (SPEC-006, NFR-4)."""
    return _EMAIL_RE.sub("[email]", text)


def redact_value(value: Any) -> Any:
    """Recursively redact strings inside dicts/lists/tuples (returns copies)."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {k: redact_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(redact_value(v) for v in value)
    return value

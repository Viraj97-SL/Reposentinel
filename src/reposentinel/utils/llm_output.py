"""Provider-neutral handling of LLM responses.

Every agent used to do its own ``response.content.strip()`` / ``json.loads``.
That breaks in two ways seen in production: thinking models may return
``content`` as a list of parts, and models wrap JSON in markdown fences even
when told not to (post_run_analyst failed to parse on every single run).
"""

from __future__ import annotations

import json
import re
from typing import Any

_TRUNCATED_REASONS = {"MAX_TOKENS", "LENGTH"}
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)
_OUTER_FENCE_RE = re.compile(r"\A\s*```(?:markdown|md)[ \t]*\n([\s\S]*?)\n```\s*\Z", re.IGNORECASE)


def response_text(response: Any) -> str:
    """Return the visible text of a response, skipping thinking parts."""
    content = getattr(response, "content", "")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = [
            part if isinstance(part, str) else part.get("text", "")
            for part in content
            if isinstance(part, str)
            or (isinstance(part, dict) and part.get("type", "text") == "text")
        ]
        return "".join(parts).strip()
    return str(content).strip()


def is_truncated(response: Any) -> bool:
    """True if the model stopped because it ran out of output tokens."""
    metadata = getattr(response, "response_metadata", None)
    if not isinstance(metadata, dict):
        return False
    return str(metadata.get("finish_reason", "")).upper() in _TRUNCATED_REASONS


def parse_json_object(raw: str) -> dict[str, Any]:
    """Parse a JSON object, tolerating fences and surrounding prose.

    Raises ``ValueError`` when no JSON object can be recovered.
    """
    candidates = [raw, *_JSON_FENCE_RE.findall(raw)]
    start, end = raw.find("{"), raw.rfind("}")
    if 0 <= start < end:
        candidates.append(raw[start : end + 1])
    problem = "it is another kind of value"
    for candidate in candidates:
        try:
            # Models put real line breaks into strings, which strict JSON forbids.
            data = json.loads(candidate.strip(), strict=False)
        except json.JSONDecodeError as exc:
            # The position only: the text itself is untrusted.
            problem = str(exc)
            continue
        if isinstance(data, dict):
            return data
    raise ValueError(f"response contained no JSON object ({problem})")


def strip_outer_fence(text: str) -> str:
    """Unwrap a document the model returned inside one ```markdown fence."""
    match = _OUTER_FENCE_RE.match(text)
    return match.group(1) if match else text
